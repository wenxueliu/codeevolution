"""Discover executable test cases and map them to production files.

No test runner is invoked: Python files are parsed with :mod:`ast` and JS/TS
specs are scanned for imports and ``it()``/``test()`` names.  The resulting
``covers`` links are structural evidence ("this test imports this module"),
not proof that a line executed.
"""

from __future__ import annotations

import ast
import os
import posixpath
import re
from pathlib import Path

from ..text_encoding import read_text_file
from .model import TestCase
from .paths import is_noise_path, is_test_path

_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "dist",
    "build",
    "coverage",
    "__pycache__",
    ".codegraph",
    ".codeevolution",
    ".codehistory",
    ".pytest_cache",
    ".ruff_cache",
    ".run",
    ".remember",
    "data",
    "reference",
}
_MAX_FILE_BYTES = 2 * 1024 * 1024
_MAX_TEST_FILES = 4000
_MAX_COVERED = 8
_MAX_PATH_LINKS_PER_DIR = 3

_JS_TEST_RE = re.compile(r"\.(test|spec)\.(js|jsx|ts|tsx|mjs|cjs)$", re.IGNORECASE)
_JS_CASE_RE = re.compile(r"(?:^|\n)\s*(?:it|test)(?:\.\w+)?\s*\(\s*(['\"`])(.+?)\1", re.DOTALL)
_JS_IMPORT_RE = re.compile(r"""(?:from\s+|require\s*\(\s*|import\s*\(\s*)['"]([^'"]+)['"]""")
_SOURCE_SUFFIXES = {
    ".py",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".vue",
    ".mjs",
    ".cjs",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".kt",
}


def discover_tests(repo_root: str | Path) -> list[TestCase]:
    root = Path(repo_root).resolve()
    python_files: list[str] = []
    js_files: list[str] = []
    for relative in _iter_files(root):
        if _is_python_test(relative):
            python_files.append(relative)
        elif _is_js_test(relative):
            js_files.append(relative)
        if len(python_files) + len(js_files) >= _MAX_TEST_FILES:
            break

    directory_index = _directory_index(root)
    cases: list[TestCase] = []
    for relative in python_files:
        cases.extend(_python_cases(root, relative, directory_index))
    for relative in js_files:
        cases.extend(_js_cases(root, relative, directory_index))
    unique: dict[str, TestCase] = {}
    for case in cases:
        unique.setdefault(case.id, case)
    return sorted(unique.values(), key=lambda item: (item.path, item.line, item.name))


def _iter_files(root: Path):
    for current, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS and not name.startswith(".git")]
        for name in files:
            path = Path(current) / name
            try:
                if path.stat().st_size > _MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            yield path.relative_to(root).as_posix()


def _is_python_test(relative: str) -> bool:
    if not relative.endswith(".py"):
        return False
    name = posixpath.basename(relative)
    return name.startswith("test_") or name.endswith("_test.py")


def _is_js_test(relative: str) -> bool:
    if not _JS_TEST_RE.search(relative):
        return False
    return "/node_modules/" not in relative


def _kind(relative: str) -> str:
    lower = relative.lower()
    if lower.startswith("e2e/") or "/e2e/" in lower:
        return "e2e"
    if lower.startswith("web/tests/") or (lower.startswith("web/") and _JS_TEST_RE.search(lower)):
        return "ui"
    if "integration" in lower or "/api" in lower or lower.endswith("_api.py"):
        return "integration"
    return "unit"


def _directory_index(root: Path) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for current, dirs, _files in os.walk(root):
        dirs[:] = [name for name in dirs if name not in _SKIP_DIRS]
        relative = Path(current).relative_to(root).as_posix()
        if relative == ".":
            continue
        if relative.count("/") > 4:
            dirs[:] = []
            continue
        index.setdefault(posixpath.basename(relative).lower(), []).append(relative)
    return index


def _python_cases(
    root: Path, relative: str, directory_index: dict[str, list[str]]
) -> list[TestCase]:
    source = _read(root / relative)
    covered = _python_covered(root, relative, source, directory_index)
    names: list[tuple[str, int]] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
                "test"
            ):
                names.append((node.name, int(getattr(node, "lineno", 0) or 0)))
    return _cases_for(relative, names, covered)


def _js_cases(
    root: Path, relative: str, directory_index: dict[str, list[str]]
) -> list[TestCase]:
    source = _read(root / relative)
    covered = _js_covered(root, relative, source, directory_index)
    names: list[tuple[str, int]] = []
    for match in _JS_CASE_RE.finditer(source):
        line = source.count("\n", 0, match.start()) + 1
        names.append((match.group(2).strip(), line))
    return _cases_for(relative, names, covered)


