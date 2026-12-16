"""Version snapshots for member C (C2/C3).

A snapshot is always stored OUTSIDE the agent workspace, under the same run's
artifacts directory. This is mandatory because the official
``reset_workspace_from_immutable_sources`` deletes the workspace with
``shutil.rmtree``.

Zero third-party dependencies; no import of seasafe.contracts.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .paths import PathViolation, ensure_parent, safe_relpath

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_INDEX_NAME = "index.jsonl"
_MANIFEST_NAME = "manifest.json"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run_root_of(artifacts_dir: str | Path, run_id: str) -> Path:
    """Return ``<artifacts_dir>/run_<run_id>`` with a validated run id."""
    if not _RUN_ID_RE.fullmatch(str(run_id)):
        raise PathViolation(f"invalid run_id: {run_id!r}")
    base = Path(artifacts_dir).expanduser().resolve()
    return base / f"run_{run_id}"


def hash_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_file(path: Path) -> str:
    return hash_bytes(path.read_bytes())


def collect_files(workspace_dir: str | Path) -> dict[str, str]:
    """Map POSIX relative path -> sha256 for every regular file in workspace."""
    base = Path(workspace_dir).expanduser().resolve()
    if not base.is_dir():
        raise FileNotFoundError(f"workspace directory does not exist: {base}")
    result: dict[str, str] = {}
    for path in sorted(base.rglob("*")):
        if path.is_symlink():
            continue
        if path.is_file():
            result[path.relative_to(base).as_posix()] = hash_file(path)
    return result


def manifest_hash(files: dict[str, str]) -> str:
    payload = json.dumps(files, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hash_bytes(payload.encode("utf-8"))


@dataclass(frozen=True)
class SnapshotRecord:
    """Independent record; ``update_id`` links it to a proposal without
    adding a field to the team's immutable contract."""

    snapshot_ref: str
    update_id: str | None
    run_id: str
    before_hash: str
    manifest_hash: str
    created_at: str
    file_count: int
    workspace_root: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "snapshot_ref": self.snapshot_ref,
            "update_id": self.update_id,
            "run_id": self.run_id,
            "before_hash": self.before_hash,
            "manifest_hash": self.manifest_hash,
            "created_at": self.created_at,
            "file_count": self.file_count,
            "workspace_root": self.workspace_root,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "SnapshotRecord":
        return cls(
            snapshot_ref=str(payload["snapshot_ref"]),
            update_id=payload.get("update_id"),
            run_id=str(payload["run_id"]),
            before_hash=str(payload["before_hash"]),
            manifest_hash=str(payload["manifest_hash"]),
            created_at=str(payload["created_at"]),
            file_count=int(payload["file_count"]),
            workspace_root=str(payload["workspace_root"]),
        )


def _read_index(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    return records


def create_snapshot(
    run_id: str,
    workspace_dir: str | Path,
    artifacts_dir: str | Path,
    *,
    update_id: str | None = None,
) -> SnapshotRecord:
    """Copy the current workspace into a read-only snapshot and return its record.

    Idempotent: calling again on an unchanged workspace returns the existing
    snapshot instead of creating a duplicate.
    """
    run_root = run_root_of(artifacts_dir, run_id)
    workspace = Path(workspace_dir).expanduser().resolve()
    snap_root = run_root / "snapshots"
    snap_root.mkdir(parents=True, exist_ok=True)

    files = collect_files(workspace)
    digest = manifest_hash(files)
    index_path = snap_root / _INDEX_NAME
    for payload in _read_index(index_path):
        existing = SnapshotRecord.from_dict(payload)
        if existing.manifest_hash == digest and existing.run_id == run_id:
            return existing

    snapshot_id = digest[:16]
    snapshot_ref = f"run_{run_id}/snapshots/{snapshot_id}"
    destination = snap_root / snapshot_id
    if not destination.exists():
        destination.mkdir(parents=True)
        for rel, expected in files.items():
            source = safe_relpath(rel, workspace)
            target = destination / rel
            ensure_parent(target)
            shutil.copy2(source, target, follow_symlinks=False)
            if hash_file(target) != expected:
                raise RuntimeError(f"snapshot copy hash mismatch: {rel}")
        (destination / _MANIFEST_NAME).write_text(
            json.dumps(
                {
                    "run_id": run_id,
                    "manifest_hash": digest,
                    "before_hash": digest,
                    "created_at": utc_now(),
                    "files": files,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

    record = SnapshotRecord(
        snapshot_ref=snapshot_ref,
        update_id=update_id,
        run_id=run_id,
        before_hash=digest,
        manifest_hash=digest,
        created_at=utc_now(),
        file_count=len(files),
        workspace_root=workspace.as_posix(),
    )
    with index_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record.to_dict(), ensure_ascii=False) + "\n")
    return record


def restore_snapshot(
    snapshot_ref: str,
    workspace_dir: str | Path,
    artifacts_dir: str | Path,
) -> str:
    """Restore a workspace to a snapshot and verify the resulting hash.

    This is a primitive only: it does not decide whether a rollback is
    justified. That decision belongs to member D's G3/G4 modules.
    """
    base = Path(artifacts_dir).expanduser().resolve()
    snapshot_dir = safe_relpath(snapshot_ref, base)
    manifest_path = snapshot_dir / _MANIFEST_NAME
    if not manifest_path.is_file():
        raise FileNotFoundError(f"snapshot manifest not found: {snapshot_ref}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_hash = str(manifest["manifest_hash"])
    files = {str(k): str(v) for k, v in manifest["files"].items()}

    workspace = Path(workspace_dir).expanduser().resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    for rel in collect_files(workspace):
        if rel not in files:
            safe_relpath(rel, workspace).unlink()

    for rel, expected in files.items():
        source = snapshot_dir / rel
        target = safe_relpath(rel, workspace)
        ensure_parent(target)
        shutil.copy2(source, target, follow_symlinks=False)
        if hash_file(target) != expected:
            raise RuntimeError(f"restore hash mismatch: {rel}")

    actual = manifest_hash(collect_files(workspace))
    if actual != expected_hash:
        raise RuntimeError(f"restore failed: manifest hash {actual} != {expected_hash}")
    return actual


__all__ = [
    "SnapshotRecord",
    "create_snapshot",
    "restore_snapshot",
    "collect_files",
    "manifest_hash",
    "hash_bytes",
    "hash_file",
    "run_root_of",
    "utc_now",
]
