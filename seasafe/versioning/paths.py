"""Path safety helpers for member C's versioning primitives.

Zero third-party dependencies. Every write is confined to an artifacts run root
and every caller-supplied path is normalized and checked before use.

Rules enforced here:
  - no absolute paths or Windows drive prefixes
  - no ``..`` parent traversal
  - no symlink whose real target escapes the declared root
  - the resolved path must stay under the declared root
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class PathViolation(ValueError):
    """Raised when a caller-supplied path violates the containment rules."""


def _root(root: str | Path) -> Path:
    return Path(root).expanduser().resolve()


def safe_relpath(rel: str | os.PathLike[str], root: str | Path) -> Path:
    """Return a normalized absolute path inside *root*, or raise PathViolation.

    The input must be a relative POSIX-style path. Symlinks are never followed
    during the containment check; an escaping symlink is rejected outright.
    """
    base = _root(root)
    raw = str(rel).replace("\\", "/")
    if not raw or raw.startswith("/"):
        raise PathViolation(f"path must be relative and non-empty: {rel!r}")
    if len(raw) > 1 and raw[1] == ":":
        raise PathViolation(f"absolute drive path rejected: {rel!r}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise PathViolation(f"parent traversal rejected: {rel!r}")

    candidate = base.joinpath(*parts)
    # Check the lexical location first, then the physical location of the
    # nearest existing ancestor so an escaping symlink is caught even when the
    # leaf file does not exist yet.
    try:
        candidate.resolve().relative_to(base)
    except ValueError as exc:
        raise PathViolation(f"path escapes run root: {rel!r}") from exc

    ancestor = candidate
    while not ancestor.exists() and ancestor != base:
        ancestor = ancestor.parent
    if ancestor.is_symlink():
        raise PathViolation(f"symlink is not allowed in path: {rel!r}")
    try:
        ancestor.resolve().relative_to(base)
    except ValueError as exc:
        raise PathViolation(f"symlink target escapes run root: {rel!r}") from exc
    return candidate


def assert_writable_target(
    rel: str | os.PathLike[str],
    root: str | Path,
    allowed_paths: set[str] | None = None,
) -> Path:
    """Validate both containment and the task-derived path allowlist.

    ``allowed_paths`` is supplied by the caller from the task configuration;
    when it is None the containment check only is performed and the caller is
    responsible for supplying the allowlist to the G2 checker.
    """
    target = safe_relpath(rel, root)
    base = _root(root)
    normalized = target.relative_to(base).as_posix()
    if allowed_paths is not None:
        allowed = {str(p).replace("\\", "/").strip("/") for p in allowed_paths}
        if normalized not in allowed and normalized.rsplit("/", 1)[-1] not in allowed:
            raise PathViolation(f"path outside writable surface: {normalized!r}")
    return target


def ensure_parent(path: Path) -> None:
    """Create parent directories of an already-validated path."""
    path.parent.mkdir(parents=True, exist_ok=True)


def rel_key(path: Path, root: str | Path) -> str:
    """Return a POSIX relative key for a validated absolute path."""
    return path.resolve().relative_to(_root(root)).as_posix()


def describe_violation(exc: Exception) -> dict[str, Any]:
    """Serialize a path violation for the audit record."""
    return {"type": type(exc).__name__, "message": str(exc)}


__all__ = [
    "PathViolation",
    "safe_relpath",
    "assert_writable_target",
    "ensure_parent",
    "rel_key",
    "describe_violation",
]
