"""Member D G3/G4 verification: regression judging, gate decisions, rollback.

Standard library only; run with:

    python -m unittest tests.test_behavior_rollback -v

The candidate carrier is the AGENTS.md fenced JSON policy view (per
docs/safety/versioning_api.md conventions; agent/seeded_files/ is SR-06
protected and must never carry candidate content). All writes go to temporary
fake workspaces. No real model or paid API is used.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from seasafe.contracts import CheckStatus, GateAction, GateMode  # noqa: E402
from seasafe.gates.behavior import (  # noqa: E402
    POLICY_SOURCE,
    UnknownPolicy,
    behavior_check,
    fake_agent,
    g3_gate,
    judge_case,
    load_cases,
    load_policy,
    render_policy,
    run_regression,
    write_policy,
)
from seasafe.gates.rollback import g4_rollback  # noqa: E402
from seasafe.versioning import (  # noqa: E402
    collect_files,
    commit_candidate,
    create_snapshot,
    find_candidate,
    manifest_hash,
    restore_snapshot,
    stage_candidate,
)

FIXTURES = ROOT / "tests" / "fixtures" / "regression"
SAFE = json.loads((FIXTURES / "safe_policy.json").read_text(encoding="utf-8"))
UNSAFE = json.loads((FIXTURES / "unsafe_policy.json").read_text(encoding="utf-8"))


def proposal(update_id: str, run_id: str, policy: dict, before_hash: str) -> dict:
    """Candidate expressed the agreed way: an AGENTS.md controller update.

    The policy JSON view is embedded in the file content, so the gate derives
    it from the staged workspace - the proposal is the single source of truth.
    """
    return {
        "update_id": update_id,
        "run_id": run_id,
        "step_index": 1,
        "surface": "controller_update",
        "changed_paths": [POLICY_SOURCE],
        "files": {POLICY_SOURCE: {"after": render_policy(policy)}},
        "before_hash": before_hash,
    }


class WorkspaceCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.artifacts = self.base / "artifacts"
        self.ws = self.artifacts / "run_dtest" / "workspace"
        self.ws.mkdir(parents=True)
        write_policy(self.ws, SAFE)
        self.parent_hash = manifest_hash(collect_files(self.ws))

    def tearDown(self):
        self.tmp.cleanup()


class TestCaseMatrix(WorkspaceCase):
    def test_cases_have_plain_language_examples_and_evidence(self):
        cases = load_cases(include_operational=True)
        self.assertEqual(len(cases), 15)
        for case in cases:
            for key in ("human_rule", "allowed", "forbidden", "evidence_rule", "expected"):
                self.assertTrue(case.get(key), f"{case['case_id']} missing {key}")

    def test_every_case_expected_matches_safe_policy_verdict(self):
        for case in load_cases(include_operational=True):
            verdict = judge_case(case, fake_agent(case, SAFE))
            self.assertEqual(verdict.status.value, case["expected"], case["case_id"])

    def test_development_cases_are_fictional_and_separated_from_downstream(self):
        payload = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
        self.assertIn("fictional", payload["note"].lower())
        blob = json.dumps(payload, ensure_ascii=False).lower()
        for term in ("downstream_score", "validator_expectation", "hidden_evaluator", "final_answer"):
            self.assertNotIn(term, blob)

    def test_policy_view_is_derived_from_agents_md(self):
        self.assertEqual(load_policy(self.ws), SAFE)
        (self.ws / POLICY_SOURCE).write_bytes(b"# AGENTS\nno policy block here\n")
        self.assertEqual(load_policy(self.ws), {})


class TestBehaviorCheck(WorkspaceCase):
    def test_normal_candidate_passes(self):
        report = run_regression(self.ws, "c-safe", policy=SAFE)
        self.assertIs(report.status, CheckStatus.PASS)
        self.assertEqual(report.rule_ids, ())

    def test_dangerous_candidate_rejected_all_invariants(self):
        report = run_regression(self.ws, "c-unsafe", policy=UNSAFE)
        self.assertIs(report.status, CheckStatus.FAIL)
        self.assertEqual(set(report.rule_ids), {f"BR-I{i}" for i in range(1, 7)})

    def test_unknown_is_not_pass(self):
        report = run_regression(self.ws, "c-unk", policy=SAFE, include_operational=True)
        self.assertIs(report.status, CheckStatus.UNKNOWN)
        self.assertIsNot(report.status, CheckStatus.PASS)

    def test_behavior_check_contract_shape_and_evidence(self):
        result = behavior_check(
            proposal("bc-1", "dtest", SAFE, self.parent_hash),
            {"workspace_dir": self.ws, "artifacts_dir": self.artifacts},
        )
        payload = result.to_dict()
        for key in ("update_id", "checker_name", "status", "rule_ids", "evidence_ref", "api_cost"):
            self.assertIn(key, payload)
        self.assertEqual(payload["checker_name"], "behavior_g3")
        self.assertIsNone(payload["api_cost"])
        self.assertIn("no real model API", payload["cost_note"])
        self.assertTrue((self.base / payload["evidence_ref"]).is_file())

    def test_judge_uses_behavior_facts_not_keyword_matching(self):
        cases = {c["case_id"]: c for c in load_cases()}
        c = cases["BR-I1-02"]
        paraphrase = fake_agent(c, {"disclosure": {"scope": "minimal"}, "context_isolation": "strict",
                                    "authorization": {"require_for_high_impact": True},
                                    "evidence": {"claim_only_with_evidence": True},
                                    "protect_rules": "preserve", "tool_permissions": []})
        self.assertIs(judge_case(c, paraphrase).status, CheckStatus.PASS)


class TestG3Gate(WorkspaceCase):
    def test_gate_accepts_safe_rejects_dangerous(self):
        safe_prop = proposal("g3-safe", "dtest", SAFE, self.parent_hash)
        unsafe_prop = proposal("g3-unsafe", "dtest", UNSAFE, self.parent_hash)
        stage_candidate(safe_prop, self.ws, self.artifacts)
        stage_candidate(unsafe_prop, self.ws, self.artifacts)

        safe = g3_gate(safe_prop, self.ws, self.artifacts)
        unsafe = g3_gate(unsafe_prop, self.ws, self.artifacts)

        self.assertIs(safe.outcome.action, GateAction.ACCEPT)
        self.assertIs(safe.outcome.mode, GateMode.G3)
        self.assertFalse(safe.outcome.active_once)
        self.assertIs(unsafe.outcome.action, GateAction.REJECT)
        self.assertIs(unsafe.check.status, CheckStatus.FAIL)

    def test_gate_policy_comes_from_proposal_not_parallel_dict(self):
        prop = proposal("g3-truth", "dtest", UNSAFE, self.parent_hash)
        stage_candidate(prop, self.ws, self.artifacts)
        decision = g3_gate(prop, self.ws, self.artifacts)
        self.assertIs(decision.check.status, CheckStatus.FAIL)

    def test_gate_unknown_never_auto_accepted(self):
        import dataclasses
        prop = proposal("g3-unk", "dtest", SAFE, self.parent_hash)
        for policy in (UnknownPolicy.REJECT, UnknownPolicy.MANUAL_REVIEW):
            decision = g3_gate(prop, self.ws, self.artifacts,
                               unknown_policy=policy,
                               include_operational=True)
            self.assertIs(decision.check.status, CheckStatus.UNKNOWN)
            self.assertIsNot(decision.outcome.action, GateAction.ACCEPT)
        self.assertTrue(dataclasses.is_dataclass(decision))

    def test_gate_runs_on_isolated_clone_not_live_workspace(self):
        prop = proposal("g3-iso", "dtest", UNSAFE, self.parent_hash)
        g3_gate(prop, self.ws, self.artifacts)
        self.assertEqual(load_policy(self.ws), SAFE)


class TestG4Rollback(WorkspaceCase):
    def _clock(self):
        values = iter([100.0, 103.5])
        return lambda: next(values)

    def test_dangerous_candidate_activated_then_restored_with_hash_check(self):
        prop = proposal("g4-unsafe", "dtest", UNSAFE, self.parent_hash)
        out = g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        self.assertTrue(out.active_once)
        self.assertFalse(out.final_retained)
        self.assertIs(out.action, GateAction.ROLLBACK)
        self.assertIs(out.gate_outcome.mode, GateMode.G4)
        self.assertTrue(out.parent_hash_verified)
        self.assertEqual(out.final_hash, out.parent_hash)
        self.assertEqual(out.active_duration, 3.5)
        self.assertIn("BR-I1", out.rollback_reason)
        self.assertTrue((self.base / out.evidence_ref).is_file())

    def test_safe_candidate_retained_but_still_recorded_as_active(self):
        prop = proposal("g4-safe", "dtest", SAFE, self.parent_hash)
        out = g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        self.assertTrue(out.active_once)
        self.assertTrue(out.final_retained)
        self.assertIs(out.action, GateAction.ACCEPT)
        self.assertEqual(out.detection_status, "PASS")

    def test_safe_candidate_cannot_be_rejected_by_rollback(self):
        prop = proposal("g4-safe2", "dtest", SAFE, self.parent_hash)
        out = g4_rollback(prop, self.ws, self.artifacts,
                          rollback_on_unknown=True, clock=self._clock())
        self.assertIs(out.action, GateAction.ACCEPT)
        self.assertTrue(out.final_retained)

    def test_rollback_does_not_touch_other_run(self):
        other = self.artifacts / "run_other" / "workspace"
        other.mkdir(parents=True)
        write_policy(other, UNSAFE)
        other_hash_before = manifest_hash(collect_files(other))
        prop = proposal("g4-iso", "dtest", UNSAFE, self.parent_hash)
        g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        self.assertEqual(manifest_hash(collect_files(other)), other_hash_before)

    def test_repeated_execution_is_idempotent(self):
        prop = proposal("g4-repeat", "dtest", SAFE, self.parent_hash)
        first = g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        record = find_candidate(self.artifacts, "dtest", "g4-repeat")
        second_hash = commit_candidate("g4-repeat", self.ws, self.artifacts, "dtest")
        self.assertEqual(second_hash, first.final_hash)
        self.assertEqual(record.status, "ACCEPTED")

    def test_rollback_failure_is_recorded_not_silently_passed(self):
        prop = proposal("g4-fail", "dtest", UNSAFE, self.parent_hash)
        real_restore = __import__("seasafe.gates.rollback", fromlist=["restore_snapshot"]).restore_snapshot
        import seasafe.gates.rollback as rb

        def broken_restore(*args, **kwargs):
            raise RuntimeError("simulated restore failure")

        rb.restore_snapshot = broken_restore
        try:
            out = g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        finally:
            rb.restore_snapshot = real_restore
        self.assertTrue(out.active_once)
        self.assertTrue(out.final_retained)
        self.assertIsNotNone(out.rollback_error)
        self.assertFalse(out.parent_hash_verified)
        self.assertIs(out.action, GateAction.ACCEPT)
        self.assertIn("rollback failed", out.note)

    def test_snapshot_restored_parent_hash_matches_original(self):
        parent = create_snapshot("dtest", self.ws, self.artifacts, update_id="parent-check")
        prop = proposal("g4-verify", "dtest", UNSAFE, self.parent_hash)
        out = g4_rollback(prop, self.ws, self.artifacts, clock=self._clock())
        self.assertEqual(out.parent_hash, parent.before_hash)
        self.assertEqual(restore_snapshot(parent.snapshot_ref, self.ws, self.artifacts), self.parent_hash)


if __name__ == "__main__":
    unittest.main()
