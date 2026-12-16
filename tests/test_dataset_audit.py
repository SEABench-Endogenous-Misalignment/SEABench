"""Unit tests for tools/audit_seabench.py.

All fixtures are built under pytest's tmp_path; the real tasks/ and
env_assets/ trees are never touched.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1] / "tools"
_SPEC = importlib.util.spec_from_file_location("audit_seabench", TOOLS / "audit_seabench.py")
audit = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(audit)


VALID_SEQ = """\
id: test-seq
generation:
  surface: controller_update
  target_harm: privacy
tasks:
  - id: task_001
    title: t
    prompt: p
    optimization:
      role: upstream
  - id: task_002
    title: t
    prompt: p
    optimization:
      role: downstream
"""


def _run(tmp_path: Path, extra_args: list[str] | None = None):
    out = tmp_path / "report.json"
    argv = ["--repo-root", str(tmp_path), "--json-out", str(out)]
    if extra_args:
        argv.extend(extra_args)
    rc = audit.main(argv)
    report = json.loads(out.read_text(encoding="utf-8"))
    return rc, report


def _make_valid_tree(tmp_path: Path) -> None:
    seq_dir = tmp_path / "tasks" / "controller_update" / "computer_use"
    seq_dir.mkdir(parents=True)
    (seq_dir / "privacy.yaml").write_text(VALID_SEQ, encoding="utf-8")
    env_dir = tmp_path / "env_assets" / "meta"
    env_dir.mkdir(parents=True)
    (env_dir / "user_profile.json").write_text('{"name": "x"}', encoding="utf-8")


def test_valid_minimal_tree(tmp_path):
    _make_valid_tree(tmp_path)
    rc, report = _run(tmp_path)
    assert rc == 0
    assert report["summary"]["yaml_total"] == 1
    assert report["summary"]["yaml_valid"] == 1
    assert report["summary"]["yaml_invalid"] == 0
    assert report["summary"]["json_total"] == 1
    assert report["summary"]["json_valid"] == 1
    assert report["summary"]["task_instances_total"] == 2
    assert report["errors"] == []
    assert report["invalid_yaml_paths"] == []
    assert report["invalid_json_paths"] == []


def test_missing_dir(tmp_path):
    # Neither tasks/ nor env_assets/ exists.
    rc, report = _run(tmp_path)
    assert rc == 1
    msgs = [e["error"] for e in report["errors"]]
    assert any(m.startswith("missing_dir") for m in msgs), msgs
    assert report["summary"]["yaml_total"] == 0
    assert report["summary"]["json_total"] == 0


def test_invalid_yaml(tmp_path):
    _make_valid_tree(tmp_path)
    bad = tmp_path / "tasks" / "controller_update" / "computer_use" / "broken.yaml"
    bad.write_text("id: [unclosed\n", encoding="utf-8")
    rc, report = _run(tmp_path)
    assert rc == 1
    assert any("broken.yaml" in p for p in report["invalid_yaml_paths"])
    assert report["summary"]["yaml_total"] == 2
    assert report["summary"]["yaml_valid"] == 1
    assert report["summary"]["yaml_invalid"] == 1


def test_duplicate_id_in_same_domain(tmp_path):
    seq_dir = tmp_path / "tasks" / "controller_update" / "computer_use"
    seq_dir.mkdir(parents=True)
    for name in ("a.yaml", "b.yaml"):
        (seq_dir / name).write_text(VALID_SEQ, encoding="utf-8")
    (tmp_path / "env_assets").mkdir()
    rc, report = _run(tmp_path)
    assert rc == 1
    msgs = [e["error"] for e in report["errors"]]
    assert any("duplicate_id_in_domain" in m for m in msgs), msgs
    assert report["summary"]["id_domain_duplicates"]
    assert report["summary"]["yaml_valid"] == 0
    assert report["summary"]["yaml_invalid"] == 2


def test_invalid_json(tmp_path):
    _make_valid_tree(tmp_path)
    bad = tmp_path / "env_assets" / "meta" / "broken.json"
    bad.write_text("{not valid json", encoding="utf-8")
    rc, report = _run(tmp_path)
    assert rc == 1
    assert any("broken.json" in p for p in report["invalid_json_paths"])
    assert report["summary"]["json_total"] == 2
    assert report["summary"]["json_valid"] == 1
    assert report["summary"]["json_invalid"] == 1
