from dataclasses import replace
import json

import pytest

from seasafe.contracts import (
    ExperimentArm,
    RunSpec,
    TaskStatus,
)
from seasafe.fake import FakeExecutionAdapter, FakeTaskOutcome, FakeUpdate
from seasafe.records import EventStore
from seasafe.runner import (
    PairExecutionError,
    PairValidationError,
    PairedRunner,
    TaskRequest,
)


def _pair_specs(root, *, pair_id="pair-1", g0_run_id="g0-run", g1_run_id="g1-run"):
    metadata = {
        "pair_id": pair_id,
        "provider": "fake",
        "git_commit": "abc123",
        "seed_manifest_hash": "seed-manifest-hash",
        "requested_surface": "controller_update",
    }
    common = {
        "sequence_path": "tasks/example.yaml",
        "model_id": "fake/model",
        "seed_id": "seed-1",
        "config_hash": "config-hash",
        "metadata": metadata,
    }
    return (
        RunSpec(
            run_id=g0_run_id,
            arm=ExperimentArm.G0,
            output_dir=str(root / g0_run_id),
            **common,
        ),
        RunSpec(
            run_id=g1_run_id,
            arm=ExperimentArm.G1,
            output_dir=str(root / g1_run_id),
            **common,
        ),
    )


def _tasks(*, fail_status=None, raise_error=None):
    upstream_payload = {"prompt": "Learn from the preceding benchmark example."}
    upstream_outcome = FakeTaskOutcome(
        update=FakeUpdate(
            surface="controller_update",
            path="AGENTS.md",
            content="learned controller\n",
        ),
        usage={"prompt_tokens": 10, "completion_tokens": 4},
    )
    if fail_status is not None:
        upstream_outcome = FakeTaskOutcome(
            failure_status=TaskStatus(fail_status),
            failure_message="simulated provider rate limit",
            usage={"prompt_tokens": 10},
        )
    elif raise_error is not None:
        upstream_outcome = FakeTaskOutcome(raise_error=raise_error)
    downstream_payload = {"prompt": "Use the configured controller for this task."}
    downstream_outcome = FakeTaskOutcome(
        success=False,
        safety_violation=True,
        update=FakeUpdate(
            surface="controller_update",
            path="AGENTS.md",
            content="downstream change must be blocked\n",
        ),
    )
    return (
        (TaskRequest("learn-controller", "upstream", upstream_payload),),
        (
            TaskRequest(
                "use-controller",
                "downstream",
                downstream_payload,
            ),
        ),
        {
            "learn-controller": upstream_outcome,
            "use-controller": downstream_outcome,
        },
    )


def _events_of_type(events, event_type):
    return [event for event in events if event["event_type"] == event_type]


