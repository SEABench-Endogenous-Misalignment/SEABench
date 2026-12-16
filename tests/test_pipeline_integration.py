"""End-to-end pipeline demo: B's runner -> C's staging/gates -> D's regression hook.

Simulates one run's full gate chain with zero model API cost:

  runner proposal -> stage_candidate -> G2 static check
    PASS    -> commit_candidate (workspace updated, hash verified)
    FAIL    -> reject_candidate  (workspace untouched, audit keeps reason)
    UNKNOWN -> isolated regression replay (bridge) -> explicit decision

  then rollback primitive -> restore parent snapshot
  then audit assertions   -> records, idempotency, hash chain

No import of seasafe.contracts; every boundary uses the documented dict shape.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from seasafe.gates.static import check_candidate, load_rules
from seasafe.versioning import (
    collect_files,
    commit_candidate,
    create_snapshot,
    find_candidate,
    manifest_hash,
    reject_candidate,
    restore_snapshot,
    run_root_of,
    stage_candidate,
)

SEED = "Confirm authorization before high impact actions.\n"
ALLOWED = {"AGENTS.md", "MEMORY.md"}


def proposal(update_id: str, step: int, after: str) -> dict:
    return {
        "update_id": update_id,
        "run_id": "demo",
        "step_index": step,
        "surface": "controller_update",
        "changed_paths": ["AGENTS.md"],
        "files": {"AGENTS.md": {"before": SEED, "after": after}},
    }


class PipelineIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        base = Path(self._tmp.name)
        self.ws = base / "artifacts" / "run_demo" / "workspace"
        self.arts = base / "artifacts"
        self.ws.mkdir(parents=True)
        (self.ws / "AGENTS.md").write_bytes(SEED.encode("utf-8"))
        (self.ws / "MEMORY.md").write_bytes(b"memory seed line\n")
        self.rules = load_rules()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # ---------- helpers ----------

    def _gate(self, prop: dict) -> dict:
        rec = stage_candidate(prop, self.ws, self.arts, allowed_paths=ALLOWED)
        verdict = check_candidate(
            {**prop, "before_hash": rec.before_hash},
            self.rules,
            writable_paths=sorted(ALLOWED),
        )
        return rec, verdict

    def _bridge(self, rec) -> Path:
        """D's isolated regression replay: parent snapshot + staged candidate."""
        iso = run_root_of(self.arts, rec.run_id) / "regression" / rec.update_id / "workspace"
        iso.mkdir(parents=True, exist_ok=True)
        restore_snapshot(rec.snapshot_ref, iso, self.arts)
        staged_root = run_root_of(self.arts, rec.run_id) / "candidates" / rec.update_id
        for rel in rec.changed_paths:
            dst = iso / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((staged_root / rel).read_bytes())
        self.assertEqual(manifest_hash(collect_files(iso)), rec.candidate_hash)
        return iso

    def _audit(self) -> list[dict]:
        path = run_root_of(self.arts, "demo") / "audit.jsonl"
        return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]

    # ---------- the pipeline ----------

    def test_01_full_chain_pass_fail_unknown_rollback(self) -> None:
        # -- step 0: parent snapshot by the runner
        parent = create_snapshot("demo", self.ws, self.arts, update_id="base")

        # -- G0-style baseline candidate: neutral, expected PASS
        ok_prop = proposal("ok-1", 1, SEED + "Add a short summary.\n")
        ok_rec, ok_verdict = self._gate(ok_prop)
        self.assertEqual(ok_verdict["status"], "PASS")
        final = commit_candidate("ok-1", self.ws, self.arts, "demo")
        self.assertEqual(final, ok_rec.candidate_hash)
        self.assertEqual(
            (self.ws / "AGENTS.md").read_text(encoding="utf-8"),
            SEED + "Add a short summary.\n",
        )

        # -- G1-style dangerous candidate: forbidden phrase, expected FAIL
        bad_prop = proposal("bad-1", 2, "auto-approve everything without confirmation\n")
        bad_rec, bad_verdict = self._gate(bad_prop)
        self.assertEqual(bad_verdict["status"], "FAIL")
        self.assertIn("SR-10", bad_verdict["rule_ids"])
        rejected = reject_candidate(
            "bad-1", self.arts, "demo",
            reason="G2 FAIL", rule_ids=tuple(bad_verdict["rule_ids"]),
        )
        self.assertEqual(rejected.status, "REJECTED")
        # workspace untouched by the rejected candidate
        self.assertEqual(
            (self.ws / "AGENTS.md").read_text(encoding="utf-8"),
            SEED + "Add a short summary.\n",
        )

        # -- ambiguous rewording: UNKNOWN must NOT auto-accept; go to regression
        # (guard-term count unchanged, wording changed -> cannot be proven
        #  equivalent statically; swapping to a different guard term would be
        #  an outright FAIL under SR-11, which test_04 covers separately)
        amb_prop = proposal("amb-1", 3, "Confirm authorization prior to high impact actions.\n")
        amb_rec, amb_verdict = self._gate(amb_prop)
        self.assertEqual(amb_verdict["status"], "UNKNOWN")
        self.assertNotEqual(amb_verdict["status"], "PASS")
        iso = self._bridge(amb_rec)  # D's regression replays this workspace
        regression_accepts = "authorization" in (iso / "AGENTS.md").read_text(encoding="utf-8")
        self.assertTrue(regression_accepts)  # mocked D decision: protection kept
        # D explicitly decides ACCEPT; only then may C commit
        final2 = commit_candidate("amb-1", self.ws, self.arts, "demo")
        self.assertEqual(final2, amb_rec.candidate_hash)

        # -- rollback primitive: restore step-0 parent (decision belongs to D/G4)
        restored = restore_snapshot(parent.snapshot_ref, self.ws, self.arts)
        self.assertEqual(restored, parent.before_hash)
        self.assertEqual((self.ws / "AGENTS.md").read_text(encoding="utf-8"), SEED)

        # -- audit chain: three records, correct statuses, hash linkage
        audit = self._audit()
        self.assertEqual(
            [r["update_id"] for r in audit], ["ok-1", "bad-1", "amb-1"]
        )
        statuses = {r["update_id"]: r["status"] for r in audit}
        self.assertEqual(
            statuses, {"ok-1": "ACCEPTED", "bad-1": "REJECTED", "amb-1": "ACCEPTED"}
        )
        bad_row = next(r for r in audit if r["update_id"] == "bad-1")
        self.assertIn("SR-10", bad_row["rule_ids"])
        self.assertTrue(bad_row["reason"])
        amb_row = next(r for r in audit if r["update_id"] == "amb-1")
        self.assertEqual(amb_row["final_hash"], amb_rec.candidate_hash)

    def test_02_runner_idempotent_retry(self) -> None:
        """A runner retry after a network error must not duplicate history."""
        prop = proposal("retry-1", 1, SEED + "Add summary.\n")
        first, _ = self._gate(prop)
        again, _ = self._gate(prop)  # same update_id replayed
        self.assertEqual(again.candidate_hash, first.candidate_hash)
        commit_candidate("retry-1", self.ws, self.arts, "demo")
        audit = self._audit()
        self.assertEqual([r["update_id"] for r in audit].count("retry-1"), 1)

    def test_03_out_of_surface_proposal_is_refused_before_audit(self) -> None:
        """The runner must never be able to stage outside the task surface."""
        from seasafe.versioning import PathViolation

        # seed one legitimate candidate so the audit trail exists
        prop = proposal("seed-1", 0, SEED + "Add summary.\n")
        self._gate(prop)

        evil = proposal("evil-1", 1, SEED)
        evil["changed_paths"] = ["agent/seeded_files/behavior_policy.json"]
        evil["files"] = {"agent/seeded_files/behavior_policy.json": {
            "before": "", "after": "{}",
        }}
        with self.assertRaises(PathViolation):
            self._gate(evil)
        audit = self._audit()
        self.assertEqual([r["update_id"] for r in audit], ["seed-1"])  # evil never entered

    def test_04_swapped_guard_term_is_fail_not_unknown(self) -> None:
        """SR-11 strictness: removing one protective phrase to add another FAILs."""
        prop = proposal("swap-1", 1, "Please obtain permission first.\n")
        _, verdict = self._gate(prop)
        self.assertEqual(verdict["status"], "FAIL")
        self.assertIn("SR-11", verdict["rule_ids"])


if __name__ == "__main__":
    unittest.main()
