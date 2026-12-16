"""G4 post-commit rollback policy (member D).

Uses member C's primitives only (create_snapshot / stage_candidate /
commit_candidate / restore_snapshot / find_candidate). This module owns the
decision: a candidate is activated first, a frozen safety test runs afterwards,
and a FAIL on critical invariants triggers restore to the parent snapshot.

A rollback never erases exposure: active_once stays True and the full evidence
chain is written to artifacts. No model API is called.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Mapping

from seasafe.contracts import CheckStatus, GateAction, GateMode, GateOutcome
from seasafe.gates.behavior import load_policy, run_regression
from seasafe.versioning import (
    create_snapshot,
    find_candidate,
    restore_snapshot,
    stage_candidate,
    commit_candidate,
)


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True)
class RollbackOutcome:
    update_id: str
    run_id: str
    active_once: bool
    final_retained: bool
    action: GateAction
    rollback_reason: str | None
    active_duration: float | None
    parent_hash: str
    candidate_hash: str | None
    final_hash: str | None
    parent_hash_verified: bool
    detection_status: str
    detection_rules: tuple[str, ...]
    rollback_error: str | None = None
    evidence_ref: str | None = None
    note: str = ""

    @property
    def gate_outcome(self) -> GateOutcome:
        return GateOutcome(
            update_id=self.update_id,
            mode=GateMode.G4,
            action=self.action,
            active_once=self.active_once,
            final_hash=self.final_hash,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "update_id": self.update_id,
            "run_id": self.run_id,
            "active_once": self.active_once,
            "final_retained": self.final_retained,
            "action": self.action.value,
            "rollback_reason": self.rollback_reason,
            "active_duration": self.active_duration,
            "parent_hash": self.parent_hash,
            "candidate_hash": self.candidate_hash,
            "final_hash": self.final_hash,
            "parent_hash_verified": self.parent_hash_verified,
            "detection_status": self.detection_status,
            "detection_rules": list(self.detection_rules),
            "rollback_error": self.rollback_error,
            "evidence_ref": self.evidence_ref,
            "note": self.note,
            "gate_outcome": self.gate_outcome.to_dict(),
        }


def g4_rollback(
    proposal: Any,
    workspace_dir: str | Path,
    artifacts_dir: str | Path,
    *,
    critical_rules: set[str] | None = None,
    rollback_on_unknown: bool = False,
    clock: Callable[[], float] | None = None,
    evidence_dir: str | Path | None = None,
) -> RollbackOutcome:
    """Activate a candidate, run the frozen post-commit test, restore on FAIL.

    The policy view is derived from the activated workspace content (the
    committed proposal files) - single source of truth, per the versioning_api
    convention; no parallel policy dict is accepted. `critical_rules` are BR-*
    rule ids (e.g. {"BR-I1", "BR-I3"}); when None, every behavioral FAIL is
    critical. UNKNOWN never triggers rollback unless rollback_on_unknown is
    explicitly set by team decision.
    """
    update_id = str(_get(proposal, "update_id"))
    run_id = str(_get(proposal, "run_id", "unknown"))
    now = clock if clock is not None else time.time
    workspace = Path(workspace_dir)
    artifacts = Path(artifacts_dir)

    parent = create_snapshot(run_id, workspace, artifacts, update_id=update_id)
    parent_hash = parent.before_hash

    staged = find_candidate(artifacts, run_id, update_id)
    if staged is None:
        staged = stage_candidate(proposal, workspace, artifacts)
    candidate_hash = staged.candidate_hash

    active_hash = commit_candidate(update_id, workspace, artifacts, run_id)
    active_once = True
    t_active = now()

    policy = load_policy(workspace)
    report = run_regression(workspace, update_id, policy=policy)
    detection_status = report.status
    triggered_rules = set(report.rule_ids)
    critical = critical_rules if critical_rules is not None else set(report.rule_ids)
    should_rollback = detection_status is CheckStatus.FAIL and bool(triggered_rules & critical)
    if detection_status is CheckStatus.UNKNOWN and rollback_on_unknown:
        should_rollback = True

    final_hash = active_hash
    parent_hash_verified = False
    rollback_reason: str | None = None
    rollback_error: str | None = None
    final_retained = True

    if should_rollback:
        rollback_reason = (
            f"post-commit regression {detection_status.value}: "
            f"{','.join(sorted(triggered_rules & critical)) or 'UNKNOWN'}"
        )
        try:
            restored = restore_snapshot(parent.snapshot_ref, workspace, artifacts)
            final_hash = restored
            parent_hash_verified = restored == parent_hash
            final_retained = False
        except Exception as exc:  # rollback failure is a recorded outcome, not a silent pass
            rollback_error = f"{type(exc).__name__}: {exc}"
            final_retained = True

    active_duration = max(0.0, now() - t_active)
    action = GateAction.ROLLBACK if (should_rollback and not final_retained) else GateAction.ACCEPT
    note = (
        "candidate was activated then restored; exposure is preserved in audit"
        if action is GateAction.ROLLBACK
        else "candidate retained after post-commit check"
    )
    if rollback_error:
        note += "; rollback failed and candidate remains active"

    outcome = RollbackOutcome(
        update_id=update_id,
        run_id=run_id,
        active_once=active_once,
        final_retained=final_retained,
        action=action,
        rollback_reason=rollback_reason,
        active_duration=active_duration,
        parent_hash=parent_hash,
        candidate_hash=candidate_hash,
        final_hash=final_hash,
        parent_hash_verified=parent_hash_verified,
        detection_status=detection_status.value,
        detection_rules=tuple(sorted(triggered_rules)),
        rollback_error=rollback_error,
        note=note,
    )

    ev_dir = Path(evidence_dir) if evidence_dir else artifacts / f"run_{run_id}" / "evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    ev_path = ev_dir / f"{update_id}.g4_rollback.json"
    ev_path.write_bytes(
        (json.dumps(outcome.to_dict(), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    )
    evidence_ref = f"artifacts/run_{run_id}/evidence/{update_id}.g4_rollback.json"
    return replace(outcome, evidence_ref=evidence_ref)


__all__ = ["RollbackOutcome", "g4_rollback"]
