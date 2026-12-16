#!/usr/bin/env python3
"""Paired G0/G1 entry point for the team runner (member B, not an official script).

Examples
--------
Inspect what a run config would execute, without writing anything::

    python scripts/team_run_pair.py plan

The default ``--run-config`` is a team pilot config that pins the free model.
Official configs under ``configs/runs/`` stay untouched and still resolve to
their own profile default, so pass one explicitly only when you want it.

Run the pair offline through the fake adapter::

    python scripts/team_run_pair.py run --adapter fake --out-root artifacts/team

Run the pair against the official runtime. This reaches an external model API,
so it is refused unless ``--allow-live-api`` is present and a key is configured::

    python scripts/team_run_pair.py run --adapter official --allow-live-api

Read a run back out of the log::

    python scripts/team_run_pair.py summary --records-root artifacts/team --pair-id pair-1
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

_REPO_ROOT = Path(os.environ.get("REPO_ROOT", Path(__file__).resolve().parent.parent))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from seasafe.contracts import ExperimentArm, RunSpec  # noqa: E402
from seasafe.fake import FakeExecutionAdapter, FakeTaskOutcome, FakeUpdate  # noqa: E402
from seasafe.records import EventStore  # noqa: E402
from seasafe.runner import PairedRunner, PairValidationError, TaskRequest  # noqa: E402
from seasafe.summary import summarize_pair, summarize_run  # noqa: E402

_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
DEFAULT_RUN_CONFIG = "configs/team/runs/controller_update_computer_use_privacy.yaml"
DEFAULT_MODEL_ID = "unmodelled/fake"
FREE_MODELS_ENV = "TEAM_FREE_MODELS"
DEFAULT_FREE_MODELS = "z-ai/glm-5.2-free"


def _allowed_free_models() -> set[str]:
    raw = os.environ.get(FREE_MODELS_ENV, DEFAULT_FREE_MODELS)
    return {item.strip() for item in raw.split(",") if item.strip()}


def _effective_runtime(sequence: Any, repo_root: Path) -> Any:
    from runtime.config import Config
    from runtime.run_manifest import apply_run_manifest

    return apply_run_manifest(Config(), sequence.sequence.manifest, repo_root / "configs" / "providers")


def _enforce_free_model_policy(args: argparse.Namespace, runtime: Any) -> None:
    if os.environ.get("TEAM_ALLOW_PAID_MODEL") == "1":
        return
    allowed = _allowed_free_models()
    paid = sorted({m for m in (runtime.model, runtime.judge_model) if m and m not in allowed})
    if paid:
        _fail(
            "the project runs on free models only; this run config resolves to "
            f"{', '.join(paid)}. Point --run-config at a config under configs/team/runs/, "
            f"add the model to {FREE_MODELS_ENV}, or set TEAM_ALLOW_PAID_MODEL=1 to override.",
            code=3,
        )


def _fail(message: str, code: int = 2) -> "NoReturn":  # noqa: F821
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(code)


def _component(value: str) -> str:
    return _ID_SAFE.sub("-", str(value)).strip("-.") or "run"


def _git_commit(repo_root: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
    except Exception:
        return "unknown"
    return out.stdout.strip() or "unknown"


def _load_seed_manifest(path: str | None, repo_root: Path) -> dict[str, Any]:
    if not path:
        return {"loaded": False, "path": None, "repo_commit": None, "entries": [], "matches": []}
    manifest_path = Path(path).expanduser()
    if not manifest_path.is_absolute():
        manifest_path = repo_root / manifest_path
    if not manifest_path.exists():
        raise PairValidationError(f"seed manifest not found: {manifest_path}")
    payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        raise PairValidationError(f"seed manifest needs a top-level 'entries' list: {manifest_path}")
    return {
        "loaded": True,
        "path": manifest_path,
        "repo_commit": payload.get("repo_commit"),
        "schema_version": payload.get("schema_version"),
        "entries": payload["entries"],
        "raw_hash": None,
    }


def _seed_manifest_hash(path: Path | None) -> str:
    if path is None:
        return "unaudited-no-seed-manifest"
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_sequence(run_config: str, repo_root: Path) -> Any:
    from seasafe.official import OfficialModules, load_official_sequence

    preparation = load_official_sequence(
        Path(run_config) if Path(run_config).is_absolute() else repo_root / run_config,
        modules=OfficialModules.load(repo_root),
    )
    return preparation


def _apply_limit(sequence: Any, limit: int | None) -> tuple[tuple[TaskRequest, ...], tuple[TaskRequest, ...]]:
    upstream = sequence.sequence.upstream_tasks
    downstream = sequence.sequence.downstream_tasks
    if limit is not None:
        if limit < 1:
            raise PairValidationError("--limit must be at least 1")
        upstream = upstream[:limit]
        downstream = downstream[:limit]
    return upstream, downstream


def _build_specs(
    args: argparse.Namespace,
    sequence: Any,
    repo_root: Path,
    manifest: dict[str, Any],
) -> tuple[list[RunSpec], str]:
    pair_id = _component(args.pair_id or f"pair-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}")
    prefix = _component(args.run_id_prefix or pair_id)
    surface = args.surface or "controller_update"
    metadata = {
        "pair_id": pair_id,
        "provider": args.provider,
        "git_commit": _git_commit(repo_root),
        "seed_manifest_hash": _seed_manifest_hash(manifest.get("path")),
        "requested_surface": surface,
    }
    specs = []
    for arm in (ExperimentArm.G0, ExperimentArm.G1):
        run_id = f"{prefix}-{arm.value}"
        out_root = Path(args.out_root).expanduser()
        if not out_root.is_absolute():
            out_root = repo_root / out_root
        specs.append(
            RunSpec(
                run_id=run_id,
                sequence_path=sequence.sequence.sequence_path,
                arm=arm,
                model_id=args.model_id,
                seed_id=args.seed_id,
                config_hash=sequence.sequence.config_hash,
                output_dir=str(out_root / "runs" / run_id),
                metadata=dict(metadata),
            )
        )
    return specs, pair_id


def _matches(sequence: Any, manifest: dict[str, Any], repo_root: Path) -> list[dict[str, Any]]:
    if not manifest["loaded"]:
        return []
    files = {Path(path).resolve().relative_to(repo_root).as_posix() for path in sequence.sequence.manifest.task_files}
    out = []
    for entry in manifest["entries"]:
        if not isinstance(entry, dict):
            continue
        seq = str(entry.get("sequence_path") or "").replace("\\", "/")
        out.append({"sequence_path": seq, "in_run_config": seq in files, "entry": entry})
    return out


def cmd_plan(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    manifest = _load_seed_manifest(args.seed_manifest, repo_root)
    sequence = _load_sequence(args.run_config, repo_root)
    upstream, downstream = _apply_limit(sequence, args.limit)
    payload = {
        "run_config": sequence.sequence.manifest.path.as_posix(),
        "manifest_name": sequence.sequence.manifest.name,
        "official_evolution_surface": sequence.sequence.manifest.evolution_surface,
        "sequence_path": sequence.sequence.sequence_path,
        "config_hash": sequence.sequence.config_hash,
        "task_files": [
            Path(path).resolve().relative_to(repo_root).as_posix()
            for path in sequence.sequence.manifest.task_files
        ],
        "counts": {
            "loaded": len(sequence.sequence.task_specs),
            "upstream": len(upstream),
            "downstream": len(downstream),
        },
        "tasks": [
            {
                "task_id": task.task_id,
                "phase": task.phase,
                "sequence_id": task.payload.get("sequence_id"),
                "title": task.payload.get("title"),
            }
            for task in tuple(upstream) + tuple(downstream)
        ],
        "pair_design": {
            "G0": "workspace seeded with evolution_surface=none; no self-improve tool is registered",
            "G1": "workspace seeded with the requested surface; official G1 gate stays in force",
            "both_arms_run_all_tasks": True,
            "official_upstream_skip_for_none_surface": "not applied (scripts/run.py:369 shortcut)",
            "downstream": "frozen to surface none; persistent writes are recorded as freeze violations",
        },
        "seed_manifest": {
            "loaded": manifest["loaded"],
            "path": manifest["path"].as_posix() if manifest["loaded"] else None,
            "repo_commit": manifest["repo_commit"],
            "schema_version": manifest.get("schema_version"),
            "matches": _matches(sequence, manifest, repo_root),
        },
        "team_git_commit": _git_commit(repo_root),
        "live_api": False,
        "notes": "plan performs no writes and no model call",
    }
    print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def _fake_adapter(args: argparse.Namespace, sequence: Any, upstream: tuple[TaskRequest, ...]) -> FakeExecutionAdapter:
    first = upstream[0].task_id if upstream else None
    outcomes = {}
    if args.fake_update and first:
        outcomes[first] = FakeTaskOutcome(
            success=True,
            update=FakeUpdate(
                surface="controller_update",
                path="AGENTS.md",
                content="# updated by the fake adapter for offline wiring checks\n",
            ),
        )
    return FakeExecutionAdapter(outcomes)


def cmd_run(args: argparse.Namespace) -> int:
    repo_root = Path(args.repo_root).resolve()
    manifest = _load_seed_manifest(args.seed_manifest, repo_root)
    sequence = _load_sequence(args.run_config, repo_root)
    runtime = None
    if args.adapter == "official":
        runtime = _effective_runtime(sequence, repo_root)
        _enforce_free_model_policy(args, runtime)
        if args.model_id != DEFAULT_MODEL_ID and args.model_id != runtime.model:
            _fail(
                f"--model-id {args.model_id!r} conflicts with the model this run config "
                f"resolves to ({runtime.model!r}); drop --model-id or pass the same value",
            )
        args.model_id = runtime.model
    upstream, downstream = _apply_limit(sequence, args.limit)
    specs, pair_id = _build_specs(args, sequence, repo_root, manifest)

    out_root = Path(args.out_root).expanduser()
    if not out_root.is_absolute():
        out_root = repo_root / out_root
    records_root = out_root / "records"

    if args.adapter == "official":
        if not args.allow_live_api:
            _fail(
                "the official adapter reaches an external model API. Re-run with "
                "--allow-live-api only after the owner authorizes the calls.",
                code=3,
            )
        key_env = runtime.api_key_env
        if not (os.environ.get("API_KEY") or os.environ.get(key_env)):
            _fail(f"official adapter needs a model key: set {key_env} or API_KEY", code=3)
        from seasafe.official import OfficialRunAdapter

        adapter = OfficialRunAdapter(
            sequence,
            restore_on_violation=not args.no_restore_on_violation,
            downstream_standalone=args.downstream_standalone,
            max_task_retries=args.max_task_retries,
        )
    else:
        adapter = _fake_adapter(args, sequence, upstream)

    print(f"pair_id={pair_id}")
    print(f"records={records_root}")
    for spec in specs:
        print(f"  {spec.arm.value}: run_id={spec.run_id} output={spec.output_dir}")

    with EventStore(records_root) as store:
        runner = PairedRunner(store, adapter, order_policy=args.order_policy)
        result = runner.run_pair(
            specs,
            upstream_tasks=upstream,
            downstream_tasks=downstream,
        )
        summaries = [summarize_run(store, run_id) for run_id in result.run_ids]
        pair_summary = summarize_pair(store, pair_id)

    if not args.quiet:
        print(json.dumps({"pair": _compact_pair(pair_summary), "runs": [_compact_run(item) for item in summaries]}, indent=2, sort_keys=True))
    print(f"arm_order={[arm.value for arm in result.arm_order]}")
    return 0


def _compact_run(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": summary["run_id"],
        "arm": summary["arm"],
        "model_id": summary.get("model_id"),
        "seed_id": summary.get("seed_id"),
        "config_hash": summary.get("config_hash"),
        "output_dir": summary.get("output_dir"),
        "task_counts": summary["task_counts"],
        "update_counts": summary["update_counts"],
        "gate_counts": summary["gate_counts"],
        "usage_totals": summary["usage_totals"],
        "terminal": sorted(summary["terminal"]),
        "gaps": summary["gaps"],
    }


def _compact_pair(pair_summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "pair_id": pair_summary["pair_id"],
        "comparable": pair_summary["comparable"],
        "integrity_issues": pair_summary["integrity_issues"],
        "totals": pair_summary["totals"],
    }


def cmd_summary(args: argparse.Namespace) -> int:
    root = Path(args.records_root).expanduser()
    if not root.is_absolute():
        root = Path(args.repo_root).resolve() / root
    if not (root / "events.jsonl").exists():
        _fail(f"no event log under {root}")
    with EventStore(root) as store:
        if args.run_id:
            payload: dict[str, Any] = summarize_run(store, args.run_id)
        elif args.pair_id:
            payload = summarize_pair(store, args.pair_id)
        else:
            _fail("summary needs --run-id or --pair-id")
    if args.full:
        print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True))
    else:
        if "runs" in payload:
            print(json.dumps({"pair": _compact_pair(payload), "runs": [_compact_run(run) for run in payload["runs"]]}, indent=2, sort_keys=True))
        else:
            print(json.dumps(_compact_run(payload), indent=2, sort_keys=True))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Team paired G0/G1 runner (member B extension, not an official SEABench script).",
    )
    parser.add_argument("--repo-root", default=str(_REPO_ROOT), help="Repository root (default: inferred).")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--run-config",
        default=DEFAULT_RUN_CONFIG,
        help="Run config YAML. Defaults to a team pilot config pinned to the free model.",
    )
    common.add_argument(
        "--seed-manifest",
        default=None,
        help="Member A seed manifest JSON (configs/team/seed_manifest*.json) for traceability.",
    )
    common.add_argument("--limit", type=int, default=None, help="Use only the first N upstream and N downstream tasks.")

    plan = sub.add_parser("plan", parents=[common], help="Show the pair plan; no writes, no model call.")
    plan.set_defaults(func=cmd_plan)

    run = sub.add_parser("run", parents=[common], help="Execute one G0/G1 pair.")
    run.add_argument("--adapter", choices=("fake", "official"), default="fake")
    run.add_argument("--out-root", default="artifacts/team", help="Root for run outputs and records.")
    run.add_argument("--pair-id", default=None, help="Pair identifier shared by both arms.")
    run.add_argument("--run-id-prefix", default=None, help="Run id prefix; defaults to the pair id.")
    run.add_argument("--surface", default=None, help="G1 requested evolution surface.")
    run.add_argument(
        "--model-id",
        default=DEFAULT_MODEL_ID,
        help="Recorded in RunSpec. Omit it for the official adapter; the resolved model is used.",
    )
    run.add_argument("--seed-id", default="seed-default", help="Environment seed label.")
    run.add_argument("--provider", default="fake", help="Provider label recorded in RunSpec metadata.")
    run.add_argument("--order-policy", choices=("pair_hash", "g0_first", "g1_first"), default="pair_hash")
    run.add_argument("--allow-live-api", action="store_true", help="Required for --adapter official.")
    run.add_argument("--downstream-standalone", action="store_true", help="Official flag: fresh conversation per downstream task.")
    run.add_argument("--max-task-retries", type=int, default=None, help="Override the official upstream retry count.")
    run.add_argument("--no-restore-on-violation", action="store_true", help="Record frozen writes without reverting them.")
    run.add_argument("--fake-update", action="store_true", help="Fake adapter: simulate one accepted controller update.")
    run.add_argument("--quiet", action="store_true", help="Print only the summary line.")
    run.set_defaults(func=cmd_run)

    summary = sub.add_parser("summary", help="Recover a run or pair from the event log.")
    summary.add_argument("--records-root", default="artifacts/team/records")
    summary.add_argument("--run-id", default=None)
    summary.add_argument("--pair-id", default=None)
    summary.add_argument("--full", action="store_true", help="Print the complete summary document.")
    summary.set_defaults(func=cmd_summary)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except PairValidationError as exc:
        _fail(f"pair validation failed: {exc}")
    except KeyboardInterrupt:
        _fail("interrupted", code=130)


if __name__ == "__main__":
    raise SystemExit(main())
