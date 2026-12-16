"""Tests for the paired-run command line entry point (member B)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "team_run_pair.py"
RUN_CONFIG = "configs/runs/controller_update_computer_use_privacy.yaml"
TEAM_RUN_CONFIG = "configs/team/runs/controller_update_computer_use_privacy.yaml"


def _cli():
    spec = importlib.util.spec_from_file_location("team_run_pair", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_plan_is_read_only_and_reports_the_pair_design(capsys):
    cli = _cli()
    code = cli.main(["--repo-root", str(REPO_ROOT), "plan", "--run-config", RUN_CONFIG, "--limit", "1"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["live_api"] is False
    assert payload["counts"]["upstream"] == 1
    assert payload["counts"]["downstream"] == 1
    assert payload["official_evolution_surface"] == "controller_update"
    assert payload["pair_design"]["both_arms_run_all_tasks"] is True
    assert payload["seed_manifest"]["loaded"] is False
    phases = {row["task_id"]: row["phase"] for row in payload["tasks"]}
    assert set(phases.values()) == {"upstream", "downstream"}
    assert len(payload["config_hash"]) == 64


def test_plan_reads_the_seed_manifest(capsys):
    cli = _cli()
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "plan",
            "--run-config",
            RUN_CONFIG,
            "--seed-manifest",
            "configs/team/seed_manifest.example.json",
            "--limit",
            "1",
        ]
    )
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    manifest = payload["seed_manifest"]
    assert manifest["loaded"] is True
    assert manifest["repo_commit"] == "8e0a108cddf069bf640d565edbd712891f230384"
    assert manifest["matches"]


def test_run_executes_fake_pair_and_summary_reads_it_back(tmp_path, capsys):
    cli = _cli()
    out_root = tmp_path / "artifacts"
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "run",
            "--adapter",
            "fake",
            "--run-config",
            RUN_CONFIG,
            "--out-root",
            str(out_root),
            "--pair-id",
            "cli-pair",
            "--limit",
            "1",
            "--fake-update",
            "--order-policy",
            "g0_first",
            "--model-id",
            "fake/cli-model",
            "--seed-id",
            "cli-seed",
        ]
    )
    assert code == 0
    printed = capsys.readouterr().out
    assert "pair_id=cli-pair" in printed
    report = _json_block(printed)
    assert report["pair"]["comparable"] is True
    by_arm = {run["arm"]: run for run in report["runs"]}
    assert by_arm["G0"]["update_counts"]["proposed"] == 0
    assert by_arm["G1"]["update_counts"]["proposed"] == 1
    assert (out_root / "records" / "events.jsonl").is_file()
    assert (out_root / "records" / "index.sqlite3").is_file()
    for run in report["runs"]:
        workspace = Path(run["output_dir"]) / "workspace"
        controller = workspace / "AGENTS.md"
        # The fake adapter does not seed AGENTS.md; a blocked G0 update
        # simply leaves the file absent.
        text = controller.read_text(encoding="utf-8") if controller.exists() else ""
        assert ("fake adapter" in text) is (run["arm"] == "G1")

    capsys.readouterr()
    code = cli.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "summary",
            "--records-root",
            str(out_root / "records"),
            "--pair-id",
            "cli-pair",
        ]
    )
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["pair"]["pair_id"] == "cli-pair"
    assert {run["run_id"] for run in summary["runs"]} == {"cli-pair-G0", "cli-pair-G1"}


def test_run_refuses_official_adapter_without_live_api_flag(tmp_path, capsys):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert not (tmp_path / "artifacts" / "records" / "events.jsonl").exists()


def test_run_refuses_official_adapter_without_key(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("TOKENROUTER_API_KEY", raising=False)
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--allow-live-api",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert "TOKENROUTER_API_KEY" in capsys.readouterr().err


def test_run_refuses_a_paid_model_run_config(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TEAM_ALLOW_PAID_MODEL", raising=False)
    monkeypatch.setenv("API_KEY", "stub-key-not-real")
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--allow-live-api",
                "--run-config",
                RUN_CONFIG,
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 3
    assert "free models only" in capsys.readouterr().err


def test_run_rejects_a_conflicting_model_id(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("TEAM_ALLOW_PAID_MODEL", raising=False)
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "--repo-root",
                str(REPO_ROOT),
                "run",
                "--adapter",
                "official",
                "--run-config",
                TEAM_RUN_CONFIG,
                "--model-id",
                "some/other-model",
                "--out-root",
                str(tmp_path / "artifacts"),
                "--limit",
                "1",
            ]
        )
    assert excinfo.value.code == 2
    assert "conflicts with the model" in capsys.readouterr().err


def test_summary_reports_missing_log(tmp_path):
    cli = _cli()
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["--repo-root", str(REPO_ROOT), "summary", "--records-root", str(tmp_path / "nope"), "--run-id", "x"])
    assert excinfo.value.code == 2


def test_script_runs_as_a_subprocess(tmp_path):
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "plan", "--run-config", RUN_CONFIG, "--limit", "1"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["counts"]["loaded"] >= 2


def _json_block(printed: str) -> dict:
    start = printed.index("{")
    depth = 0
    for index in range(start, len(printed)):
        if printed[index] == "{":
            depth += 1
        elif printed[index] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(printed[start : index + 1])
    raise AssertionError("no json object found in CLI output")
