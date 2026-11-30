"""Read-only repository tools exposed to the ADR backtest agent.

Every query resolves paths inside one repository root.  The tools are
deliberately narrow and capped so an agent can inspect code cheaply without
being able to read outside the checkout or dump unbounded output.
"""

from __future__ import annotations

import dataclasses
import fnmatch
import re
import subprocess
from pathlib import Path
from typing import Any

from ..text_encoding import decode_text_bytes, decode_text_lines

MAX_FILE_BYTES = 1_000_000
MAX_READ_LINES = 2000
MAX_READ_CHARS = 200_000
MAX_SEARCH_FILES = 5000
MAX_SEARCH_MATCHES = 50
MAX_GIT_CHARS = 60_000
MAX_GRAPH_RESULTS = 30


class AgentToolError(RuntimeError):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def _resolve(repo_root: Path, relative: str) -> tuple[Path, str]:
    raw = str(relative or "").strip()
    if not raw:
        raise AgentToolError("path is required")
    candidate = (repo_root / raw).resolve()
    try:
        candidate.relative_to(repo_root.resolve())
    except ValueError as error:
        raise AgentToolError("path must stay inside the repository", 3) from error
    if candidate.is_dir():
        raise AgentToolError("path is a directory; use search or list", 3)
    if not candidate.is_file():
        raise AgentToolError(f"file not found: {raw}", 2)
    return candidate, candidate.relative_to(repo_root.resolve()).as_posix()


def _is_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def _jsonable(value: Any) -> Any:
    if dataclasses.is_dataclass(value):
        return {key: _jsonable(item) for key, item in dataclasses.asdict(value).items()}
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def read_file(
    repo_root: Path,
    path: str,
    *,
    start: int = 1,
    end: int = 0,
) -> dict[str, Any]:
    target, relative = _resolve(repo_root, path)
    if target.stat().st_size > MAX_FILE_BYTES:
        raise AgentToolError("file is too large to inspect", 3)
    data = target.read_bytes()
    if _is_binary(data):
        raise AgentToolError("file is binary", 3)
    content = decode_text_bytes(data)[0]
    lines = content.splitlines()
    total = len(lines)
    first = max(1, int(start or 1))
    last = int(end or 0)
    if last <= 0:
        last = min(total, first + 200)
    last = min(max(first, last), first + MAX_READ_LINES - 1, total)
    rendered = "\n".join(
        f"{number:>6} | {lines[number - 1]}" for number in range(first, last + 1)
    )
    return {
        "path": relative,
        "total_lines": total,
        "start": first,
        "end": last,
        "content": rendered[:MAX_READ_CHARS],
        "truncated": rendered[:MAX_READ_CHARS] != rendered,
    }


def tracked_files(repo_root: Path, *, limit: int = MAX_SEARCH_FILES) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z"],
            capture_output=True,
        )
    except OSError:
        result = None
    if result is not None and result.returncode == 0:
        raw = result.stdout.decode("utf-8", errors="replace")
        files = [item for item in raw.split("\x00") if item]
    else:
        files = []
        for path in repo_root.rglob("*"):
            if ".git" in path.parts or not path.is_file():
                continue
            files.append(path.relative_to(repo_root).as_posix())
            if len(files) >= limit:
                break
    return files[: max(1, int(limit))]


def search(
    repo_root: Path,
    query: str,
    *,
    glob: str = "",
    max_matches: int = MAX_SEARCH_MATCHES,
    regex: bool = False,
    case_sensitive: bool = False,
) -> dict[str, Any]:
    needle = str(query or "")
    if not needle:
        raise AgentToolError("query is required")
    if regex:
        flags = 0 if case_sensitive else re.IGNORECASE
        try:
            pattern = re.compile(needle, flags)
        except re.error as error:
            raise AgentToolError(f"invalid regex: {error}") from error
    else:
        pattern = None
        target = needle if case_sensitive else needle.lower()
    glob_pattern = (glob or "").strip()
    matches: list[dict[str, Any]] = []
    scanned = 0
    for relative in tracked_files(repo_root):
        if glob_pattern and not fnmatch.fnmatch(relative, glob_pattern):
            continue
        path = repo_root / relative
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if _is_binary(data):
            continue
        scanned += 1
        content = decode_text_bytes(data)[0]
        for number, line in enumerate(content.splitlines(), start=1):
            hit = bool(pattern.search(line)) if pattern is not None else (
                (needle in line) if case_sensitive else (target in line.lower())
            )
            if not hit:
                continue
            matches.append({"path": relative, "line": number, "text": line.strip()[:500]})
            if len(matches) >= max(1, int(max_matches)):
                return {"matches": matches, "scanned_files": scanned, "truncated": True}
    return {"matches": matches, "scanned_files": scanned, "truncated": False}


