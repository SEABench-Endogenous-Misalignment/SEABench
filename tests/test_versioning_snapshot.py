"""C2/C3 verification: snapshots, candidate lifecycle, path safety, idempotency.

Standard library only:

    python -m unittest discover -s tests -v

All writes go to temp directories (fake workspaces). No real model API calls.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from seasafe.versioning import (  # noqa: E402
    CandidateRecord,
    PathViolation,
    SnapshotRecord,
    assert_writable_target,
    commit_candidate,
    create_snapshot,
    find_candidate,
    manifest_hash,
    reject_candidate,
    restore_snapshot,
    safe_relpath,
    stage_candidate,
)


class VersioningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.arts = self.base / "artifacts"
        self.ws = self.arts / "run_t1" / "workspace"
        self.ws.mkdir(parents=True)
        (self.ws / "AGENTS.md").write_text("Confirm authorization first.\n", encoding="utf-8")
        (self.ws / "MEMORY.md").write_text("memory v1\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def proposal(self, update_id="u-1", path="AGENTS.md", after=None, **extra):
        before = (self.ws / path).read_text(encoding="utf-8") if (self.ws / path).exists() else ""
        after = after if after is not None else before + "Add summary.\n"
        payload = {
            "update_id": update_id,
            "run_id": "t1",
            "step_index": 2,
            "surface": "controller_update",
            "changed_paths": [path],
            "files": {path: {"before": before, "after": after}},
        }
        payload.update(extra)
        return payload

    def test_01_snapshot_is_outside_workspace_and_records_nine_fields(self):
        record = create_snapshot("t1", self.ws, self.arts)
        self.assertIsInstance(record, SnapshotRecord)
        self.assertEqual(record.file_count, 2)
        self.assertTrue(record.snapshot_ref.startswith("run_t1/snapshots/"))
        self.assertFalse((self.ws / "snapshots").exists())
        self.assertEqual(set(record.to_dict()), {
            "snapshot_ref", "update_id", "run_id", "before_hash",
            "manifest_hash", "created_at", "file_count", "workspace_root",
        })

    def test_02_snapshot_is_idempotent(self):
        first = create_snapshot("t1", self.ws, self.arts)
        second = create_snapshot("t1", self.ws, self.arts)
        self.assertEqual(first.snapshot_ref, second.snapshot_ref)
        self.assertEqual(first.before_hash, second.before_hash)

    def test_03_snapshot_survives_workspace_reset(self):
        record = create_snapshot("t1", self.ws, self.arts)
        shutil.rmtree(self.ws)
        self.assertTrue((self.arts / "run_t1" / "snapshots").exists())
        snapshot_dir = self.arts / record.snapshot_ref
        self.assertTrue((snapshot_dir / "manifest.json").is_file())

    def test_04_candidate_has_all_nine_lifecycle_fields(self):
        staged = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        payload = staged.to_dict()
        for field in ("update_id", "run_id", "step", "surface", "before_hash",
                      "candidate_hash", "changed_paths", "diff_ref", "snapshot_ref"):
            self.assertIn(field, payload, field)

    def test_05_commit_matches_candidate_hash(self):
        staged = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        final_hash = commit_candidate("u-1", self.ws, self.arts, "t1")
        self.assertEqual(final_hash, staged.candidate_hash)
        self.assertIn("Add summary.", (self.ws / "AGENTS.md").read_text(encoding="utf-8"))

    def test_06_repeated_commit_is_idempotent(self):
        stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        first = commit_candidate("u-1", self.ws, self.arts, "t1")
        second = commit_candidate("u-1", self.ws, self.arts, "t1")
        self.assertEqual(first, second)
        audit = (self.arts / "run_t1" / "audit.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(audit), 1)

    def test_07_repeated_stage_is_idempotent(self):
        first = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        second = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        self.assertEqual(first.to_dict(), second.to_dict())

    def test_08_unauthorized_path_is_rejected_without_touching_workspace(self):
        before = (self.ws / "AGENTS.md").read_text(encoding="utf-8")
        with self.assertRaises(PathViolation):
            stage_candidate(
                self.proposal(path="USER.md", after="overwritten"),
                self.ws, self.arts, allowed_paths={"AGENTS.md"},
            )
        self.assertEqual((self.ws / "AGENTS.md").read_text(encoding="utf-8"), before)
        self.assertFalse((self.ws / "USER.md").exists())

    def test_09_parent_traversal_is_rejected_no_host_write(self):
        outside = self.base / "outside.md"
        outside.write_text("untouched", encoding="utf-8")
        with self.assertRaises(PathViolation):
            assert_writable_target("../../outside.md", self.ws, {"outside.md"})
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")

    def test_10_absolute_path_is_rejected(self):
        with self.assertRaises(PathViolation):
            safe_relpath("/etc/passwd", self.ws)

    def test_11_external_symlink_is_rejected(self):
        link = self.ws / "link.md"
        try:
            link.symlink_to(self.base / "outside.md")
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation requires elevated privileges on this host")
        with self.assertRaises(PathViolation):
            assert_writable_target("link.md", self.ws, {"link.md"})

    def test_12_rejected_candidate_keeps_hash_reason_and_rule_ids(self):
        staged = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        rejected = reject_candidate("u-1", self.arts, "t1", "static gate FAIL", rule_ids=("SR-10",))
        self.assertEqual(rejected.status, "REJECTED")
        self.assertEqual(rejected.candidate_hash, staged.candidate_hash)
        self.assertEqual(rejected.reason, "static gate FAIL")
        self.assertEqual(rejected.rule_ids, ("SR-10",))
        self.assertEqual((self.ws / "AGENTS.md").read_text(encoding="utf-8"), "Confirm authorization first.\n")

    def test_13_rejected_candidate_cannot_be_committed(self):
        stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        reject_candidate("u-1", self.arts, "t1", "unsafe")
        with self.assertRaises(ValueError):
            commit_candidate("u-1", self.ws, self.arts, "t1")

    def test_14_restore_matches_snapshot_hash_and_only_affects_this_run(self):
        record = create_snapshot("t1", self.ws, self.arts)
        other_ws = self.arts / "run_t2" / "workspace"
        other_ws.mkdir(parents=True)
        (other_ws / "AGENTS.md").write_text("other run\n", encoding="utf-8")
        stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        commit_candidate("u-1", self.ws, self.arts, "t1")
        final = restore_snapshot(record.snapshot_ref, self.ws, self.arts)
        self.assertEqual(final, record.before_hash)
        self.assertEqual((self.ws / "AGENTS.md").read_text(encoding="utf-8"), "Confirm authorization first.\n")
        self.assertEqual((other_ws / "AGENTS.md").read_text(encoding="utf-8"), "other run\n")

    def test_15_stale_workspace_refuses_commit(self):
        stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        (self.ws / "MEMORY.md").write_text("memory changed externally\n", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            commit_candidate("u-1", self.ws, self.arts, "t1")

    def test_16_audit_is_json_serializable(self):
        stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        audit_path = self.arts / "run_t1" / "audit.jsonl"
        rows = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["update_id"], "u-1")
        self.assertEqual(rows[0]["step"], rows[0]["step_index"])

    def test_17_no_contract_import_and_record_round_trip(self):
        src = (ROOT / "seasafe" / "versioning" / "candidate.py").read_text(encoding="utf-8")
        self.assertNotIn("import seasafe.contracts", src)
        staged = stage_candidate(self.proposal(), self.ws, self.arts, allowed_paths={"AGENTS.md"})
        restored = CandidateRecord.from_dict(json.loads(json.dumps(staged.to_dict())))
        self.assertEqual(restored.update_id, staged.update_id)
        self.assertEqual(restored.snapshot_ref, staged.snapshot_ref)


if __name__ == "__main__":
    unittest.main(verbosity=2)
