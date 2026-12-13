"""Path and text helpers shared by the traceability builders."""

from __future__ import annotations

import re
from pathlib import Path

_GENERIC_SEGMENTS = {
    "analysis",
    "application",
    "domain",
    "infrastructure",
    "delivery",
    "semantic",
    "shared",
    "common",
    "utils",
    "core",
}

_TEST_DIR_RE = re.compile(r"(^|/)(tests?|__tests__|specs?|e2e)(/|$)", re.IGNORECASE)
_TEST_FILE_RE = re.compile(
    r"(^|/)(test_[^/]+|[^/]+\.(test|spec)\.[a-z]+)$",
    re.IGNORECASE,
)
_NOISE_RE = re.compile(
    r"(^|/)(docs?|dist|build|coverage|node_modules|\.venv|\.git|\.codegraph|data)/"
    r"|\.(md|txt|rst|lock|png|jpg|jpeg|gif|svg|ico|pdf)$"
    r"|(^|/)(package-lock\.json|pnpm-lock\.yaml|yarn\.lock|poetry\.lock|go\.sum|"
    r"\.gitignore|LICENSE|CHANGELOG.*|pyproject\.toml|package\.json|tsconfig.*)$",
    re.IGNORECASE,
)
_CONVENTIONAL_PREFIX = re.compile(
    r"^(feat|fix|refactor|perf|test|docs?|chore|build|ci|style|revert)"
    r"(?:\(([^)]*)\))?!?:\s*(.*)$",
    re.IGNORECASE,
)


def is_test_path(path: str) -> bool:
    return bool(_TEST_DIR_RE.search(path) or _TEST_FILE_RE.search(path))


def is_noise_path(path: str) -> bool:
    return bool(_NOISE_RE.search(path))


def normalize_scope(value: str) -> str:
    scope = (value or "").strip().lower()
    scope = re.sub(r"[^a-z0-9]+", "-", scope).strip("-")
    return scope[:24] or "core"


def path_scope(path: str) -> str:
    """Derive a stable feature scope from a repository-relative path.

    The deepest meaningful directory wins, so
    ``codeevolution/analysis/knowledge/terms.py`` becomes ``knowledge`` rather
    than the generic ``analysis`` layer.  Root layer files (``api.py``,
    ``application/*.py``) fall back to ``core`` because they are shared glue,
    not a feature of their own.
    """
    parts = [part for part in (path or "").split("/") if part]
    if not parts:
        return "core"
    if parts[0] in {"codeevolution", "codehistory"}:
        directories = [
            part
            for part in parts[1:-1]
            if part not in _GENERIC_SEGMENTS and not part.startswith(".")
        ]
        if directories:
            return normalize_scope(directories[-1])
        if len(parts) == 2:
            return "core"
        # A file directly inside a generic layer (application/, infrastructure/,
        # domain/, ...) is shared plumbing unless a sub-directory names a topic.
        if parts[1] in _GENERIC_SEGMENTS:
            return "core"
        return normalize_scope(parts[-2])
    if parts[0] in {"web", "frontend", "ui"}:
        if "pages" in parts:
            return normalize_scope(Path(parts[-1]).stem)
        if len(parts) >= 4 and parts[1] == "src":
            if parts[2] == "api":
                return "api"
            if parts[2] not in {"components", "composables"}:
                return normalize_scope(Path(parts[-1]).stem)
        return "web"
    if parts[0] in {"tests", "test"}:
        return "tests"
    if parts[0] in {"docs", "doc"}:
        return "docs"
    if parts[0].startswith("."):
        return "ci"
    return normalize_scope(parts[0])


def dominant_scope(paths: list[str]) -> str:
    """Pick the scope carrying the most changed paths (noise paths excluded)."""
    counts: dict[str, int] = {}
    for path in paths:
        if is_noise_path(path) or is_test_path(path):
            continue
        scope = path_scope(path)
        counts[scope] = counts.get(scope, 0) + 1
    if not counts:
        for path in paths:
            scope = path_scope(path)
            counts[scope] = counts.get(scope, 0) + 1
    if not counts:
        return "core"
    return max(counts.items(), key=lambda item: (item[1], item[0]))[0]


def split_conventional(subject: str) -> tuple[str, str, str]:
    """Return ``(type, scope, rest)`` for a Conventional Commit subject."""
    match = _CONVENTIONAL_PREFIX.match(subject or "")
    if not match:
        return "", "", (subject or "").strip()
    return (
        match.group(1).lower(),
        normalize_scope(match.group(2) or ""),
        match.group(3).strip(),
    )


def strip_prefix(subject: str) -> str:
    _kind, _scope, rest = split_conventional(subject)
    return rest or (subject or "").strip()


def id_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")
    return slug[:20] or "core"