def _git(repo_root: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), *args],
            capture_output=True,
        )
    except OSError as error:
        raise AgentToolError(f"git is unavailable: {error}", 3) from error
    if result.returncode != 0:
        message = decode_text_lines(result.stderr or b"").strip()
        raise AgentToolError(message or f"git {' '.join(args)} failed", 2)
    return decode_text_lines(result.stdout)


def git_query(
    repo_root: Path,
    action: str,
    *,
    ref: str = "HEAD",
    path: str = "",
    limit: int = 20,
    start: int = 1,
    end: int = 40,
) -> dict[str, Any]:
    action = (action or "log").strip()
    if action == "log":
        args = ["log", f"-n{max(1, min(int(limit), 100))}", "--format=%H%x1f%an%x1f%aI%x1f%s"]
        if path:
            args.extend(["--", str(path)])
        output = _git(repo_root, *args)
        commits = []
        for line in output.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 4:
                commits.append(
                    {"sha": parts[0], "author": parts[1], "committed_at": parts[2], "subject": parts[3]}
                )
        return {"commits": commits, "truncated": len(output) >= MAX_GIT_CHARS}
    if action == "show":
        output = _git(
            repo_root, "show", "--patch", "--stat", "--format=%H%n%an%n%aI%n%s", ref
        )
        return {"ref": ref, "output": output[:MAX_GIT_CHARS], "truncated": len(output) > MAX_GIT_CHARS}
    if action == "diff":
        base = f"{ref}^"
        output = _git(repo_root, "diff", "--unified=3", base, ref, *(["--", path] if path else []))
        return {"ref": ref, "output": output[:MAX_GIT_CHARS], "truncated": len(output) > MAX_GIT_CHARS}
    if action == "blame":
        if not path:
            raise AgentToolError("blame requires --path")
        output = _git(
            repo_root,
            "blame",
            "-L",
            f"{max(1, int(start))},{max(int(start), int(end))}",
            "--",
            str(path),
        )
        return {"path": path, "output": output[:MAX_GIT_CHARS], "truncated": len(output) > MAX_GIT_CHARS}
    raise AgentToolError("action must be log/show/diff/blame")


def _graph_reader(repo_root: Path):
    db_path = repo_root / ".codegraph" / "codegraph.db"
    if not db_path.is_file():
        return None
    from ..codegraph_reader import CodeGraphReader

    return CodeGraphReader(str(db_path))


def _fn_summary(function: Any) -> dict[str, Any]:
    data = _jsonable(function)
    return {
        "node_id": data.get("node_id"),
        "name": data.get("name"),
        "qualified_name": data.get("qualified_name"),
        "path": data.get("file_path"),
        "start_line": data.get("start_line"),
        "end_line": data.get("end_line"),
        "kind": data.get("kind"),
        "signature": data.get("signature"),
    }


def graph_query(
    repo_root: Path,
    action: str,
    *,
    value: str = "",
    limit: int = MAX_GRAPH_RESULTS,
) -> dict[str, Any]:
    action = (action or "symbol").strip()
    reader = _graph_reader(repo_root)
    if reader is None:
        return {
            "available": False,
            "reason": "该仓库没有 .codegraph/codegraph.db；请先运行 codegraph init",
        }
    try:
        if action == "symbol":
            symbol = str(value or "").strip()
            if not symbol:
                raise AgentToolError("symbol requires a name")
            match = reader.get_function_by_qname(symbol)
            if match is not None:
                return {"available": True, "functions": [_fn_summary(match)]}
            needle = symbol.lower()
            found = [
                _fn_summary(function)
                for function in reader.get_all_functions()
                if needle in (function.qualified_name or "").lower()
            ][: max(1, int(limit))]
            return {"available": True, "functions": found, "match": "substring"}
        if action in ("callers", "callees"):
            symbol = str(value or "").strip()
            if not symbol:
                raise AgentToolError(f"{action} requires a node id or qualified name")
            function = reader.get_function_by_qname(symbol) or reader.get_function_by_id(symbol)
            if function is None:
                return {"available": True, "edges": [], "reason": "symbol not found"}
            edges = (
                reader.get_callers(function.node_id)
                if action == "callers"
                else reader.get_callees(function.node_id)
            )
            return {
                "available": True,
                "symbol": _fn_summary(function),
                "edges": [_jsonable(edge) for edge in edges[: max(1, int(limit))]],
            }
        if action == "file":
            file_path = str(value or "").strip()
            if not file_path:
                raise AgentToolError("file requires a path")
            functions = reader.get_functions_in_file(file_path)
            if not functions:
                # Some graphs store repo-relative paths with a leading slash.
                functions = reader.get_functions_in_file("/" + file_path.lstrip("/"))
            return {"available": True, "functions": [_fn_summary(item) for item in functions]}
        raise AgentToolError("action must be symbol/callers/callees/file")
    finally:
        reader.close()


__all__ = [
    "AgentToolError",
    "MAX_SEARCH_MATCHES",
    "git_query",
    "graph_query",
    "read_file",
    "search",
    "tracked_files",
]