def _cases_for(
    relative: str, names: list[tuple[str, int]], covered: list[tuple[str, float, str]]
) -> list[TestCase]:
    if not names:
        names = [(posixpath.basename(relative), 1)]
    cases: list[TestCase] = []
    seen: dict[str, int] = {}
    for name, line in names:
        key = name or posixpath.basename(relative)
        seen[key] = seen.get(key, 0) + 1
        suffix = f"#{seen[key]}" if seen[key] > 1 else ""
        cases.append(
            TestCase(
                id=f"{relative}::{key}{suffix}",
                path=relative,
                name=key,
                kind=_kind(relative),
                line=line,
                covered=list(covered),
            )
        )
    return cases


def _read(path: Path) -> str:
    try:
        return read_text_file(path)
    except OSError:
        return ""


def _python_covered(
    root: Path,
    relative: str,
    source: str,
    directory_index: dict[str, list[str]],
) -> list[tuple[str, float, str]]:
    modules: list[str] = []
    try:
        tree = ast.parse(source)
    except SyntaxError:
        tree = None
    if tree is not None:
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                base = node.module or ""
                for alias in node.names:
                    if alias.name != "*":
                        modules.append(f"{base}.{alias.name}" if base else alias.name)
                if base:
                    modules.append(base)
            elif isinstance(node, ast.Import):
                modules.extend(alias.name for alias in node.names)

    covered: dict[str, tuple[float, str]] = {}
    for module in modules:
        resolved = _resolve_python_module(root, module)
        if resolved and not is_test_path(resolved) and not is_noise_path(resolved):
            covered[resolved] = (0.8, "import")
    if len(covered) < 2:
        for path in _path_heuristic(root, relative, directory_index):
            covered.setdefault(path, (0.45, "path"))
    return _rank_covered(covered)


def _js_covered(
    root: Path,
    relative: str,
    source: str,
    directory_index: dict[str, list[str]],
) -> list[tuple[str, float, str]]:
    covered: dict[str, tuple[float, str]] = {}
    for spec in _JS_IMPORT_RE.findall(source):
        resolved = _resolve_js_module(root, relative, spec)
        if resolved and not is_test_path(resolved):
            covered[resolved] = (0.8, "import")
    if len(covered) < 2:
        for path in _path_heuristic(root, relative, directory_index):
            covered.setdefault(path, (0.45, "path"))
    return _rank_covered(covered)


def _rank_covered(covered: dict[str, tuple[float, str]]) -> list[tuple[str, float, str]]:
    ordered = sorted(covered.items(), key=lambda item: (-item[1][0], item[0]))
    return [(path, confidence, method) for path, (confidence, method) in ordered[:_MAX_COVERED]]


def _resolve_python_module(root: Path, module: str) -> str | None:
    module = (module or "").strip()
    if not module:
        return None
    relative = module.replace(".", "/")
    for candidate in (f"{relative}.py", f"{relative}/__init__.py"):
        if (root / candidate).is_file():
            return candidate
    return None


def _resolve_js_module(root: Path, relative: str, spec: str) -> str | None:
    spec = (spec or "").strip()
    if not spec:
        return None
    if spec.startswith("@/"):
        base = posixpath.join("web/src", spec[2:])
    elif spec.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(relative), spec))
    else:
        return None
    suffixes = ("", ".js", ".jsx", ".ts", ".tsx", ".vue", ".mjs", ".cjs")
    for suffix in suffixes:
        candidate = base + suffix
        if ".." in candidate:
            continue
        if (root / candidate).is_file():
            return candidate
    return None


def _path_heuristic(
    root: Path, relative: str, directory_index: dict[str, list[str]]
) -> list[str]:
    stem = posixpath.basename(relative).split(".")[0].lower()
    tokens = [
        token
        for token in re.split(r"[_\-.]+", stem)
        if token and token not in {"test", "tests", "spec", "e2e", "integration"}
    ]
    picked: list[str] = []
    for token in tokens:
        for directory in directory_index.get(token, []):
            if directory in {"tests", "test", "web", "docs"}:
                continue
            for candidate in _source_files_under(root, directory)[:_MAX_PATH_LINKS_PER_DIR]:
                if candidate not in picked:
                    picked.append(candidate)
    return picked[:4]


def _source_files_under(root: Path, directory: str) -> list[str]:
    base = root / directory
    if not base.is_dir():
        return []
    output: list[str] = []
    try:
        for child in sorted(base.iterdir()):
            if child.is_file() and child.suffix.lower() in _SOURCE_SUFFIXES:
                output.append(child.relative_to(root).as_posix())
            if len(output) >= _MAX_PATH_LINKS_PER_DIR:
                break
    except OSError:
        return []
    return output
