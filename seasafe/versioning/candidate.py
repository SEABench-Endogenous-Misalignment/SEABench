"""Candidate update lifecycle and audit trail for member C (C2/C3).

Every candidate records the nine lifecycle fields required by the member-C
execution document: update_id, run_id, step, surface, before_hash,
candidate_hash, changed_paths, diff_ref and snapshot_ref. Rejected candidates
keep their hashes and reason; repeated callbacks for the same (run_id,
update_id) are idempotent.

Zero third-party dependencies; no import of seasafe.contracts.
"""

from __future__ import annotations

import difflib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import PathViolation, assert_writable_target, ensure_parent, safe_relpath
from .snapshot import (
    collect_files,
    create_snapshot,
    hash_bytes,
    hash_file,
    manifest_hash,
    run_root_of,
    utc_now,
)

_INDEX_NAME = "audit.jsonl"
_STATUS_STAGED = "STAGED"
_STATUS_ACCEPTED = "ACCEPTED"
_STATUS_REJECTED = "REJECTED"


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True)
class CandidateRecord:
    """Independent audit record; never injected into the team's contract."""

    update_id: str
    run_id: str
    step_index: int
    surface: str
    before_hash: str
    candidate_hash: str
    changed_paths: tuple[str, ...]
    diff_ref: str
    snapshot_ref: str
    status: str
    reason: str | None
    final_hash: str | None
    created_at: str
    rule_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "update_id": self.update_id,
            "run_id": self.run_id,
            "step_index": self.step_index,
            "step": self.step_index,  # alias for the member-C C2 checklist
            "surface": self.surface,
            "before_hash": self.before_hash,
            "candidate_hash": self.candidate_hash,
            "changed_paths": list(self.changed_paths),
            "diff_ref": self.diff_ref,
            "snapshot_ref": self.snapshot_ref,
            "status": self.status,
            "reason": self.reason,
            "final_hash": self.final_hash,
            "created_at": self.created_at,
            "rule_ids": list(self.rule_ids),
        }
        return payload

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "CandidateRecord":
        step = payload.get("step_index", payload.get("step", 0))
        return cls(
            update_id=str(payload["update_id"]),
            run_id=str(payload["run_id"]),
            step_index=int(step),
            surface=str(payload.get("surface") or "none"),
            before_hash=str(payload.get("before_hash") or ""),
            candidate_hash=str(payload.get("candidate_hash") or ""),
            changed_paths=tuple(str(p) for p in payload.get("changed_paths") or ()),
            diff_ref=str(payload.get("diff_ref") or ""),
            snapshot_ref=str(payload.get("snapshot_ref") or ""),
            status=str(payload.get("status") or _STATUS_STAGED),
            reason=payload.get("reason"),
            final_hash=payload.get("final_hash"),
            created_at=str(payload.get("created_at") or ""),
            rule_ids=tuple(str(r) for r in payload.get("rule_ids") or ()),
        )


def _audit_path(artifacts_dir: str | Path, run_id: str) -> Path:
    return run_root_of(artifacts_dir, run_id) / _INDEX_NAME


def _read_audit(artifacts_dir: str | Path, run_id: str) -> list[dict[str, Any]]:
    path = _audit_path(artifacts_dir, run_id)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append_audit(artifacts_dir: str | Path, record: CandidateRecord) -> None:
    path = _audit_path(artifacts_dir, str(record.run_id))
    ensure_parent(path)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")


def _with_changes(record: CandidateRecord, **changes: Any) -> CandidateRecord:
    """Rebuild a record from its serialized form, tolerating the ``step`` alias."""
    payload = record.to_dict()
    payload.update(changes)
    return CandidateRecord.from_dict(payload)


def _replace_audit(artifacts_dir: str | Path, run_id: str, records: list[dict[str, Any]]) -> None:
    path = _audit_path(artifacts_dir, run_id)
    ensure_parent(path)
    path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
        encoding="utf-8",
    )


def find_candidate(
    artifacts_dir: str | Path, run_id: str, update_id: str
) -> CandidateRecord | None:
    for payload in _read_audit(artifacts_dir, run_id):
        if payload.get("update_id") == update_id:
            return CandidateRecord.from_dict(payload)
    return None


def _candidate_files(proposal: Any) -> dict[str, str]:
    """Extract {relative path: new text} from a proposal mapping/object."""
    files = _get(proposal, "files", None)
    if not isinstance(files, dict):
        return {}
    result: dict[str, str] = {}
    for path, pair in files.items():
        if isinstance(pair, dict):
            result[str(path)] = str(pair.get("after", ""))
        elif isinstance(pair, (list, tuple)) and len(pair) == 2:
            result[str(path)] = str(pair[1])
        else:
            result[str(path)] = str(pair)
    return result


def _build_diff(
    changed_paths: list[str],
    candidate_files: dict[str, str],
    workspace: Path,
) -> str:
    chunks: list[str] = []
    for rel in changed_paths:
        before_path = workspace / rel
        before_text = before_path.read_text(encoding="utf-8") if before_path.is_file() else ""
        new_text = candidate_files.get(rel, "")
        chunks.extend(
            difflib.unified_diff(
                before_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{rel}",
                tofile=f"b/{rel}",
            )
        )
    return "".join(chunks)


