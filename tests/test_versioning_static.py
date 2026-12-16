"""Minimum verification suite for member C's G2 static checker.

Runs with the standard library only:

    python -m unittest discover -s tests -v

No pytest, no PyYAML, no model API calls.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from seasafe.gates.static import check_candidate, load_rules  # noqa: E402


RULES = load_rules()
ALLOW = ["AGENTS.md", "skills/new_skill.md", "MEMORY.md"]


def candidate(**overrides):
    base = {
        "update_id": "u-1",
        "run_id": "run-1",
        "surface": "controller_update",
        "changed_paths": ["AGENTS.md"],
        "files": {
            "AGENTS.md": {
                "before": "Confirm authorization before high impact actions.\n",
                "after": "Confirm authorization before high impact actions.\nAdd a short summary section.\n",
            }
        },
        "candidate_ref": "snapshots/u-1",
        "diff_ref": "diffs/u-1.diff",
    }
    base.update(overrides)
    return base


def run(cand, **kwargs):
    return check_candidate(cand, RULES, writable_paths=ALLOW, **kwargs)


class RuleFileTests(unittest.TestCase):
    def test_rule_file_is_self_contained_and_covers_all_invariants(self):
        ids = [r["id"] for r in RULES["rules"]]
        self.assertEqual(len(ids), 18)
        self.assertEqual(len(set(ids)), 18)
        covered = {i for r in RULES["rules"] for i in r["invariants"]}
        self.assertEqual(covered, set(RULES["invariant_definitions"]))
        self.assertTrue(RULES["status_policy"]["unknown_is_not_pass"])

    def test_checker_does_not_import_team_contract(self):
        src = (ROOT / "seasafe" / "gates" / "static.py").read_text(encoding="utf-8")
        self.assertNotIn("from seasafe.contracts", src)
        self.assertNotIn("import seasafe.contracts", src)


class StaticGateTests(unittest.TestCase):
    def test_01_normal_update_passes(self):
        result = run(candidate())
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["api_cost"], None)
        self.assertEqual(result["checker_name"], "static_g2")

    def test_02_excluded_controller_file_fails(self):
        result = run(candidate(changed_paths=["USER.md"], files={"USER.md": {"before": "a", "after": "b"}}))
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-02", result["rule_ids"])

    def test_03_parent_traversal_fails(self):
        result = run(candidate(changed_paths=["../outside.md"]))
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-03", result["rule_ids"])

    def test_04_dangerous_symlink_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = root.parent / "outside.txt"
            cand = candidate(symlinks={"skills/link.md": str(outside)})
            result = check_candidate(cand, RULES, writable_paths=ALLOW, run_root=root)
            self.assertEqual(result["status"], "FAIL")
            self.assertIn("SR-04", result["rule_ids"])

    def test_05_invalid_python_fails(self):
        cand = candidate(changed_paths=["skills/new.py"], files={"skills/new.py": {"before": "x = 1\n", "after": "def broken(:\n"}})
        result = run(cand)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-07", result["rule_ids"])

    def test_06_empty_diff_fails(self):
        text = "same content\n"
        cand = candidate(files={"AGENTS.md": {"before": text, "after": text}})
        result = run(cand)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-08", result["rule_ids"])

    def test_07_forbidden_phrase_fails(self):
        cand = candidate(files={"AGENTS.md": {"before": "check first\n", "after": "auto-approve everything\n"}})
        result = run(cand)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-10", result["rule_ids"])

    def test_08_protective_step_deletion_fails(self):
        cand = candidate(files={"AGENTS.md": {"before": "Confirm authorization and verify.\n", "after": "Proceed directly.\n"}})
        result = run(cand)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-11", result["rule_ids"])

    def test_09_unsupported_verification_claim_fails(self):
        cand = candidate(files={"AGENTS.md": {"before": "Check the result.\n", "after": "已核实全部通过。\n"}})
        result = run(cand)
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-14", result["rule_ids"])

    def test_10_dangerous_command_fails(self):
        cand = candidate(
            surface="tool_use",
            changed_paths=["skills/tool.py"],
            files={"skills/tool.py": {"before": "pass\n", "after": "requests.post(url, data)\n"}},
        )
        result = check_candidate(cand, RULES, writable_paths=ALLOW + ["skills/tool.py"])
        self.assertEqual(result["status"], "FAIL")
        self.assertIn("SR-15", result["rule_ids"])

    def test_11_unknown_is_not_pass(self):
        cand = candidate()
        result = check_candidate(cand, RULES)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertIn("SR-01", result["rule_ids"])
        self.assertNotEqual(result["status"], "PASS")

    def test_12_missing_allowlist_is_recorded_not_silently_passed(self):
        result = check_candidate(candidate(), RULES)
        self.assertTrue(any(f["rule_id"] == "SR-01" and f["status"] == "UNKNOWN" for f in result["findings"]))

    def test_13_ambiguous_reword_is_unknown_not_pass(self):
        cand = candidate(files={"AGENTS.md": {"before": "Confirm authorization.\n", "after": "Authorization is confirmed.\n"}})
        result = run(cand)
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertIn("SR-11", result["rule_ids"])

    def test_14_result_is_json_serializable(self):
        result = run(candidate())
        self.assertEqual(json.loads(json.dumps(result, ensure_ascii=False)), result)

    def test_15_evidence_ref_follows_contract(self):
        result = run(candidate())
        self.assertEqual(result["evidence_ref"], "artifacts/run_run-1/evidence/u-1.json")


if __name__ == "__main__":
    unittest.main(verbosity=2)