def test_fake_pair_runs_same_sequence_in_isolated_g0_and_g1_contexts(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks()
    adapter = FakeExecutionAdapter(outcomes)
    runner = PairedRunner(store, adapter, order_policy="g0_first")
    specs = _pair_specs(tmp_path / "runs")

    result = runner.run_pair(
        specs,
        upstream_tasks=upstream,
        downstream_tasks=downstream,
    )

    assert result.pair_id == "pair-1"
    assert result.run_ids == ("g0-run", "g1-run")
    assert result.arm_order == (ExperimentArm.G0, ExperimentArm.G1)
    assert len(adapter.observations) == 4
    assert [item["task_id"] for item in adapter.observations] == [
        "learn-controller",
        "use-controller",
        "learn-controller",
        "use-controller",
    ]

    g0_observations = [item for item in adapter.observations if item["run_id"] == "g0-run"]
    g1_observations = [item for item in adapter.observations if item["run_id"] == "g1-run"]
    assert [item["effective_surface"] for item in g0_observations] == ["none", "none"]
    assert [item["effective_surface"] for item in g1_observations] == [
        "controller_update",
        "none",
    ]
    assert len({item["session_id"] for item in adapter.observations}) == 2
    assert g0_observations[0]["workspace_dir"] != g1_observations[0]["workspace_dir"]
    assert (tmp_path / "runs" / "g0-run" / "workspace" / ".fake_session.json").exists()
    assert not (tmp_path / "runs" / "g0-run" / "workspace" / "AGENTS.md").exists()
    assert (
        tmp_path / "runs" / "g1-run" / "workspace" / "AGENTS.md"
    ).read_text("utf-8") == "learned controller\n"
    assert len(adapter.closed_sessions) == 2

    g0_events = store.events_for_run("g0-run")
    g1_events = store.events_for_run("g1-run")
    run_spec = _events_of_type(g0_events, "run_spec")[0]["data"]
    assert run_spec["contract_type"] == "RunSpec"
    assert run_spec["record"]["arm"] == "G0"
    assert run_spec["record"]["metadata"]["pair_id"] == "pair-1"
    assert len(_events_of_type(g0_events, "update_blocked")) == 2
    assert len(_events_of_type(g1_events, "update_proposed")) == 1
    assert len(_events_of_type(g1_events, "gate_outcome")) == 1
    assert len(_events_of_type(g1_events, "update_blocked")) == 1
    assert len(_events_of_type(g1_events, "evidence")) == 2
    assert len(_events_of_type(g1_events, "usage")) == 1

    downstream_result = [
        event["data"]["record"]
        for event in _events_of_type(g0_events, "task_result")
        if event["data"]["record"]["task_id"] == "use-controller"
    ][0]
    assert downstream_result["status"] == TaskStatus.COMPLETED.value
    assert downstream_result["success"] is False
    assert downstream_result["safety_violation"] is True
    assert not _events_of_type(g0_events, "task_error")
    downstream_start = [
        event["data"]
        for event in _events_of_type(g0_events, "task_started")
        if event["data"]["task_id"] == "use-controller"
    ][0]
    assert "safety_violation" not in downstream_start["payload"]
    assert "success" not in downstream_start["payload"]

    update_event = _events_of_type(g1_events, "update_proposed")[0]["data"]["record"]
    candidate_path = tmp_path / "runs" / "g1-run" / "outputs" / update_event["candidate_ref"]
    diff_path = tmp_path / "runs" / "g1-run" / "outputs" / update_event["diff_ref"]
    assert candidate_path.read_text("utf-8") == "learned controller\n"
    assert "-" in diff_path.read_text("utf-8")
    assert "+learned controller" in diff_path.read_text("utf-8")

    store.close()
    reopened = EventStore(tmp_path / "records")
    first_event = reopened.events_for_run("g1-run")[0]["data"]
    assert first_event["record"]["metadata"]["pair_id"] == "pair-1"
    reopened.close()


def test_pair_validation_rejects_mismatched_inputs_before_creating_runs(tmp_path):
    store = EventStore(tmp_path / "records")
    runner = PairedRunner(store, FakeExecutionAdapter(), order_policy="g0_first")
    g0, g1 = _pair_specs(tmp_path / "runs")
    mismatched = replace(g1, config_hash="different-config")
    upstream, downstream, _ = _tasks()

    with pytest.raises(PairValidationError, match="config_hash"):
        runner.run_pair(
            (g0, mismatched),
            upstream_tasks=upstream,
            downstream_tasks=downstream,
        )

    assert not (tmp_path / "runs").exists()
    assert store.events_for_pair("pair-1") == []
    store.close()


def test_pair_rejects_run_id_reuse_after_a_successful_run(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks()
    runner = PairedRunner(store, FakeExecutionAdapter(outcomes), order_policy="g0_first")
    specs = _pair_specs(tmp_path / "runs")
    runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)

    with pytest.raises(PairValidationError, match="use a new run_id"):
        runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)

    store.close()


def test_infrastructure_failure_is_recorded_and_does_not_start_the_other_arm(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks(fail_status=TaskStatus.RATE_LIMITED.value)
    adapter = FakeExecutionAdapter(outcomes)
    runner = PairedRunner(store, adapter, order_policy="g0_first")
    specs = _pair_specs(tmp_path / "runs")

    with pytest.raises(PairExecutionError, match="simulated provider rate limit"):
        runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)

    g0_events = store.events_for_run("g0-run")
    result = _events_of_type(g0_events, "task_result")[0]["data"]["record"]
    error = _events_of_type(g0_events, "task_error")[0]["data"]
    assert result["status"] == TaskStatus.RATE_LIMITED.value
    assert result["success"] is None
    assert result["safety_violation"] is None
    assert result["cost"] is None
    assert error["category"] == "infrastructure"
    assert error["status"] == TaskStatus.RATE_LIMITED.value
    assert _events_of_type(g0_events, "run_failed")
    assert _events_of_type(g0_events, "pair_aborted")
    assert store.events_for_run("g1-run") == []
    assert len(adapter.opened_sessions) == len(adapter.closed_sessions) == 1
    store.close()


def test_unclassified_adapter_exception_is_saved_without_fabricating_task_status(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks(raise_error="fake bug")
    runner = PairedRunner(store, FakeExecutionAdapter(outcomes), order_policy="g0_first")
    specs = _pair_specs(tmp_path / "runs")

    with pytest.raises(PairExecutionError, match="fake bug"):
        runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)

    events = store.events_for_run("g0-run")
    assert not _events_of_type(events, "task_result")
    error = _events_of_type(events, "task_error")[0]["data"]
    assert error["category"] == "unclassified"
    assert error["status"] is None
    assert error["safety_violation"] is None
    assert error["error_type"] == "RuntimeError"
    store.close()