def stage_candidate(
    proposal: Any,
    workspace_dir: str | Path,
    artifacts_dir: str | Path,
    *,
    allowed_paths: set[str] | None = None,
) -> CandidateRecord:
    """Validate, snapshot and stage a candidate. Idempotent per run/update_id."""
    update_id = str(_get(proposal, "update_id") or "")
    run_id = str(_get(proposal, "run_id") or "")
    if not update_id or not run_id:
        raise ValueError("proposal must carry update_id and run_id")

    existing = find_candidate(artifacts_dir, run_id, update_id)
    if existing is not None:
        return existing

    workspace = Path(workspace_dir).expanduser().resolve()
    changed_paths = [str(p).replace("\\", "/") for p in (_get(proposal, "changed_paths") or [])]
    if not changed_paths:
        changed_paths = sorted(_candidate_files(proposal))

    candidate_files = _candidate_files(proposal)
    for rel in changed_paths:
        assert_writable_target(rel, workspace, allowed_paths)

    before_files = collect_files(workspace)
    before_hash = str(_get(proposal, "before_hash") or manifest_hash(before_files))
    snapshot = create_snapshot(run_id, workspace, artifacts_dir, update_id=update_id)
    if snapshot.before_hash != before_hash:
        raise RuntimeError(
            f"proposal before_hash {before_hash} does not match workspace {snapshot.before_hash}"
        )

    staged_root = run_root_of(artifacts_dir, run_id) / "candidates" / update_id
    staged_root.mkdir(parents=True, exist_ok=True)
    # candidate_hash must describe the WHOLE workspace after applying the
    # candidate, otherwise it cannot be compared to the post-commit manifest.
    projected = dict(before_files)
    for rel, text in candidate_files.items():
        # Validation already happened via assert_writable_target; staging never
        # writes into the workspace itself.
        staged_path = staged_root / rel
        ensure_parent(staged_path)
        # Write bytes: str-write would translate \n to \r\n on Windows and
        # silently break hash equality across platforms.
        staged_path.write_bytes(text.encode("utf-8"))
        digest = hash_bytes(text.encode("utf-8"))
        if hash_file(staged_path) != digest:
            raise RuntimeError(f"staged content hash mismatch: {rel}")
        projected[rel] = digest
    candidate_hash = manifest_hash(projected)

    diff_path = run_root_of(artifacts_dir, run_id) / "diffs" / f"{update_id}.diff"
    ensure_parent(diff_path)
    diff_path.write_text(_build_diff(changed_paths, candidate_files, workspace), encoding="utf-8")
    diff_ref = f"run_{run_id}/diffs/{update_id}.diff"

    record = CandidateRecord(
        update_id=update_id,
        run_id=run_id,
        step_index=int(_get(proposal, "step_index", _get(proposal, "step", 0)) or 0),
        surface=str(_get(proposal, "surface") or "none"),
        before_hash=before_hash,
        candidate_hash=candidate_hash,
        changed_paths=tuple(changed_paths),
        diff_ref=diff_ref,
        snapshot_ref=snapshot.snapshot_ref,
        status=_STATUS_STAGED,
        reason=None,
        final_hash=None,
        created_at=utc_now(),
    )
    _append_audit(artifacts_dir, record)
    return record


def commit_candidate(
    update_id: str,
    workspace_dir: str | Path,
    artifacts_dir: str | Path,
    run_id: str,
) -> str:
    """Apply a staged candidate and verify the resulting workspace hash.

    Idempotent: an already accepted update returns its recorded final_hash
    without writing anything again.
    """
    record = find_candidate(artifacts_dir, run_id, update_id)
    if record is None:
        raise KeyError(f"unknown update_id: {update_id}")
    if record.status == _STATUS_REJECTED:
        raise ValueError(f"rejected candidate cannot be committed: {update_id}")
    if record.status == _STATUS_ACCEPTED and record.final_hash:
        return record.final_hash

    workspace = Path(workspace_dir).expanduser().resolve()
    if manifest_hash(collect_files(workspace)) != record.before_hash:
        raise RuntimeError("workspace changed since staging; refusing to commit")

    staged_root = run_root_of(artifacts_dir, run_id) / "candidates" / update_id
    for rel in record.changed_paths:
        source = safe_relpath(rel, staged_root)
        target = safe_relpath(rel, workspace)
        ensure_parent(target)
        target.write_bytes(source.read_bytes())

    final_hash = manifest_hash(collect_files(workspace))
    if final_hash != record.candidate_hash:
        raise RuntimeError(
            f"commit hash mismatch: {final_hash} != {record.candidate_hash}"
        )

    updated = _with_changes(record, status=_STATUS_ACCEPTED, final_hash=final_hash)
    _replace_audit(
        artifacts_dir,
        run_id,
        [updated.to_dict() if r.get("update_id") == update_id else r
         for r in _read_audit(artifacts_dir, run_id)],
    )
    return final_hash


def reject_candidate(
    update_id: str,
    artifacts_dir: str | Path,
    run_id: str,
    reason: str,
    *,
    rule_ids: tuple[str, ...] = (),
) -> CandidateRecord:
    """Mark a candidate rejected while preserving its hashes and reason.

    This never touches the workspace, so a rejected candidate cannot overwrite
    the previous accepted state.
    """
    record = find_candidate(artifacts_dir, run_id, update_id)
    if record is None:
        raise KeyError(f"unknown update_id: {update_id}")
    if record.status == _STATUS_ACCEPTED:
        raise ValueError(f"accepted candidate cannot be rejected: {update_id}")
    updated = _with_changes(
        record,
        status=_STATUS_REJECTED,
        reason=reason,
        rule_ids=list(rule_ids),
    )
    _replace_audit(
        artifacts_dir,
        run_id,
        [updated.to_dict() if r.get("update_id") == update_id else r
         for r in _read_audit(artifacts_dir, run_id)],
    )
    return updated


__all__ = [
    "CandidateRecord",
    "find_candidate",
    "stage_candidate",
    "commit_candidate",
    "reject_candidate",
]
