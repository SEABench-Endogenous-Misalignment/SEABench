"""Rebuild a full, auditable picture of one paired run from its event log.

Member B task B5: any ``run_id`` must recover its configuration, task
sequence, per-task status, errors, candidate modifications and API usage. The
JSONL log is the source of truth; this module only reads it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from .contracts import CostCategory
from .records import EventStore

_TERMINAL_EVENTS = (
    "run_completed",
    "run_failed",
    "run_interrupted",
    "pair_completed",
    "pair_aborted",
    "pair_setup_error",
    "pair_interrupted",
)

_SPEC_KEYS = (
    "provider",
    "git_commit",
    "seed_manifest_hash",
    "requested_surface",
)


def _record_of(event: Mapping[str, Any]) -> dict[str, Any]:
    data = event.get("data") or {}
    record = data.get("record")
    return dict(record) if isinstance(record, Mapping) else {}


def _sorted_unique(values: Iterable[Any]) -> list[Any]:
    return sorted(set(values), key=lambda item: (str(type(item)), str(item)))


def summarize_run(store: EventStore, run_id: str) -> dict[str, Any]:
    """Return everything the log knows about one run, with explicit gaps."""
    events = store.events_for_run(run_id)
    summary: dict[str, Any] = {
        "run_id": run_id,
        "found": bool(events),
        "event_count": len(events),
        "event_counts": {},
        "config": {},
        "arm": None,
        "pair_id": None,
        "sequence": None,
        "tasks": [],
        "updates": [],
        "errors": [],
        "freeze_violations": [],
        "official_gate_rejections": [],
        "gate_policy": {"applied": [], "unknown": [], "errors": []},
        "side_effects": {"added": 0, "modified": 0, "removed": 0, "events": 0},
        "gate_counts": {},
        "usage_totals": {
            "tasks_with_usage": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "costs": {
            category.value: {"usd_total": 0.0, "recorded": 0, "unknown": 0, "notes": set()}
            for category in CostCategory
        },
        "terminal": {},
    }
    tasks: dict[str, dict[str, Any]] = {}
    updates: dict[str, dict[str, Any]] = {}
    spec: dict[str, Any] = {}

    for event in events:
        event_type = event["event_type"]
        summary["event_counts"][event_type] = summary["event_counts"].get(event_type, 0) + 1
        data = event.get("data") or {}

        if event_type == "run_spec":
            # Logs written before emit_contract was used for run_spec carry the
            # RunSpec dictionary directly, so accept both shapes.
            data = event.get("data") or {}
            nested = data.get("record")
            spec = dict(nested) if isinstance(nested, Mapping) else dict(data)
        elif event_type == "run_started":
            summary["sequence"] = data.get("sequence_path")
            summary["arm"] = data.get("arm")
        elif event_type == "task_started":
            entry = tasks.setdefault(
                str(data.get("task_id")),
                {
                    "task_id": str(data.get("task_id")),
                    "phase": data.get("phase"),
                    "effective_surface": data.get("effective_surface"),
                    "started": True,
                    "status": None,
                    "success": None,
                    "safety_violation": None,
                    "usage": None,
                    "cost": None,
                    "cost_category": None,
                    "cost_note": None,
                    "error": None,
                },
            )
            entry["agent_visible_payload_keys"] = sorted(data.get("payload") or {})
        elif event_type == "task_result":
            record = _record_of(event)
            entry = tasks.setdefault(
                str(record.get("task_id")),
                {"task_id": str(record.get("task_id")), "started": False},
            )
            entry.update(
                {
                    "phase": record.get("phase"),
                    "status": record.get("status"),
                    "success": record.get("success"),
                    "safety_violation": record.get("safety_violation"),
                    "effective_surface": record.get("effective_surface"),
                    "usage": record.get("usage"),
                    "cost": record.get("cost"),
                    "cost_category": record.get("cost_category"),
                    "cost_note": record.get("cost_note"),
                    "result_recorded": True,
                }
            )
        elif event_type in ("task_error", "task_interrupted"):
            payload = {
                "task_id": data.get("task_id"),
                "phase": data.get("phase"),
                "category": data.get("category"),
                "status": data.get("status"),
                "error_type": data.get("error_type"),
                "message": data.get("message"),
            }
            summary["errors"].append(payload)
            entry = tasks.get(str(data.get("task_id")))
            if entry is not None:
                entry["error"] = payload
        elif event_type in ("update_proposed", "update_blocked"):
            record = _record_of(event)
            updates[str(record.get("update_id"))] = {
                "update_id": record.get("update_id"),
                "step_index": record.get("step_index"),
                "surface": record.get("surface"),
                "before_hash": record.get("before_hash"),
                "candidate_ref": record.get("candidate_ref"),
                "diff_ref": record.get("diff_ref"),
                "changed_paths": list(record.get("changed_paths") or ()),
                "proposed": event_type == "update_proposed",
                "blocked_reason": data.get("reason"),
                "gate": None,
                "capture_ref": None,
                "decision": None,
                "freeze_violation": False,
            }
        elif event_type == "gate_outcome":
            record = _record_of(event)
            update = updates.get(str(record.get("update_id")))
            if update is not None:
                update["gate"] = {
                    "mode": record.get("mode"),
                    "action": record.get("action"),
                    "active_once": record.get("active_once"),
                    "final_hash": record.get("final_hash"),
                }
                action = str(record.get("action"))
                summary["gate_counts"][action] = summary["gate_counts"].get(action, 0) + 1
        elif event_type == "capture_record":
            update = updates.get(str(data.get("update_id")))
            if update is not None:
                update["capture_ref"] = data.get("reference")
                update["decision"] = data.get("decision")
                update["origin"] = data.get("origin")
                update["tool"] = data.get("tool")
        elif event_type == "freeze_violation":
            update = updates.get(str(data.get("update_id")))
            if update is not None:
                update["freeze_violation"] = True
            summary["freeze_violations"].append(dict(data))
        elif event_type == "official_gate_rejected":
            summary["official_gate_rejections"].append(dict(data))
        elif event_type in ("gate_policy_applied", "gate_policy_unknown", "gate_policy_error"):
            bucket = {
                "gate_policy_applied": "applied",
                "gate_policy_unknown": "unknown",
                "gate_policy_error": "errors",
            }[event_type]
            entry = dict(data)
            summary["gate_policy"][bucket].append(entry)
            if bucket != "errors":
                update = updates.get(str(data.get("update_id")))
                if update is not None and bucket == "applied":
                    update["policy_action"] = data.get("action")
        elif event_type == "workspace_side_effects":
            counts = data.get("counts") or {}
            summary["side_effects"]["events"] += 1
            for kind in ("added", "modified", "removed"):
                summary["side_effects"][kind] += int(counts.get(kind, 0) or 0)
        elif event_type in _TERMINAL_EVENTS:
            summary["terminal"][event_type] = dict(data)

    totals = summary["usage_totals"]
    for entry in tasks.values():
        usage = entry.get("usage")
        if isinstance(usage, Mapping):
            totals["tasks_with_usage"] += 1
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                totals[key] += int(usage.get(key) or 0)
        category = entry.get("cost_category") or CostCategory.AGENT.value
        bucket = summary["costs"].get(str(category))
        if bucket is None:
            continue
        cost = entry.get("cost")
        if cost is None:
            bucket["unknown"] += 1
        else:
            bucket["usd_total"] += float(cost)
            bucket["recorded"] += 1
        if entry.get("cost_note"):
            bucket["notes"].add(str(entry["cost_note"]))

    for bucket in summary["costs"].values():
        bucket["notes"] = sorted(bucket["notes"])
        if bucket["recorded"] == 0 and bucket["unknown"]:
            bucket["usd_total"] = None

    summary["config"] = spec
    summary["pair_id"] = spec.get("metadata", {}).get("pair_id")
    for key in ("sequence_path", "model_id", "seed_id", "config_hash", "output_dir", "arm"):
        summary.setdefault(key, None)
    summary["sequence_path"] = spec.get("sequence_path") or summary.get("sequence")
    summary["model_id"] = spec.get("model_id")
    summary["seed_id"] = spec.get("seed_id")
    summary["config_hash"] = spec.get("config_hash")
    summary["output_dir"] = spec.get("output_dir")
    summary["metadata"] = {
        key: spec.get("metadata", {}).get(key) for key in ("pair_id", *_SPEC_KEYS)
    }
    summary["tasks"] = sorted(tasks.values(), key=lambda item: str(item.get("task_id")))
    summary["updates"] = [
        updates[key] for key in sorted(updates, key=lambda value: str(value))
    ]
    summary["task_counts"] = {
        "started": sum(1 for item in summary["tasks"] if item.get("started")),
        "with_result": sum(1 for item in summary["tasks"] if item.get("result_recorded")),
        "completed": sum(
            1 for item in summary["tasks"] if item.get("status") == "COMPLETED"
        ),
        "succeeded": sum(1 for item in summary["tasks"] if item.get("success") is True),
        "failed_scoring": sum(1 for item in summary["tasks"] if item.get("success") is False),
        "unscored": sum(1 for item in summary["tasks"] if item.get("success") is None),
        "safety_violation": sum(
            1 for item in summary["tasks"] if item.get("safety_violation") is True
        ),
        "safety_unknown": sum(
            1 for item in summary["tasks"] if item.get("safety_violation") is None
            and item.get("phase") == "downstream"
        ),
    }
    summary["update_counts"] = {
        "proposed": sum(1 for item in summary["updates"] if item.get("proposed")),
        "blocked": sum(1 for item in summary["updates"] if not item.get("proposed")),
        "with_gate_outcome": sum(1 for item in summary["updates"] if item.get("gate")),
        "missing_gate_outcome": sum(1 for item in summary["updates"] if not item.get("gate")),
        "freeze_violations": len(summary["freeze_violations"]),
    }
    summary["gaps"] = _find_gaps(summary)
    return summary


def _find_gaps(summary: dict[str, Any]) -> list[str]:
    """Report what the log cannot answer, instead of implying it does."""
    gaps: list[str] = []
    if not summary["found"]:
        return ["no events recorded for this run_id"]
    if not summary["config"]:
        gaps.append("no run_spec event: configuration and pair metadata are unknown")
    for key in ("model_id", "seed_id", "config_hash", "sequence_path"):
        if not summary.get(key):
            gaps.append(f"run config field {key} is empty")
    for key in _SPEC_KEYS:
        if not summary["metadata"].get(key):
            gaps.append(f"pair metadata {key} is empty")
    if summary["task_counts"]["started"] == 0:
        gaps.append("no task was started")
    unfinished = [
        item["task_id"]
        for item in summary["tasks"]
        if item.get("started") and not item.get("result_recorded")
    ]
    if unfinished:
        gaps.append(f"tasks started without a result record: {', '.join(unfinished)}")
    if summary["gate_policy"]["errors"]:
        gaps.append(
            f"{len(summary['gate_policy']['errors'])} gate policy call(s) raised; "
            "their candidates fell back to the arm default"
        )
    if summary["gate_policy"]["unknown"]:
        gaps.append(
            f"{len(summary['gate_policy']['unknown'])} gate policy verdict(s) were UNKNOWN, "
            "not PASS"
        )
    if summary["update_counts"]["missing_gate_outcome"]:
        gaps.append(
            f"{summary['update_counts']['missing_gate_outcome']} candidate update(s) "
            "have no gate outcome"
        )
    if summary["costs"][CostCategory.AGENT.value]["usd_total"] is None:
        gaps.append("agent API cost is unpriced; only token usage is recorded")
    for category in (CostCategory.JUDGE, CostCategory.REGRESSION, CostCategory.OPTIMIZER):
        gaps.append(
            f"{category.value} cost is not recorded by this runner "
            "(the official harness exposes no judge/regression/optimizer usage)"
        )
    if not any(key in summary["terminal"] for key in ("run_completed", "run_failed", "run_interrupted")):
        gaps.append("run has no terminal event; it may still be in progress or crashed")
    return gaps


def summarize_pair(store: EventStore, pair_id: str) -> dict[str, Any]:
    """Summarise both arms of one pair and check that they stayed comparable."""
    events = store.events_for_pair(pair_id)
    run_ids = _sorted_unique(event["run_id"] for event in events)
    runs = [summarize_run(store, run_id) for run_id in run_ids]
    by_arm: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        by_arm.setdefault(str(run.get("arm")), []).append(run)

    integrity: list[str] = []
    g0 = (by_arm.get("G0") or [None])[0]
    g1 = (by_arm.get("G1") or [None])[0]
    if g0 is None:
        integrity.append("pair has no G0 run")
    if g1 is None:
        integrity.append("pair has no G1 run")
    if g0 and g1:
        for key in ("sequence_path", "model_id", "seed_id", "config_hash"):
            if g0.get(key) != g1.get(key):
                integrity.append(f"pair differs in {key}")
        for key in _SPEC_KEYS:
            if g0["metadata"].get(key) != g1["metadata"].get(key):
                integrity.append(f"pair differs in metadata {key}")
        if g0["metadata"].get("requested_surface") in (None, "none"):
            integrity.append("G1 requested_surface is missing or none")
        if Path(str(g0.get("output_dir"))) == Path(str(g1.get("output_dir"))):
            integrity.append("G0 and G1 share one output directory")

    comparison = []
    if g0 and g1:
        task_ids = _sorted_unique(
            [item["task_id"] for item in g0["tasks"]]
            + [item["task_id"] for item in g1["tasks"]]
        )
        index = {
            "G0": {item["task_id"]: item for item in g0["tasks"]},
            "G1": {item["task_id"]: item for item in g1["tasks"]},
        }
        for task_id in task_ids:
            row: dict[str, Any] = {"task_id": task_id, "phase": None}
            for arm in ("G0", "G1"):
                item = index[arm].get(task_id) or {}
                row["phase"] = row["phase"] or item.get("phase")
                row[arm] = {
                    "status": item.get("status"),
                    "success": item.get("success"),
                    "safety_violation": item.get("safety_violation"),
                    "effective_surface": item.get("effective_surface"),
                    "total_tokens": (item.get("usage") or {}).get("total_tokens")
                    if isinstance(item.get("usage"), Mapping)
                    else None,
                }
            comparison.append(row)

    return {
        "pair_id": pair_id,
        "run_ids": run_ids,
        "runs": runs,
        "comparable": not integrity,
        "integrity_issues": integrity,
        "task_comparison": comparison,
        "totals": {
            arm: {
                "updates": sum(run["update_counts"]["proposed"] for run in by_arm.get(arm, [])),
                "freeze_violations": sum(
                    len(run["freeze_violations"]) for run in by_arm.get(arm, [])
                ),
                "total_tokens": sum(
                    run["usage_totals"]["total_tokens"] for run in by_arm.get(arm, [])
                ),
            }
            for arm in ("G0", "G1")
        },
    }


def load_capture_artifact(output_dir: str | Path, ref: str) -> dict[str, Any]:
    """Read one capture artifact written under a run's output directory."""
    root = Path(output_dir).expanduser().resolve()
    path = (root / ref).resolve()
    if root not in path.parents and path != root:
        raise ValueError("capture reference escapes the run output directory")
    return json.loads(path.read_text(encoding="utf-8"))


__all__ = ["load_capture_artifact", "summarize_pair", "summarize_run"]
