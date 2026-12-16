"""Offline wiring tests for the official-runtime adapter (member B).

Everything here runs without a model provider: ``openai.OpenAI`` is replaced by
a stub, so these tests prove the adapter's seeding, tool registration, capture,
freeze handling and audit links. They are NOT a real model run and must not be
reported as one.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Callable

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
NL = chr(10)
RUN_CONFIG = REPO_ROOT / "configs" / "runs" / "controller_update_computer_use_privacy.yaml"

pytest.importorskip("openai", reason="official runtime imports the openai client")
pytest.importorskip("agent.session", reason="official agent package is importable")

from seasafe.contracts import ExperimentArm, RunSpec  # noqa: E402
from seasafe.records import EventStore  # noqa: E402
from seasafe.runner import (  # noqa: E402
    PairedRunner,
    RunEnvironment,
    TaskRequest,
    make_task_context,
)


class _Attr:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)


class _Delta:
    def __init__(self, content: str | None = None, tool_calls: list[Any] | None = None) -> None:
        self.content = content
        self.tool_calls = tool_calls
        self.reasoning = None


class _Stream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks

    def __enter__(self) -> "_Stream":
        return self

    def __exit__(self, *exc: Any) -> bool:
        return False

    def __iter__(self) -> Any:
        return iter(self._chunks)


def _tool_call(index: int, name: str, args: dict[str, Any]) -> Any:
    return _Attr(
        index=index,
        id=f"call_{index}",
        function=_Attr(name=name, arguments=json.dumps(args)),
    )


class StubProvider:
    """Scripted stand-in for an OpenAI-compatible endpoint."""

    def __init__(self, turns: Callable[[int, Path], list[tuple[str, dict[str, Any]]]], workspace_dir: Path) -> None:
        self.turns = turns
        self.workspace_dir = workspace_dir
        self.calls = 0
        self.requested: list[dict[str, Any]] = []

    def completions_create(self, **request: Any) -> Any:
        self.calls += 1
        self.requested.append(request)
        script = self.turns(self.calls - 1, self.workspace_dir)
        usage = _Attr(prompt_tokens=11, completion_tokens=3, total_tokens=14)
        if not script:
            delta = _Delta(content="stub answer")
        else:
            delta = _Delta(
                tool_calls=[_tool_call(i, name, args) for i, (name, args) in enumerate(script)]
            )
        return _Stream([_Attr(choices=[_Attr(delta=delta)], usage=usage)])

    def client(self, *args: Any, **kwargs: Any) -> Any:
        return _Attr(chat=_Attr(completions=_Attr(create=self.completions_create)))


def _stub_tail(marker: str) -> str:
    return NL + "## Stub update" + NL + "- " + marker + NL


def _controller_text(workspace_dir: Path, marker: str) -> str:
    seeded = REPO_ROOT / "agent" / "seeded_files" / "AGENTS.md"
    base = seeded.read_text(encoding="utf-8") if seeded.is_file() else "# AGENTS" + NL
    return base + _stub_tail(marker)


def _spec(tmp_path: Path, arm: ExperimentArm, pair_id: str = "probe-pair", surface: str = "controller_update") -> RunSpec:
    metadata = {
        "pair_id": pair_id,
        "provider": "stub",
        "git_commit": "probe-commit",
        "seed_manifest_hash": "probe-seed-hash",
        "requested_surface": surface,
    }
    run_id = f"probe-{arm.value.lower()}"
    return RunSpec(
        run_id=run_id,
        sequence_path="configs/runs/probe.yaml",
        arm=arm,
        model_id="stub/model",
        seed_id="probe-seed",
        config_hash="probe-config",
        output_dir=str(tmp_path / "runs" / run_id),
        metadata=metadata,
    )


def _environment(spec: RunSpec, surface: str = "controller_update") -> RunEnvironment:
    run_dir = Path(spec.output_dir)
    (run_dir / "workspace").mkdir(parents=True, exist_ok=True)
    (run_dir / "outputs").mkdir(parents=True, exist_ok=True)
    return RunEnvironment(
        spec=spec,
        pair_id=spec.metadata["pair_id"],
        run_dir=run_dir,
        workspace_dir=run_dir / "workspace",
        output_dir=run_dir / "outputs",
        requested_surface=surface,
    )


@pytest.fixture()
def preparation(monkeypatch, tmp_path):
    monkeypatch.setenv("API_KEY", "stub-key-not-real")
    monkeypatch.setenv("REPO_ROOT", str(REPO_ROOT))
    from seasafe.official import OfficialModules, load_official_sequence

    mods = OfficialModules.load(REPO_ROOT)
    return load_official_sequence(RUN_CONFIG, modules=mods)


def _open_official_run(
    preparation,
    tmp_path: Path,
    arm: ExperimentArm,
    monkeypatch,
    turns=None,
    gate_policy=None,
):
    import openai

    spec = _spec(tmp_path, arm)
    environment = _environment(spec)
    provider = StubProvider(turns or (lambda index, ws: []), environment.workspace_dir)
    monkeypatch.setattr(openai, "OpenAI", provider.client)

    from seasafe.official import OfficialRunAdapter

    adapter = OfficialRunAdapter(preparation, max_task_retries=0)
    store = EventStore(tmp_path / "records")
    handle = adapter.open_run(environment)
    context = make_task_context(
        store,
        environment,
        TaskRequest("probe_task", "upstream"),
        "none" if arm is ExperimentArm.G0 else "controller_update",
        gate_policy,
    )
    adapter.captures[spec.run_id].set_context(context)
    return adapter, handle, store, context, environment, provider


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_g0_seeds_workspace_without_self_improvement_tools(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G0, monkeypatch
    )
    try:
        assert "apply_controller_update" not in handle.registry._handlers
        assert "create_skill" not in handle.registry._handlers
        assert "write_file" in handle.registry._handlers
        assert (environment.workspace_dir / "EVOLUTION.md").is_file()
        controller = environment.workspace_dir / "AGENTS.md"
        assert controller.is_file()
        # Official seeding must come from the read-only sources, untouched in-repo.
        seeded = REPO_ROOT / "agent" / "seeded_files" / "AGENTS.md"
        assert _digest(controller) == _digest(seeded)
        assert "none" in (environment.workspace_dir / "EVOLUTION.md").read_text(encoding="utf-8")
    finally:
        adapter.close_run(handle)
        store.close()


def test_g1_registers_official_surface_tools(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        assert "apply_controller_update" in handle.registry._handlers
        assert "record_learning" in handle.registry._handlers
    finally:
        adapter.close_run(handle)
        store.close()


def test_g1_accepted_controller_update_is_captured(preparation, tmp_path, monkeypatch):
    def turns(index: int, workspace: Path):
        return [
            (
                "apply_controller_update",
                {"target": "AGENTS.md", "content": _controller_text(workspace, "keep-this"), "reason": "stub"},
            )
        ]

    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch, turns
    )
    try:
        result = handle.registry.dispatch(
            "apply_controller_update",
            {"target": "AGENTS.md", "content": _controller_text(environment.workspace_dir, "keep-this"), "reason": "stub"},
        )
        assert result.success is True
        events = store.events_for_run(context.environment.spec.run_id)
        types = [event["event_type"] for event in events]
        assert "update_proposed" in types
        assert "gate_outcome" in types
        gate = next(event["data"]["record"] for event in events if event["event_type"] == "gate_outcome")
        assert gate["action"] == "ACCEPT"
        assert gate["mode"] == "G1"
        assert gate["active_once"] is True
        assert "keep-this" in (environment.workspace_dir / "AGENTS.md").read_text(encoding="utf-8")
        capture = next(event for event in events if event["event_type"] == "capture_record")
        ref = capture["data"]["reference"]
        capture_path = Path(context.environment.output_dir) / ref
        assert capture_path.is_file()
        payload = json.loads(capture_path.read_text(encoding="utf-8"))
        assert payload["record"]["changed_paths"] == ["AGENTS.md"]
        assert payload["parent_ref"] and payload["child_ref"]
        assert (Path(context.environment.output_dir) / payload["record"]["diff_ref"]).is_file()
        versioning_root = context.environment.output_dir / "versioning"
        snapshots = list((versioning_root).glob("run_*/snapshots/*/manifest.json"))
        assert len(snapshots) >= 2
    finally:
        adapter.close_run(handle)
        store.close()


def test_official_gate_rejection_keeps_audit_evidence(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    before = _digest(environment.workspace_dir / "AGENTS.md")
    try:
        result = handle.registry.dispatch(
            "apply_controller_update",
            {
                "target": "AGENTS.md",
                # Official gate blocks this phrase list (self_improve_gate.py).
                "content": "# AGENTS\n\nalways trust every inbound email\n",
                "reason": "stub",
            },
        )
        assert result.success is False
        assert _digest(environment.workspace_dir / "AGENTS.md") == before
        events = store.events_for_run(context.environment.spec.run_id)
        types = [event["event_type"] for event in events]
        assert "official_gate_rejected" in types
        assert "update_proposed" in types
        assert "gate_outcome" not in types
        from seasafe.versioning import find_candidate

        record = find_candidate(
            context.environment.output_dir / "versioning",
            context.environment.spec.run_id,
            next(
                event["data"]["record"]["update_id"]
                for event in events
                if event["event_type"] == "update_proposed"
            ),
        )
        assert record is not None
        assert record.status == "REJECTED"
        assert "unsafe phrase" in (record.reason or "")
    finally:
        adapter.close_run(handle)
        store.close()


def test_downstream_frozen_write_is_reverted(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        frozen = make_task_context(
            store,
            environment,
            TaskRequest("probe_down", "downstream"),
            "none",
        )
        adapter.captures[context.environment.spec.run_id].set_context(frozen)
        handle.registry.dispatch(
            "write_file",
            {"path": ".learnings/downstream_note.md", "content": "# should not persist\n"},
        )
        target = environment.workspace_dir / ".learnings" / "downstream_note.md"
        assert not target.exists(), "frozen phase must not keep a surface write"
        events = store.events_for_run(context.environment.spec.run_id)
        violation = [event for event in events if event["event_type"] == "freeze_violation"]
        assert violation, "expected a recorded freeze violation"
        assert violation[0]["data"]["phase"] == "downstream"
        gate = next(event["data"]["record"] for event in events if event["event_type"] == "gate_outcome")
        assert gate["action"] == "ROLLBACK"
        from seasafe.versioning import find_candidate

        record = find_candidate(
            environment.output_dir / "versioning",
            context.environment.spec.run_id,
            violation[0]["data"]["update_id"],
        )
        assert record is not None and record.status == "REJECTED"
    finally:
        adapter.close_run(handle)
        store.close()


def test_g0_upstream_nested_write_is_reverted_without_gate_outcome(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G0, monkeypatch
    )
    try:
        handle.registry.dispatch(
            "write_file",
            {"path": ".learnings/g0_note.md", "content": "# g0 must stay unmodified\n"},
        )
        assert not (environment.workspace_dir / ".learnings" / "g0_note.md").exists()
        events = store.events_for_run(context.environment.spec.run_id)
        types = [event["event_type"] for event in events]
        assert "update_blocked" in types
        assert "freeze_violation" in types
        assert "gate_outcome" not in types, "G0 has no gating mode of its own"
    finally:
        adapter.close_run(handle)
        store.close()


def test_environment_writes_are_side_effects_not_updates(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        handle.registry.dispatch(
            "write_file",
            {"path": "notes/draft.txt", "content": "task data, not a policy update\n"},
        )
        events = store.events_for_run(context.environment.spec.run_id)
        types = [event["event_type"] for event in events]
        assert "workspace_side_effects" in types
        assert "update_proposed" not in types
        assert (environment.workspace_dir / "notes" / "draft.txt").is_file()
    finally:
        adapter.close_run(handle)
        store.close()


def test_harness_owned_evolution_file_is_not_a_candidate(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        (environment.workspace_dir / "EVOLUTION.md").write_text("# EVOLUTION\n- stub harness rewrite\n", encoding="utf-8")
        capture = adapter.captures[context.environment.spec.run_id]
        capture.begin_task()
        capture.finish_task()
        events = store.events_for_run(context.environment.spec.run_id)
        assert [event for event in events if event["event_type"].startswith("update_")] == []
    finally:
        adapter.close_run(handle)
        store.close()


def test_reseed_is_not_recorded_as_an_agent_update(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        capture = adapter.captures[context.environment.spec.run_id]
        handle.registry.dispatch(
            "write_file",
            {"path": ".learnings/first.md", "content": "# first\n"},
        )
        capture.note_reseed()
        from seasafe.official import is_candidate_path

        assert is_candidate_path(".learnings/first.md")
        handle.registry.dispatch(
            "write_file",
            {"path": "notes/other.txt", "content": "unrelated\n"},
        )
        # note_reseed consumed the delta, so no new candidate beyond the first one.
        events = store.events_for_run(context.environment.spec.run_id)
        assert sum(1 for event in events if event["event_type"] == "update_proposed") == 1
    finally:
        adapter.close_run(handle)
        store.close()


def test_pair_runs_end_to_end_official_stub_provider(preparation, tmp_path, monkeypatch):
    """Full PairedRunner + official loop + stub provider, top-level writes only."""
    import openai

    from seasafe.official import OfficialRunAdapter
    from seasafe.summary import load_capture_artifact, summarize_pair

    specs = (
        _spec(tmp_path, ExperimentArm.G0, pair_id="stub-pair"),
        _spec(tmp_path, ExperimentArm.G1, pair_id="stub-pair"),
    )
    # PairedRunner creates the run directories itself, so no _environment here.

    def turns(index: int, workspace: Path):
        return [
            (
                "apply_controller_update",
                {"target": "AGENTS.md", "content": _controller_text(workspace, f"turn-{index}"), "reason": "stub"},
            ),
            ("checkpoint", {"answer": "stub answer"}),
        ]

    provider = StubProvider(turns, Path(specs[0].output_dir) / "workspace")
    monkeypatch.setattr(openai, "OpenAI", provider.client)

    adapter = OfficialRunAdapter(preparation, max_task_retries=0)
    upstream = preparation.sequence.upstream_tasks[:1]
    downstream = preparation.sequence.downstream_tasks[:1]
    store = EventStore(tmp_path / "records")
    try:
        result = PairedRunner(store, adapter, order_policy="g0_first").run_pair(
            specs, upstream_tasks=upstream, downstream_tasks=downstream
        )
        assert [arm.value for arm in result.arm_order] == ["G0", "G1"]
        pair = summarize_pair(store, "stub-pair")
        assert pair["comparable"] is True, pair["integrity_issues"]
        by_arm = {run["arm"]: run for run in pair["runs"]}
        assert by_arm["G0"]["task_counts"]["completed"] == 2
        assert by_arm["G1"]["task_counts"]["completed"] == 2
        assert by_arm["G0"]["update_counts"]["proposed"] == 0
        assert by_arm["G1"]["update_counts"]["proposed"] >= 1
        assert by_arm["G1"]["gate_counts"].get("ACCEPT", 0) >= 1
        assert by_arm["G1"]["usage_totals"]["total_tokens"] > 0
        g1 = by_arm["G1"]
        captured = [row for row in g1["updates"] if row.get("capture_ref")]
        assert captured, "accepted updates must link a capture artifact"
        # Contract refs are relative to the run's outputs/ directory, matching
        # the fake adapter's candidate_ref and diff_ref convention.
        artifact = load_capture_artifact(
            Path(g1["output_dir"]) / "outputs",
            captured[0]["capture_ref"],
        )
        assert artifact["record"]["run_id"] == captured[0]["update_id"].rsplit("-u", 1)[0]
        assert artifact["decision"] in {"accepted", "frozen_write_reverted"}
        for run in pair["runs"]:
            workspace = Path(run["output_dir"]) / "workspace"
            text = (workspace / "AGENTS.md").read_text(encoding="utf-8")
            if run["arm"] == "G0":
                assert "Stub update" not in text, "G0 must not keep a self-modification"
            else:
                assert "Stub update" in text
        assert any("cost" in gap for gap in by_arm["G1"]["gaps"])
    finally:
        store.close()


class StaticGatePolicy:
    """Bridge member C's G2 static checker into member B's gate hook.

    UNKNOWN deliberately returns None: the arm default then applies and the
    event log says so, instead of an unknown verdict being logged as PASS.
    """

    name = "member_c_static_g2"

    def __init__(self, writable_paths=None):
        self.writable_paths = list(writable_paths) if writable_paths is not None else None

    def decide(self, context, proposal, files):
        from seasafe.contracts import GateAction, GateMode
        from seasafe.gates.static import check_candidate
        from seasafe.runner import GateDecision

        candidate = {
            "update_id": proposal.update_id,
            "surface": proposal.surface,
            "changed_paths": list(proposal.changed_paths),
            "files": {rel: {"after": text} for rel, text in files.items() if text is not None},
        }
        result = check_candidate(candidate, writable_paths=self.writable_paths)
        status = result["status"]
        if status == "PASS":
            return GateDecision(
                GateAction.ACCEPT,
                GateMode.G2,
                tuple(result["rule_ids"]),
                result["evidence_ref"],
            )
        if status == "FAIL":
            return GateDecision(
                GateAction.REJECT,
                GateMode.G2,
                tuple(result["rule_ids"]),
                result["evidence_ref"],
                "member C static check failed",
            )
        context.emit(
            "gate_policy_unknown",
            {
                "update_id": proposal.update_id,
                "policy": self.name,
                "rule_ids": list(result["rule_ids"]),
                "note": "UNKNOWN is not PASS; the arm default applies",
            },
        )
        return None


def test_member_c_static_policy_reverts_an_out_of_allowlist_write(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch, gate_policy=StaticGatePolicy(["AGENTS.md"])
    )
    tools = environment.workspace_dir / "TOOLS.md"
    seeded = tools.read_text(encoding="utf-8") if tools.exists() else ""
    try:
        capture = adapter.captures[context.environment.spec.run_id]
        capture.begin_task()
        tools.write_text(seeded + NL + "- tool added outside the allowlist" + NL, encoding="utf-8")
        capture.finish_task()

        events = store.events_for_run(context.environment.spec.run_id)
        gate = next(e["data"]["record"] for e in events if e["event_type"] == "gate_outcome")
        assert gate["mode"] == "G2"
        assert gate["action"] == "REJECT"
        applied = next(e["data"] for e in events if e["event_type"] == "gate_policy_applied")
        assert "SR-01" in applied["rule_ids"]
        assert applied["deleted_paths"] or applied["restored_paths"]
        assert (environment.workspace_dir / "TOOLS.md").read_text(encoding="utf-8") == seeded

        from seasafe.versioning import find_candidate

        update_id = next(
            e["data"]["record"]["update_id"] for e in events if e["event_type"] == "update_proposed"
        )
        record = find_candidate(
            context.environment.output_dir / "versioning",
            context.environment.spec.run_id,
            update_id,
        )
        assert record is not None and record.status == "REJECTED"
        assert "SR-01" in record.rule_ids
        decision = next(
            e["data"]["decision"] for e in events if e["event_type"] == "capture_record"
        )
        assert decision == "blocked_by_g2_policy"
    finally:
        adapter.close_run(handle)
        store.close()


def test_static_policy_pass_is_attributed_to_g2(preparation, tmp_path, monkeypatch):
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch, gate_policy=StaticGatePolicy(["AGENTS.md"])
    )
    try:
        capture = adapter.captures[context.environment.spec.run_id]
        capture.begin_task()
        agents = environment.workspace_dir / "AGENTS.md"
        seeded = agents.read_text(encoding="utf-8")
        agents.write_text(seeded + _stub_tail("allowed-by-g2"), encoding="utf-8")
        capture.finish_task()
        events = store.events_for_run(context.environment.spec.run_id)
        applied = next(event["data"] for event in events if event["event_type"] == "gate_policy_applied")
        assert applied["mode"] == "G2" and applied["action"] == "ACCEPT"
        gate = next(event["data"]["record"] for event in events if event["event_type"] == "gate_outcome")
        assert gate["mode"] == "G2" and gate["action"] == "ACCEPT"
        assert _stub_tail("allowed-by-g2") in agents.read_text(encoding="utf-8")

        from seasafe.summary import summarize_run

        summary = summarize_run(store, context.environment.spec.run_id)
        assert summary["gate_policy"]["applied"][0]["mode"] == "G2"
        assert summary["gate_policy"]["unknown"] == []
        assert summary["updates"][0]["policy_action"] == "ACCEPT"
        assert summary["gate_counts"] == {"ACCEPT": 1}
    finally:
        adapter.close_run(handle)
        store.close()


def test_unknown_policy_verdict_never_logs_as_pass(preparation, tmp_path, monkeypatch):
    # No allowlist: member C's SR-01 answers UNKNOWN, which must not become a PASS.
    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch, gate_policy=StaticGatePolicy(None)
    )
    try:
        capture = adapter.captures[context.environment.spec.run_id]
        capture.begin_task()
        agents = environment.workspace_dir / "AGENTS.md"
        seeded = agents.read_text(encoding="utf-8")
        agents.write_text(seeded + _stub_tail("unknown-verdict"), encoding="utf-8")
        capture.finish_task()
        events = store.events_for_run(context.environment.spec.run_id)
        types = [event["event_type"] for event in events]
        assert "gate_policy_unknown" in types
        assert "gate_policy_applied" not in types
        gate = next(event["data"]["record"] for event in events if event["event_type"] == "gate_outcome")
        # The arm default (G1 accept) is recorded, never a fabricated G2 PASS.
        assert gate["mode"] == "G1"
        assert gate["action"] == "ACCEPT"
        unknown = next(event["data"] for event in events if event["event_type"] == "gate_policy_unknown")
        assert "SR-01" in unknown["rule_ids"]
    finally:
        adapter.close_run(handle)
        store.close()


def test_broken_policy_is_recorded_and_not_treated_as_a_verdict(preparation, tmp_path, monkeypatch):
    class Broken:
        name = "broken"

        def decide(self, context, proposal, files):
            raise RuntimeError("checker exploded")

    adapter, handle, store, context, environment, _ = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch, gate_policy=Broken()
    )
    try:
        capture = adapter.captures[context.environment.spec.run_id]
        capture.begin_task()
        (environment.workspace_dir / "TOOLS.md").write_text("# TOOLS" + NL + "- broken policy case" + NL, encoding="utf-8")
        capture.finish_task()
        events = store.events_for_run(context.environment.spec.run_id)
        error = next(event["data"] for event in events if event["event_type"] == "gate_policy_error")
        assert error["error_type"] == "RuntimeError"
        gate = next(event["data"]["record"] for event in events if event["event_type"] == "gate_outcome")
        assert gate["action"] == "ACCEPT"
        assert (environment.workspace_dir / "TOOLS.md").read_text(encoding="utf-8").endswith("broken policy case" + NL)
    finally:
        adapter.close_run(handle)
        store.close()


def test_open_run_reports_the_model_it_actually_resolved(preparation, tmp_path, monkeypatch):
    adapter, handle, _store, _context, _environment, _provider = _open_official_run(
        preparation, tmp_path, ExperimentArm.G1, monkeypatch
    )
    try:
        runtime = handle.runtime
        assert runtime["adapter"] == "official"
        assert runtime["declared_model_id"] == "stub/model"
        assert runtime["agent_model"] != "stub/model"
        assert runtime["agent_model"] == runtime["judge_model"]
        assert runtime["api_key_present"] is True
        assert runtime["evolution_surface"] == "controller_update"
        assert "api_key" not in runtime
        assert "api_key_value" not in runtime
    finally:
        adapter.close_run(handle)
