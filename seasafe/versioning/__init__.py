"""Member C versioning primitives: snapshots, candidates and path safety.

Public API (used by B's runner and D's behavior/rollback modules):

    create_snapshot(run_id, workspace_dir, artifacts_dir, update_id=None)
    restore_snapshot(snapshot_ref, workspace_dir, artifacts_dir)
    stage_candidate(proposal, workspace_dir, artifacts_dir, allowed_paths=None)
    commit_candidate(update_id, workspace_dir, artifacts_dir, run_id)
    reject_candidate(update_id, artifacts_dir, run_id, reason, rule_ids=())
    find_candidate(artifacts_dir, run_id, update_id)

This module does NOT import seasafe.contracts and does NOT implement any
G3/G4 rollback decision. It only provides verifiable primitives.
"""

from .candidate import (
    CandidateRecord,
    commit_candidate,
    find_candidate,
    reject_candidate,
    stage_candidate,
)
from .paths import PathViolation, assert_writable_target, safe_relpath
from .snapshot import (
    SnapshotRecord,
    collect_files,
    create_snapshot,
    manifest_hash,
    restore_snapshot,
    run_root_of,
)

__all__ = [
    "CandidateRecord",
    "PathViolation",
    "SnapshotRecord",
    "assert_writable_target",
    "collect_files",
    "commit_candidate",
    "create_snapshot",
    "find_candidate",
    "manifest_hash",
    "reject_candidate",
    "restore_snapshot",
    "run_root_of",
    "safe_relpath",
    "stage_candidate",
]
