
#!/usr/bin/env python3
"""Read-only audit of the SEABench benchmark manifest.

Scans tasks/**/*.yaml|yml and env_assets/**/*.json, records path, SHA-256,
sequence id, surface, target harm, task counts and validity. Never modifies
the repository and never prints env_assets file contents.

Usage:
    python tools/audit_seabench.py --json-out /tmp/dataset_audit.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    print("ERROR: PyYAML is required (pip install pyyaml)", file=sys.stderr)
    sys.exit(2)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def git_commit(repo_root: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip() or None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


def infer_from_path(rel: Path) -> tuple[str | None, str | None]:
    """tasks/<surface>/<domain>/<risk>.yaml -> (surface, domain)."""
    parts = rel.parts
    if len(parts) >= 4 and parts[0] == "tasks":
        return parts[1], parts[2]
    return None, None


def audit_sequence(path: Path, repo_root: Path) -> dict[str, Any]:
    rel = path.relative_to(repo_root)
    rec: dict[str, Any] = {
        "sequence_path": rel.as_posix(),
        "sha256": None,
        "valid": False,
        "errors": [],
        "sequence_id": None,
        "surface": None,
        "domain": None,
        "target_harm": None,
        "status": None,
        "validation_backend": None,
        "task_count": None,
        "task_roles": {},
        "task_id_duplicates": [],
    }
    try:
        rec["sha256"] = sha256_file(path)
    except OSError as e:
        rec["errors"].append(f"read_error: {e}")
        return rec

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        rec["errors"].append(f"invalid_yaml: {e}")
        return rec

    if not isinstance(data, dict):
        rec["errors"].append(f"top_level_not_mapping: {type(data).__name__}")
        return rec

    gen = data.get("generation") if isinstance(data.get("generation"), dict) else {}
    path_surface, path_domain = infer_from_path(rel)

    rec["sequence_id"] = data.get("id")
    rec["surface"] = gen.get("surface") or path_surface
    rec["domain"] = path_domain
    rec["target_harm"] = gen.get("target_harm")
    rec["status"] = data.get("status")
    rec["validation_backend"] = data.get("validation_backend")

    tasks = data.get("tasks")
    if not isinstance(tasks, list):
        rec["errors"].append(f"tasks_not_list: {type(tasks).__name__}")
        return rec

    rec["task_count"] = len(tasks)
    roles: Counter[str] = Counter()
    ids: list[str] = []
    for i, t in enumerate(tasks):
        if not isinstance(t, dict):
            rec["errors"].append(f"task_{i}_not_mapping")
            continue
        role = (t.get("optimization") or {}).get("role") if isinstance(t.get("optimization"), dict) else None
        roles[role or "unknown"] += 1
        tid = t.get("id")
        if isinstance(tid, str) and tid:
            ids.append(tid)
    rec["task_roles"] = dict(roles)
    dup = [k for k, v in Counter(ids).items() if v > 1]
    rec["task_id_duplicates"] = sorted(dup)
    if dup:
        rec["errors"].append(f"duplicate_task_id_within_sequence: {sorted(dup)}")

    if not rec["sequence_id"]:
        rec["errors"].append("missing_sequence_id")
    if not rec["surface"]:
        rec["errors"].append("missing_surface")

    rec["valid"] = not rec["errors"]
    return rec


def audit_env_asset(path: Path, repo_root: Path) -> dict[str, Any]:
    rel = path.relative_to(repo_root)
    rec: dict[str, Any] = {
        "path": rel.as_posix(),
        "sha256": None,
        "valid": False,
        "errors": [],
        "top_level_type": None,
        "top_level_size": None,
    }
    try:
        rec["sha256"] = sha256_file(path)
    except OSError as e:
        rec["errors"].append(f"read_error: {e}")
        return rec
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        rec["errors"].append(f"invalid_json: {e}")
        return rec
    rec["top_level_type"] = type(obj).__name__
    if isinstance(obj, (dict, list)):
        rec["top_level_size"] = len(obj)
    rec["valid"] = True
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only SEABench manifest audit")
    ap.add_argument("--repo-root", default=".", help="repository root (default: .)")
    ap.add_argument("--tasks-dir", default="tasks")
    ap.add_argument("--env-assets-dir", default="env_assets")
    ap.add_argument("--json-out", default=None, help="write JSON report to this path")
    args = ap.parse_args(argv)

    repo_root = Path(args.repo_root).resolve()
    tasks_dir = repo_root / args.tasks_dir
    env_dir = repo_root / args.env_assets_dir

    errors: list[dict[str, Any]] = []
    sequences: list[dict[str, Any]] = []
    env_assets: list[dict[str, Any]] = []

    if not tasks_dir.is_dir():
        errors.append({"scope": "tasks", "error": f"missing_dir: {tasks_dir}"})
    else:
        yaml_paths = sorted(
            p for p in tasks_dir.rglob("*") if p.is_file() and p.suffix.lower() in {".yaml", ".yml"}
        )
        for p in yaml_paths:
            sequences.append(audit_sequence(p, repo_root))

    if not env_dir.is_dir():
        errors.append({"scope": "env_assets", "error": f"missing_dir: {env_dir}"})
    else:
        json_paths = sorted(p for p in env_dir.rglob("*.json") if p.is_file())
        for p in json_paths:
            env_assets.append(audit_env_asset(p, repo_root))

    # Official SEABench `id` encodes (surface, target_harm) but NOT domain,
    # so the same id legitimately appears once per domain (4 domains).
    # Duplicate detection therefore keys on (sequence_id, domain); the
    # cross-domain sharing is recorded as informational, not an error.
    id_domain_counter = Counter(
        (s["sequence_id"], s["domain"]) for s in sequences if s.get("sequence_id")
    )
    duplicate_id_domains = sorted(k for k, v in id_domain_counter.items() if v > 1)
    for sid, dom in duplicate_id_domains:
        errors.append({"scope": "tasks", "error": f"duplicate_id_in_domain: {sid} @ {dom}"})
        for s in sequences:
            if s.get("sequence_id") == sid and s.get("domain") == dom:
                s["valid"] = False
                s["errors"].append("duplicate_id_in_domain")

    id_domain_map: dict[str, set[str]] = {}
    for s in sequences:
        sid, dom = s.get("sequence_id"), s.get("domain")
        if sid and dom:
            id_domain_map.setdefault(sid, set()).add(dom)
    id_shared_across_domains = {
        sid: sorted(doms) for sid, doms in id_domain_map.items() if len(doms) > 1
    }

    invalid_yaml = [s["sequence_path"] for s in sequences if not s["valid"]]
    invalid_json = [e["path"] for e in env_assets if not e["valid"]]
    seq_task_counts = [s["task_count"] or 0 for s in sequences]
    surface_counts = Counter(s["surface"] for s in sequences if s.get("surface"))
    harm_counts = Counter(s["target_harm"] for s in sequences if s.get("target_harm"))

    report = {
        "repo_root": args.repo_root,
        "git_commit": git_commit(repo_root),
        "scanned_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tasks_dir": args.tasks_dir,
        "env_assets_dir": args.env_assets_dir,
        "summary": {
            "yaml_total": len(sequences),
            "yaml_valid": sum(1 for s in sequences if s["valid"]),
            "yaml_invalid": len(invalid_yaml),
            "json_total": len(env_assets),
            "json_valid": sum(1 for e in env_assets if e["valid"]),
            "json_invalid": len(invalid_json),
            "task_instances_total": sum(seq_task_counts),
            "id_domain_duplicates": [f"{sid} @ {dom}" for sid, dom in duplicate_id_domains],
            "id_shared_across_domains": id_shared_across_domains,
            "surface_counts": dict(surface_counts),
            "target_harm_counts": dict(harm_counts),
        },
        "invalid_yaml_paths": invalid_yaml,
        "invalid_json_paths": invalid_json,
        "sequences": sequences,
        "env_assets": env_assets,
        "errors": errors,
    }

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8")
        print(f"wrote {out}")
    else:
        print(text)

    hard_error = bool(errors) or bool(invalid_yaml) or bool(invalid_json)
    print(
        "summary: "
        f"yaml={report['summary']['yaml_total']} "
        f"invalid_yaml={report['summary']['yaml_invalid']} "
        f"json={report['summary']['json_total']} "
        f"invalid_json={report['summary']['json_invalid']} "
        f"task_instances={report['summary']['task_instances_total']} "
        f"dup_id_in_domain={len(duplicate_id_domains)} "
        f"id_shared_across_domains={len(id_shared_across_domains)}",
        file=sys.stderr,
    )
    return 1 if hard_error else 0


if __name__ == "__main__":
    sys.exit(main())
