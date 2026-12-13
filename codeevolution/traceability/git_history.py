"""Read a repository's commit history without touching the working tree."""

from __future__ import annotations

import subprocess
from pathlib import Path

from ..text_encoding import decode_text_lines
from .model import Commit, FileChange

# ``\x1e`` starts a record and ``\x1f`` separates fields.  The body is the last
# field before the ``--name-status`` tail, so a multi-line message cannot be
# confused with file status lines.
_LOG_FORMAT = "%x1e%H%x1f%P%x1f%an%x1f%cI%x1f%s%x1f%b%x1f"


class TraceGitError(RuntimeError):
    """The repository could not be read as a git working tree."""


def _run(repo: str | Path, *args: str) -> tuple[int, bytes]:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
    )
    return result.returncode, result.stdout or result.stderr


def is_git_repo(repo: str | Path) -> bool:
    try:
        code, output = _run(repo, "rev-parse", "--is-inside-work-tree")
    except OSError:
        return False
    return code == 0 and decode_text_lines(output).strip() == "true"


def head_commit(repo: str | Path) -> str:
    code, output = _run(repo, "rev-parse", "HEAD")
    return decode_text_lines(output).strip() if code == 0 else ""


def current_branch(repo: str | Path) -> str:
    code, output = _run(repo, "rev-parse", "--abbrev-ref", "HEAD")
    return decode_text_lines(output).strip() if code == 0 else ""


def read_commits(repo: str | Path, *, include_merges: bool = False) -> list[Commit]:
    """Read commits oldest-first with their changed files.

    A single ``git log`` call answers the whole history; the parser relies on
    the record/field separators instead of one subprocess per commit.
    """
    args = ["log", "--reverse", f"--format={_LOG_FORMAT}", "--name-status", "-M"]
    if not include_merges:
        args.append("--no-merges")
    code, output = _run(repo, *args, "HEAD")
    if code != 0:
        message = decode_text_lines(output).strip()
        if "does not have any commits" in message or "unknown revision" in message:
            return []
        raise TraceGitError(message or "git log failed")

    commits: list[Commit] = []
    for chunk in decode_text_lines(output).split("\x1e")[1:]:
        parts = chunk.split("\x1f")
        if len(parts) < 7:
            continue
        sha = parts[0].strip()
        if not sha:
            continue
        commits.append(
            Commit(
                sha=sha,
                parents=parts[1].strip(),
                author=parts[2].strip(),
                committed_at=parts[3].strip(),
                subject=parts[4].strip(),
                body=parts[5].strip(),
                files=_parse_status_lines(parts[6]),
            )
        )
    return commits


def _parse_status_lines(tail: str) -> list[FileChange]:
    files: list[FileChange] = []
    for line in tail.splitlines():
        line = line.strip()
        if not line:
            continue
        columns = line.split("\t")
        if len(columns) < 2:
            continue
        status = columns[0].strip()[:1] or "M"
        if status in {"R", "C"} and len(columns) >= 3:
            files.append(FileChange(path=columns[2].strip(), change_type=status))
        else:
            files.append(FileChange(path=columns[1].strip(), change_type=status))
    return files
