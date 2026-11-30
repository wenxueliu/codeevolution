"""Persist backtest results into the ADR draft and the repository.

Two projections share one validated result:

* the ADR draft Markdown gets a delimited ``回测记录`` section (so the exported
  ADR carries the conclusion), and
* ``docs/adr/backtests/<name>.backtest.md`` gets a standalone, fuller report.

The draft section is written in place while the draft is unreviewed.  If a
previously reviewed draft changes, its review is invalidated (same rule as a
manual edit) but the backtest row itself is preserved.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .backtest_result import (
    REPORT_DIRNAME,
    confidence_percent,
    render_adr_section,
    render_report,
    upsert_adr_section,
)

REPORT_ENCODING = "utf-8-sig"
MAX_REPORT_NAME = 120


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", (value or "").lower()).strip("-")
    return (slug or "decision")[:MAX_REPORT_NAME]


def sync_draft_section(
    store: Any,
    draft: dict[str, Any],
    section: str,
    *,
    revision_note: str = "ADR 回测同步",
) -> dict[str, Any]:
    """Upsert the backtest section into the draft; never touches exported drafts."""
    if draft.get("exported_path"):
        return draft
    markdown = (draft.get("markdown") or "").rstrip("\n")
    updated_markdown = upsert_adr_section(markdown, section)
    if updated_markdown.strip() == markdown.strip():
        return draft
    draft_id = draft["id"]
    review_pending = (draft.get("review_status") or "pending") == "pending"
    if review_pending:
        updated = store.update_draft(
            draft_id,
            markdown=updated_markdown,
            edited_at=_now(),
        )
        return updated or draft

    # Content changed after a review: keep the old text as a revision and
    # require a fresh review, exactly like a manual edit.
    current_revision = int(draft.get("revision") or 1)
    existing = {
        int(item["revision"]) for item in store.list_revisions(draft_id, limit=500)
    }
    if current_revision not in existing:
        store.add_revision(
            draft_id,
            revision=current_revision,
            markdown=draft["markdown"],
            title=draft.get("title", ""),
            editor=draft.get("editor", ""),
            note="回测前版本",
        )
    new_revision = current_revision + 1
    store.add_revision(
        draft_id,
        revision=new_revision,
        markdown=updated_markdown,
        title=draft.get("title", ""),
        editor="codeevolution-backtest",
        note=revision_note,
    )
    return store.update_draft(
        draft_id,
        markdown=updated_markdown,
        revision=new_revision,
        status="proposed",
        review_status="pending",
        rating=None,
        review_comment="",
        reviewed_at=None,
        reviewer="",
        editor="codeevolution-backtest",
        edited_at=_now(),
    ) or draft


def report_directory(repo_root: Path, adr_directory: Path) -> Path:
    """``<adr dir>/backtests`` so reports live next to the ADR they describe."""
    directory = adr_directory / REPORT_DIRNAME
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def report_filename(draft: dict[str, Any]) -> str:
    """Stable pre-export name; export renames it to the allocated ADR number."""
    stem = Path(draft.get("exported_path") or "").stem if draft.get("exported_path") else ""
    if stem:
        return f"{stem}.backtest.md"
    return f"draft-{_slug(draft.get('slug') or draft.get('title') or 'decision')}.backtest.md"


def report_relative_path(repo_root: Path, directory: Path, draft: dict[str, Any]) -> str:
    """Repository-relative default report path under the ADR backtests dir."""
    return (directory / report_filename(draft)).relative_to(repo_root).as_posix()


def write_report(
    repo_root: Path,
    directory: Path,
    draft: dict[str, Any],
    result: dict[str, Any],
    *,
    run: dict[str, Any] | None = None,
    adr_path: str = "",
    report_path: str = "",
) -> str:
    """Write the standalone report and return its repository-relative path."""
    directory = report_directory(repo_root, directory)
    relative = report_path or report_relative_path(repo_root, directory, draft)
    target = (repo_root / relative).resolve()
    try:
        target.relative_to(directory.resolve())
    except ValueError:
        # Never escape the report directory, even for a stale stored path.
        relative = report_relative_path(repo_root, directory, draft)
        target = (repo_root / relative).resolve()
        try:
            target.relative_to(directory.resolve())
        except ValueError as error:
            raise ValueError("回测报告路径必须位于 docs/adr/backtests 内") from error
    text = render_report(result, draft=draft, run=run, adr_path=adr_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding=REPORT_ENCODING)
    return relative


def promote_report(
    repo_root: Path,
    directory: Path,
    draft: dict[str, Any],
    adr_target: Path,
    current_report: str = "",
) -> str:
    """Rename ``draft-<slug>.backtest.md`` to ``<adr stem>.backtest.md`` on export."""
    report_dir = report_directory(repo_root, directory)
    source_relative = current_report or report_relative_path(repo_root, report_dir, draft)
    source = (repo_root / source_relative).resolve()
    if not source.is_file():
        return current_report
    try:
        source.relative_to(report_dir.resolve())
    except ValueError:
        return current_report
    target = report_dir / f"{adr_target.stem}.backtest.md"
    if target.resolve() == source:
        return source.relative_to(repo_root).as_posix()
    target.write_bytes(source.read_bytes())
    source.unlink(missing_ok=True)
    return target.relative_to(repo_root).as_posix()


def remove_report(repo_root: Path, directory: Path, report_path: str) -> bool:
    """Delete a stale report inside the backtests directory (best effort)."""
    if not report_path:
        return False
    report_dir = report_directory(repo_root, directory).resolve()
    target = (repo_root / report_path).resolve()
    try:
        target.relative_to(report_dir)
    except ValueError:
        return False
    if target.is_file():
        target.unlink(missing_ok=True)
        return True
    return False


def section_for_result(
    result: dict[str, Any],
    *,
    run_id: str = "",
    mode: str = "agent",
    runner: str = "",
    created_at: str = "",
) -> str:
    return render_adr_section(
        result, run_id=run_id, mode=mode, runner=runner, created_at=created_at
    )


def summary_text(result: dict[str, Any]) -> str:
    return (
        f"{result.get('verdict', '')} · "
        f"{confidence_percent(result.get('confidence'))}%"
    )


__all__ = [
    "promote_report",
    "remove_report",
    "report_directory",
    "report_filename",
    "report_relative_path",
    "section_for_result",
    "summary_text",
    "sync_draft_section",
    "write_report",
]
