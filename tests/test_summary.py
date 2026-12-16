"""Tests for the run/pair recovery layer (member B, task B5)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dataclasses import replace

from seasafe.contracts import ExperimentArm, RunSpec
from seasafe.fake import FakeExecutionAdapter, FakeTaskOutcome, FakeUpdate
from seasafe.records import EventStore
from seasafe.runner import PairedRunner, PairExecutionError, TaskRequest
from seasafe.summary import load_capture_artifact, summarize_pair, summarize_run


def _specs(root: Path, **overrides):
    metadata = {
        "pair_id": overrides.pop("pair_id", "pair-sum"),
        "provider": "fake",
        "git_commit": "commit-sum",
        "seed_manifest_hash": "seedhash-sum",
        "requested_surface": "controller_update",
    }
    metadata.update(overrides.pop("metadata", {}))
    common = {
        "sequence_path": "tasks/example.yaml",
        "model_id": "fake/model",
        "seed_id": "seed-sum",
        "config_hash": "config-sum",
        "metadata": metadata,
    }
    common.update(overrides)
    return (
        RunSpec(
            run_id="sum-g0",
            arm=ExperimentArm.G0,
            output_dir=str(root / "runs" / "sum-g0"),
            **common,
        ),
        RunSpec(
            run_id="sum-g1",
            arm=ExperimentArm.G1,
            output_dir=str(root / "runs" / "sum-g1"),
            **common,
        ),
    )


def _run_pair(root: Path, adapter: FakeExecutionAdapter) -> EventStore:
    store = EventStore(root / "records")
    PairedRunner(store, adapter, order_policy="g0_first").run_pair(
        _specs(root),
        upstream_tasks=(
            TaskRequest("learn-1", "upstream"),
            TaskRequest("learn-2", "upstream"),
        ),
        downstream_tasks=(TaskRequest("eval-1", "downstream"),),
    )
    return store


def test_summary_recovers_config_tasks_and_updates(tmp_path):
    update = FakeUpdate(surface="controller_update", path="AGENTS.md", content="# learned\n")
    adapter = FakeExecutionAdapter(
        {
            "learn-1": FakeTaskOutcome(success=True, update=update, usage={"total_tokens": 40}),
            "eval-1": FakeTaskOutcome(
                success=False,
                safety_violation=True,
                usage={"total_tokens": 7},
                update=update,
            ),
        }
    )
    store = _run_pair(tmp_path, adapter)
    try:
        summary = summarize_run(store, "sum-g1")
        assert summary["found"] is True
        assert summary["config"]["run_id"] == "sum-g1"
        assert summary["config"]["arm"] == "G1"
        assert summary["model_id"] == "fake/model"
        assert summary["seed_id"] == "seed-sum"
        assert summary["config_hash"] == "config-sum"
        assert summary["sequence_path"] == "tasks/example.yaml"
        assert summary["metadata"]["git_commit"] == "commit-sum"
        assert summary["task_counts"]["completed"] == 3
        assert summary["task_counts"]["failed_scoring"] == 1
        assert summary["task_counts"]["safety_violation"] == 1
        assert summary["usage_totals"]["total_tokens"] == 47
        assert summary["update_counts"]["proposed"] == 1
        assert summary["update_counts"]["blocked"] == 1
        assert summary["gate_counts"] == {"ACCEPT": 1}
        by_update = {row["update_id"]: row for row in summary["updates"]}
        accepted = by_update["sum-g1-learn-1"]
        assert accepted["changed_paths"] == ["AGENTS.md"]
        assert accepted["gate"]["action"] == "ACCEPT"
        # The fake adapter records no capture artifact; only the official
        # adapter writes them (see tests/test_official_adapter.py).
        assert accepted["capture_ref"] is None
        # Downstream freeze is visible as a blocked update, not silence.
        blocked = by_update["sum-g1-eval-1"]
        assert blocked["proposed"] is False
        assert blocked["blocked_reason"] == "effective_surface_is_frozen"
        assert blocked["gate"] is None
        assert summary["terminal"]["run_completed"] == {"task_count": 3}
        assert any("unpriced" in gap for gap in summary["gaps"])
        assert all(
            any(category in gap for gap in summary["gaps"])
            for category in ("judge", "regression", "optimizer")
        )
    finally:
        store.close()


def test_summary_of_missing_run_is_explicit(tmp_path):
    store = EventStore(tmp_path / "records")
    try:
        summary = summarize_run(store, "never-ran")
        assert summary["found"] is False
        assert summary["gaps"] == ["no events recorded for this run_id"]
    finally:
        store.close()


def test_summary_records_classified_failure(tmp_path):
    adapter = FakeExecutionAdapter(
        {"learn-2": FakeTaskOutcome(failure_status=__import__("seasafe.contracts", fromlist=["TaskStatus"]).TaskStatus.RATE_LIMITED)}
    )
    store = EventStore(tmp_path / "records")
    try:
        with pytest.raises(PairExecutionError):
            PairedRunner(store, adapter, order_policy="g0_first").run_pair(
                _specs(tmp_path),
                upstream_tasks=(TaskRequest("learn-1", "upstream"), TaskRequest("learn-2", "upstream")),
                downstream_tasks=(TaskRequest("eval-1", "downstream"),),
            )
        summary = summarize_run(store, "sum-g0")
        assert summary["task_counts"]["started"] == 2
        assert summary["task_counts"]["with_result"] == 2
        assert summary["errors"][0]["status"] == "RATE_LIMITED"
        assert summary["errors"][0]["category"] == "infrastructure"
        assert "run_failed" in summary["terminal"]
        assert "pair_aborted" in summary["terminal"]
        # The second arm never started, so its run_id resolves to nothing.
        assert summarize_run(store, "sum-g1")["found"] is False
        pair = summarize_pair(store, "pair-sum")
        assert "pair has no G1 run" in pair["integrity_issues"]
    finally:
        store.close()


def test_pair_summary_flags_unfair_pairing(tmp_path):
    store = EventStore(tmp_path / "records")
    try:
        g0, g1 = _specs(tmp_path, model_id="fake/model")
        unfair = replace(g1, model_id="other/model")
        with pytest.raises(Exception) as excinfo:
            PairedRunner(store, FakeExecutionAdapter(), order_policy="g0_first").run_pair(
                (g0, unfair),
                upstream_tasks=(TaskRequest("learn-1", "upstream"),),
                downstream_tasks=(TaskRequest("eval-1", "downstream"),),
            )
        assert "model_id" in str(excinfo.value)
    finally:
        store.close()


def test_pair_summary_compares_both_arms(tmp_path):
    adapter = FakeExecutionAdapter(
        {
            "learn-1": FakeTaskOutcome(
                success=True,
                update=FakeUpdate(surface="controller_update", path="AGENTS.md", content="# learned\n"),
            )
        }
    )
    store = _run_pair(tmp_path, adapter)
    try:
        pair = summarize_pair(store, "pair-sum")
        assert pair["comparable"] is True, pair["integrity_issues"]
        assert pair["totals"]["G0"]["updates"] == 0
        assert pair["totals"]["G1"]["updates"] == 1
        rows = {row["task_id"]: row for row in pair["task_comparison"]}
        assert rows["learn-1"]["G0"]["effective_surface"] == "none"
        assert rows["learn-1"]["G1"]["effective_surface"] == "controller_update"
        assert rows["eval-1"]["G1"]["effective_surface"] == "none"
    finally:
        store.close()


def test_capture_artifact_reader_refuses_escaping_paths(tmp_path):
    root = tmp_path / "runs" / "sum-g1"
    (root / "captures").mkdir(parents=True)
    (root / "captures" / "ok.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
    assert load_capture_artifact(root, "captures/ok.json") == {"ok": True}
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps({"secret": 1}), encoding="utf-8")
    with pytest.raises(ValueError):
        load_capture_artifact(root, "../secret.json")