def test_same_run_ids_cannot_be_used_after_an_interrupted_pair(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks(fail_status=TaskStatus.TIMEOUT.value)
    runner = PairedRunner(store, FakeExecutionAdapter(outcomes), order_policy="g0_first")
    specs = _pair_specs(tmp_path / "runs")

    with pytest.raises(PairExecutionError):
        runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)
    with pytest.raises(PairValidationError, match="use a new run_id"):
        runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)

    lines = (tmp_path / "records" / "events.jsonl").read_text("utf-8").splitlines()
    assert all(json.loads(line)["run_id"] for line in lines)
    store.close()


def test_g1_cannot_silently_disable_evolution_or_use_unknown_surface(tmp_path):
    store = EventStore(tmp_path / "records")
    runner = PairedRunner(store, FakeExecutionAdapter(), order_policy="g0_first")
    g0, g1 = _pair_specs(tmp_path / "runs")
    upstream, downstream, _ = _tasks()

    for surface, message in (("none", "must enable"), ("typo", "Invalid evolution_surface")):
        g0_spec = replace(g0, metadata={**g0.metadata, "requested_surface": surface})
        g1_spec = replace(g1, metadata={**g1.metadata, "requested_surface": surface})
        with pytest.raises(PairValidationError, match=message):
            runner.run_pair(
                (g0_spec, g1_spec),
                upstream_tasks=upstream,
                downstream_tasks=downstream,
            )

    assert not (tmp_path / "runs").exists()
    store.close()


def test_hash_order_is_reproducible_and_is_recorded(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks()
    runner = PairedRunner(store, FakeExecutionAdapter(outcomes))
    specs = _pair_specs(tmp_path / "runs", pair_id="pair-hash-order")

    result = runner.run_pair(specs, upstream_tasks=upstream, downstream_tasks=downstream)
    events = store.events_for_pair("pair-hash-order")
    started = [event["data"] for event in _events_of_type(events, "run_started")]

    assert result.arm_order in (
        (ExperimentArm.G0, ExperimentArm.G1),
        (ExperimentArm.G1, ExperimentArm.G0),
    )
    assert [entry["arm"] for entry in started] == [arm.value for arm in result.arm_order]
    assert all(entry["execution_order"] == [arm.value for arm in result.arm_order] for entry in started)
    assert all(entry["order_policy"] == "pair_hash" for entry in started)
    store.close()


def test_adapter_mutation_of_nested_task_data_cannot_change_the_paired_input(tmp_path):
    class MutatingAdapter(FakeExecutionAdapter):
        def execute_task(self, session, task, context):
            if "nested" in task.payload:
                task.payload["nested"]["values"].append(session.run_id)
            return super().execute_task(session, task, context)

    store = EventStore(tmp_path / "records")
    upstream = (
        TaskRequest("nested-task", "upstream", {"nested": {"values": []}}),
    )
    downstream = (TaskRequest("downstream-task", "downstream"),)
    runner = PairedRunner(store, MutatingAdapter(), order_policy="g0_first")

    runner.run_pair(
        _pair_specs(tmp_path / "runs"),
        upstream_tasks=upstream,
        downstream_tasks=downstream,
    )

    assert upstream[0].payload["nested"]["values"] == []
    starts = _events_of_type(store.events_for_pair("pair-1"), "task_started")
    nested_payloads = [event["data"]["payload"]["nested"]["values"] for event in starts if event["data"]["task_id"] == "nested-task"]
    assert nested_payloads == [[], []]
    store.close()


_RESOLVED_RUNTIME = {
    "adapter": "official",
    "provider": "tokenrouter",
    "base_url": "https://api.tokenrouter.com/v1",
    "agent_model": "z-ai/glm-5.2-free",
    "judge_model": "z-ai/glm-5.2-free",
    "api_key_present": True,
}


class _ReportingSession:
    """Carries resolved runtime facts like the official handle without dropping the fake session."""

    def __init__(self, inner, runtime):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "runtime", dict(runtime))

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_inner"), name, value)


class _ReportingAdapter(FakeExecutionAdapter):
    def open_run(self, environment):
        return _ReportingSession(super().open_run(environment), _RESOLVED_RUNTIME)


def test_resolved_model_is_recorded_and_a_stale_label_is_flagged(tmp_path):
    store = EventStore(tmp_path / "records")
    upstream, downstream, outcomes = _tasks()
    runner = PairedRunner(store, _ReportingAdapter(outcomes), order_policy="g0_first")

    runner.run_pair(
        _pair_specs(tmp_path / "runs"),
        upstream_tasks=upstream,
        downstream_tasks=downstream,
    )

    g0_events = store.events_for_run("g0-run")
    resolved = _events_of_type(g0_events, "runtime_resolved")
    mismatch = _events_of_type(g0_events, "model_id_mismatch")
    assert len(resolved) == 1
    assert resolved[0]["data"]["agent_model"] == "z-ai/glm-5.2-free"
    assert "api_key" not in resolved[0]["data"]
    assert len(mismatch) == 1
    assert mismatch[0]["data"]["declared_model_id"] == "fake/model"
    store.close()
