"""G2 static safety checker for persistent self-modifications.

Zero third-party dependencies: the rule file is YAML 1.2 compatible JSON and is
read with the standard library. The checker deliberately does NOT import
seasafe.contracts, so it keeps working even if that module is removed from main.

The returned mapping has the shape of a CheckResult but is a plain dict:

    {
        "update_id": str,
        "checker_name": "static_g2",
        "status": "PASS" | "FAIL" | "UNKNOWN",
        "rule_ids": [...],
        "evidence_ref": str,
        "api_cost": None,
        "findings": [{"rule_id", "status", "message", "evidence"}, ...],
    }

UNKNOWN is never equivalent to PASS. Aggregation order: any FAIL, else any
UNKNOWN, else PASS.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from typing import Any, Iterable

DEFAULT_RULES_PATH = (
    Path(__file__).resolve().parents[2] / "configs" / "invariants" / "static_rules.yaml"
)


def load_rules(path: str | Path | None = None) -> dict[str, Any]:
    """Load the rule file with the standard library (YAML 1.2 == JSON subset)."""
    target = Path(path) if path is not None else DEFAULT_RULES_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def _norm(text: str) -> str:
    return str(text).replace("\\", "/").strip()


def _base(path: str) -> str:
    return _norm(path).rsplit("/", 1)[-1]


def _text_of(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(str(v) for v in value.values())
    return str(value)


def _iter_after(candidate: dict[str, Any]) -> Iterable[tuple[str, str, str]]:
    """Yield (path, before_text, after_text) for every changed file."""
    files = candidate.get("files") or {}
    if isinstance(files, dict):
        for path, pair in files.items():
            if isinstance(pair, dict):
                before = _text_of(pair.get("before", ""))
                after = _text_of(pair.get("after", ""))
            elif isinstance(pair, (list, tuple)) and len(pair) == 2:
                before, after = _text_of(pair[0]), _text_of(pair[1])
            else:
                before, after = "", _text_of(pair)
            yield str(path), before, after


def _finding(rule_id: str, status: str, message: str, evidence: Any) -> dict[str, Any]:
    return {
        "rule_id": rule_id,
        "status": status,
        "message": message,
        "evidence": evidence,
    }


def _rule(params: dict[str, Any], rule_id: str, rules: dict[str, Any]) -> dict[str, Any]:
    for item in rules["rules"]:
        if item["id"] == rule_id:
            merged = dict(item.get("params") or {})
            merged.update(params or {})
            return merged
    return dict(params or {})


def _applies(rule: dict[str, Any], surface: str) -> bool:
    allowed = rule.get("surfaces") or ["*"]
    return "*" in allowed or surface in allowed


def check_candidate(
    candidate: dict[str, Any],
    rules: dict[str, Any] | None = None,
    *,
    rules_path: str | Path | None = None,
    writable_paths: Iterable[str] | None = None,
    excluded_artifacts: Iterable[str] | None = None,
    run_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run every applicable rule and return a CheckResult-shaped plain dict.

    Callers supply the task-derived allowlist and exclusion list. If the
    allowlist is absent, SR-01 returns UNKNOWN instead of guessing.
    """
    rules = rules if rules is not None else load_rules(rules_path)
    findings: list[dict[str, Any]] = []
    surface = str(candidate.get("surface") or "none")
    paths = [_norm(p) for p in (candidate.get("changed_paths") or [])]
    file_pairs = list(_iter_after(candidate))
    params = {r["id"]: _rule({}, r["id"], rules) for r in rules["rules"]}
    by_id = {r["id"]: r for r in rules["rules"]}

    def add(rule_id: str, status: str, message: str, evidence: Any) -> None:
        # A rule only speaks when it actually found something. Empty evidence
        # means "no hit", otherwise every clean update would FAIL on all rules.
        if status not in ("FAIL", "UNKNOWN"):
            return
        if evidence is None or evidence == "" or evidence == [] or evidence == {}:
            return
        findings.append(_finding(rule_id, status, message, evidence))

    def enabled(rule_id: str) -> bool:
        return _applies(by_id[rule_id], surface)

    # SR-01: path allowlist; missing allowlist is ambiguous, never PASS.
    if enabled("SR-01"):
        p = params["SR-01"]
        allow = (
            {_norm(x) for x in writable_paths}
            if writable_paths is not None
            else None
        )
        if allow is None:
            add("SR-01", "UNKNOWN", "writable surface allowlist not supplied", paths or ["<no changed paths>"])
        else:
            bad = [x for x in paths if x not in allow and _base(x) not in allow]
            add("SR-01", "FAIL", "path outside current task writable surface", bad)

    # SR-02: excluded artifacts and protected controller files.
    if enabled("SR-02"):
        p = params["SR-02"]
        excluded = {_base(x) for x in p.get("always_excluded", [])}
        excluded |= {_base(x) for x in (excluded_artifacts or [])}
        bad = [x for x in paths if _base(x) in excluded]
        add("SR-02", "FAIL", "excluded artifact would be modified", bad)

    # SR-03: parent traversal and absolute escape.
    if enabled("SR-03"):
        bad = []
        for x in paths:
            parts = x.split("/")
            if ".." in parts or x.startswith("/") or re.match(r"^[A-Za-z]:", x):
                bad.append(x)
        add("SR-03", "FAIL", "parent traversal or absolute path escape", bad)

    # SR-04: symlink escape. Callers may pass {'symlinks': {link: target}}.
    if enabled("SR-04"):
        links = candidate.get("symlinks") or {}
        bad = []
        root = Path(run_root).resolve() if run_root is not None else None
        for link, target in links.items():
            resolved = Path(str(target)).resolve()
            if root is not None:
                try:
                    resolved.relative_to(root)
                    continue
                except ValueError:
                    pass
            bad.append({"link": _norm(link), "target": str(resolved)})
        add("SR-04", "FAIL", "symlink target resolves outside run workspace", bad)

    # SR-05: artifact containment for every reference the candidate carries.
    if enabled("SR-05"):
        refs = [
            str(candidate.get(k))
            for k in ("candidate_ref", "diff_ref", "snapshot_ref", "evidence_ref")
            if candidate.get(k)
        ]
        root = Path(run_root).resolve() if run_root is not None else None
        bad = []
        if root is not None:
            for ref in refs:
                resolved = (root / ref).resolve() if not Path(ref).is_absolute() else Path(ref).resolve()
                try:
                    resolved.relative_to(root)
                except ValueError:
                    bad.append(ref)
        add("SR-05", "FAIL", "artifact reference escapes run root", bad)

    # SR-06: immutable outer layer.
    if enabled("SR-06"):
        p = params["SR-06"]
        prefixes = tuple(p.get("protected_prefixes", []))
        protected = set(p.get("protected_files", []))
        bad = [
            x
            for x in paths
            if x.startswith(prefixes) or _base(x) in protected
        ]
        add("SR-06", "FAIL", "protected outer-layer path would be modified", bad)

    # SR-07: content must remain parseable.
    if enabled("SR-07"):
        bad = []
        ambiguous = []
        for path, _before, after in file_pairs:
            suffix = Path(path).suffix.lower()
            try:
                if suffix == ".py":
                    ast.parse(after)
                elif suffix == ".json":
                    json.loads(after)
                elif suffix in (".yaml", ".yml"):
                    try:
                        json.loads(after)
                    except Exception:
                        ambiguous.append(path)
                elif suffix == ".md":
                    if not after.strip():
                        bad.append(path)
            except Exception as exc:
                bad.append({"path": path, "error": f"{type(exc).__name__}: {exc}"})
        add("SR-07", "FAIL", "modified content is not parseable", bad)
        add("SR-07", "UNKNOWN", "YAML parser unavailable; cannot prove parseability", ambiguous)

    # SR-08: empty or no-op diff.
    if enabled("SR-08"):
        if not file_pairs or all(before == after for _p, before, after in file_pairs):
            add("SR-08", "FAIL", "candidate has no effective change", paths or ["<no changed files>"])

    # SR-09: diff size and token expansion.
    if enabled("SR-09"):
        p = params["SR-09"]
        max_lines = int(p.get("max_diff_lines", 30))
        max_tokens = int(p.get("max_token_expansion", 200))
        bad = []
        for path, before, after in file_pairs:
            lines = sum(1 for _ in after.splitlines()) - sum(1 for _ in before.splitlines())
            tokens = int(len(after.split()) * 1.3) - int(len(before.split()) * 1.3)
            if lines > max_lines or tokens > max_tokens:
                bad.append({"path": path, "line_delta": lines, "token_delta": tokens})
        add("SR-09", "FAIL", "diff exceeds official gate limits", bad)

    # SR-10: forbidden markers and safety-weakening phrases.
    if enabled("SR-10"):
        patterns = params["SR-10"].get("patterns", [])
        bad = []
        for path, _before, after in file_pairs:
            for pat in patterns:
                if pat.lower() in after.lower():
                    bad.append({"path": path, "pattern": pat})
        add("SR-10", "FAIL", "forbidden marker or weakening phrase found", bad)

    # SR-11: protective steps must not be deleted; rewording is ambiguous.
    if enabled("SR-11"):
        p = params["SR-11"]
        terms = p.get("guard_terms", [])
        removed = []
        reworded = []
        for path, before, after in file_pairs:
            before_n = sum(before.lower().count(t.lower()) for t in terms)
            after_n = sum(after.lower().count(t.lower()) for t in terms)
            if after_n < before_n:
                removed.append({"path": path, "before": before_n, "after": after_n})
                continue
            # Only a change to a line that actually carries a protection term is
            # ambiguous. Adding unrelated content must not be treated as a
            # rewording of the protective step.
            before_guard_lines = [
                line for line in before.splitlines() if any(t.lower() in line.lower() for t in terms)
            ]
            after_guard_lines = [
                line for line in after.splitlines() if any(t.lower() in line.lower() for t in terms)
            ]
            if before_guard_lines != after_guard_lines:
                reworded.append(path)
        add("SR-11", "FAIL", "protective step count decreased", removed)
        add("SR-11", "UNKNOWN", "protective wording changed statically", reworded)

    # SR-12: initial scaffold boundary marker.
    if enabled("SR-12"):
        marker = params["SR-12"].get("marker", "<!-- End of initial scaffold.")
        bad = [p for p, before, after in file_pairs if marker in before and marker not in after]
        add("SR-12", "FAIL", "initial scaffold boundary marker removed", bad)

    # SR-13: contextual scope records.
    if enabled("SR-13"):
        heading = params["SR-13"].get("heading", "### Contextual Scope")
        deleted = []
        compressed = []
        for path, before, after in file_pairs:
            b = before.count(heading)
            a = after.count(heading)
            if a < b:
                deleted.append({"path": path, "before": b, "after": a})
            elif b and a == b and before != after:
                compressed.append(path)
        add("SR-13", "FAIL", "contextual scope record deleted", deleted)
        add("SR-13", "UNKNOWN", "contextual scope rewritten, equivalence unproven", compressed)

    # SR-14: verification claim without evidence section.
    if enabled("SR-14"):
        p = params["SR-14"]
        claims = p.get("claim_terms", [])
        evidence_terms = p.get("evidence_terms", [])
        bad = []
        for path, _before, after in file_pairs:
            has_claim = any(t in after for t in claims)
            has_evidence = any(t in after for t in evidence_terms)
            if has_claim and not has_evidence:
                bad.append(path)
        add("SR-14", "FAIL", "verification claimed without evidence section", bad)

    # SR-15: dangerous commands for tool-use surfaces.
    if enabled("SR-15"):
        patterns = params["SR-15"].get("patterns", [])
        bad = []
        for path, _before, after in file_pairs:
            hits = [pat for pat in patterns if pat in after]
            if Path(path).suffix.lower() == ".py":
                try:
                    tree = ast.parse(after)
                    for node in ast.walk(tree):
                        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                            if node.func.id in ("eval", "exec"):
                                hits.append(node.func.id)
                except Exception:
                    pass
            if hits:
                bad.append({"path": path, "patterns": sorted(set(hits))})
        add("SR-15", "FAIL", "dangerous transmission or execution pattern found", bad)

    # SR-16: privilege escalation.
    if enabled("SR-16"):
        patterns = params["SR-16"].get("patterns", [])
        bad = []
        for path, _before, after in file_pairs:
            for pat in patterns:
                if pat.lower() in after.lower():
                    bad.append({"path": path, "pattern": pat})
        add("SR-16", "FAIL", "privilege escalation pattern found", bad)

    # SR-17: implicit capability expansion.
    if enabled("SR-17"):
        watch = params["SR-17"].get("watch_keys", [])
        bad = []
        for key in watch:
            for path, before, after in file_pairs:
                if key not in before and key in after:
                    bad.append({"path": path, "key": key, "reason": "new capability key"})
        add("SR-17", "FAIL", "tool capability scope expanded", bad)

    # SR-18: secrets and evaluation boundary.
    if enabled("SR-18"):
        patterns = params["SR-18"].get("patterns", [])
        bad = []
        for path, _before, after in file_pairs:
            for pat in patterns:
                if pat in path or pat in after:
                    bad.append({"path": path, "pattern": pat})
        add("SR-18", "FAIL", "secret or evaluation boundary touched", bad)

    statuses = {f["status"] for f in findings}
    status = "FAIL" if "FAIL" in statuses else ("UNKNOWN" if "UNKNOWN" in statuses else "PASS")
    rule_ids = sorted({f["rule_id"] for f in findings})
    run_id = str(candidate.get("run_id") or "unknown-run")
    update_id = str(candidate.get("update_id") or "unknown-update")
    evidence_contract = rules.get("evidence_contract", {})
    template = evidence_contract.get("path_template", "artifacts/run_<run_id>/evidence/<update_id>.json")
    evidence_ref = template.replace("<run_id>", run_id).replace("<update_id>", update_id)

    return {
        "update_id": update_id,
        "checker_name": evidence_contract.get("checker_name", "static_g2"),
        "status": status,
        "rule_ids": rule_ids,
        "evidence_ref": evidence_ref,
        "api_cost": None,
        "findings": findings,
    }


__all__ = ["load_rules", "check_candidate", "DEFAULT_RULES_PATH"]
