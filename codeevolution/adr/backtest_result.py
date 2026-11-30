"""Validation and Markdown rendering for ADR backtest results.

The agent writes one JSON document (``result.json``); this module is the only
place that decides whether it is acceptable.  Every evidence path is resolved
inside the repository, so a hallucinated or escaping path fails the run instead
of being stored as fact.

Two Markdown projections are produced from the validated result:

* a delimited section appended to the ADR draft (travels into ``docs/adr`` on
  export), and
* a standalone report written to ``docs/adr/backtests/``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..text_encoding import decode_text_bytes

RESULT_SCHEMA_VERSION = 2
BACKTEST_VERDICTS = ("consistent", "partial", "contradicted", "unverifiable")
VERDICT_LABELS = {
    "consistent": "一致",
    "partial": "部分一致",
    "contradicted": "与代码矛盾",
    "unverifiable": "无法验证",
}
CLAIM_STATUSES = ("supported", "contradicted", "unverified")
SECTION_START = "<!-- codeevolution:backtest:start -->"
SECTION_END = "<!-- codeevolution:backtest:end -->"
REPORT_DIRNAME = "backtests"
MAX_EVIDENCE = 50
MAX_REASONS = 50
MAX_FILE_BYTES = 5_000_000


class BacktestResultError(ValueError):
    """The agent result is not acceptable; the message is user-facing."""

    def __init__(self, message: str, field: str = ""):
        super().__init__(message)
        self.field = field


def _text(value: Any, *, limit: int = 2000) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        value = str(value)
    return value.strip()[:limit]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [
        text for text in (_text(item, limit=1000) for item in value[:50]) if text
    ]


def _inside_repo(repo_root: Path, relative: str) -> tuple[Path, str]:
    raw = _text(relative, limit=1000)
    if not raw:
        raise BacktestResultError("evidence.path is required", "evidence.path")
    candidate = (repo_root / raw).resolve()
    try:
        candidate.relative_to(repo_root.resolve())
    except ValueError as error:
        raise BacktestResultError(
            f"evidence.path 必须位于仓库内: {raw}", "evidence.path"
        ) from error
    if not candidate.is_file():
        raise BacktestResultError(f"evidence.path 在仓库中不存在: {raw}", "evidence.path")
    return candidate, candidate.relative_to(repo_root.resolve()).as_posix()


def _line_count(path: Path) -> int:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise BacktestResultError(
            f"证据文件过大，无法核验行号: {path.name}", "evidence.path"
        )
    try:
        content, _encoding = decode_text_bytes(path.read_bytes())
    except OSError as error:
        raise BacktestResultError(f"无法读取证据文件: {path.name}", "evidence.path") from error
    return max(1, len(content.splitlines()))


def _validate_location(repo_root: Path, item: Any, field: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise BacktestResultError(f"{field} 必须是对象", field)
    path, relative = _inside_repo(repo_root, item.get("path"))
    try:
        line = int(item.get("line"))
    except (TypeError, ValueError) as error:
        raise BacktestResultError(f"{field}.line 必须是正整数", f"{field}.line") from error
    end_line = item.get("end_line")
    if end_line in (None, ""):
        end_line = None
    else:
        try:
            end_line = int(end_line)
        except (TypeError, ValueError) as error:
            raise BacktestResultError(
                f"{field}.end_line 必须是正整数", f"{field}.end_line"
            ) from error
    total = _line_count(path)
    if line < 1 or line > total:
        raise BacktestResultError(
            f"{field}.line 超出文件范围（{relative} 共 {total} 行）", f"{field}.line"
        )
    if end_line is not None and (end_line < line or end_line > total):
        raise BacktestResultError(
            f"{field}.end_line 超出文件范围（{relative} 共 {total} 行）",
            f"{field}.end_line",
        )
    note = _text(item.get("note"), limit=500)
    if not note:
        raise BacktestResultError(f"{field}.note 不能为空", f"{field}.note")
    result = {"path": relative, "line": line, "note": note}
    if end_line is not None:
        result["end_line"] = end_line
    excerpt = _text(item.get("excerpt"), limit=2000)
    if excerpt:
        result["excerpt"] = excerpt
    return result


def validate_backtest_result(payload: Any, repo_root: Path) -> dict[str, Any]:
    """Normalise an agent result or raise :class:`BacktestResultError`."""
    if not isinstance(payload, dict):
        raise BacktestResultError("result.json 必须是 JSON 对象")
    version = payload.get("schema_version")
    if version != RESULT_SCHEMA_VERSION:
        raise BacktestResultError(
            f"result.json 的 schema_version 必须为 {RESULT_SCHEMA_VERSION}",
            "schema_version",
        )
    verdict = _text(payload.get("verdict"), limit=40)
    if verdict not in BACKTEST_VERDICTS:
        raise BacktestResultError(
            "verdict 必须是 consistent/partial/contradicted/unverifiable", "verdict"
        )
    raw_confidence = payload.get("confidence")
    try:
        confidence = float(raw_confidence)
    except (TypeError, ValueError) as error:
        raise BacktestResultError("confidence 必须是 0-1 的小数", "confidence") from error
    if not 0.0 <= confidence <= 1.0:
        raise BacktestResultError("confidence 必须在 0-1 之间", "confidence")
    summary = _text(payload.get("summary"), limit=4000)
    if not summary:
        raise BacktestResultError("summary 不能为空", "summary")

    raw_reasons = payload.get("reasons")
    if not isinstance(raw_reasons, list) or not raw_reasons:
        raise BacktestResultError("reasons 至少需要一条", "reasons")
    reasons = [
        reason for reason in (_text(item, limit=2000) for item in raw_reasons[:MAX_REASONS]) if reason
    ]
    if not reasons:
        raise BacktestResultError("reasons 至少需要一条", "reasons")

    raw_evidence = payload.get("evidence") or []
    if not isinstance(raw_evidence, list):
        raise BacktestResultError("evidence 必须是数组", "evidence")
    evidence: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()
    for index, item in enumerate(raw_evidence[:MAX_EVIDENCE]):
        location = _validate_location(repo_root, item, f"evidence[{index}]")
        key = (location["path"], location["line"], location["note"])
        if key in seen:
            continue
        seen.add(key)
        evidence.append(location)
    if verdict != "unverifiable" and not evidence:
        raise BacktestResultError(
            "verdict 为 consistent/partial/contradicted 时至少需要一条可核验证据",
            "evidence",
        )

    raw_claims = payload.get("claims") or []
    if not isinstance(raw_claims, list):
        raise BacktestResultError("claims 必须是数组", "claims")
    claims: list[dict[str, Any]] = []
    for index, item in enumerate(raw_claims[:50]):
        if not isinstance(item, dict):
            raise BacktestResultError(f"claims[{index}] 必须是对象", f"claims[{index}]")
        claim = _text(item.get("claim"), limit=1000)
        if not claim:
            raise BacktestResultError(f"claims[{index}].claim 不能为空", f"claims[{index}].claim")
        status = _text(item.get("status"), limit=40) or "unverified"
        if status not in CLAIM_STATUSES:
            raise BacktestResultError(
                f"claims[{index}].status 必须是 supported/contradicted/unverified",
                f"claims[{index}].status",
            )
        refs = item.get("evidence") or []
        indexes: list[int] = []
        if isinstance(refs, list):
            for ref in refs[:MAX_EVIDENCE]:
                try:
                    ref_index = int(ref)
                except (TypeError, ValueError):
                    continue
                if 0 <= ref_index < len(evidence):
                    indexes.append(ref_index)
        claims.append({"claim": claim, "status": status, "evidence": indexes})

    raw_contradictions = payload.get("contradictions") or []
    if not isinstance(raw_contradictions, list):
        raise BacktestResultError("contradictions 必须是数组", "contradictions")
    contradictions = [
        _validate_location(repo_root, item, f"contradictions[{index}]")
        for index, item in enumerate(raw_contradictions[:MAX_EVIDENCE])
    ]
    if verdict == "contradicted" and not contradictions:
        raise BacktestResultError(
            "verdict 为 contradicted 时至少需要一条 contradictions 证据",
            "contradictions",
        )

    checked = _string_list(payload.get("checked"))
    limitations = _string_list(payload.get("limitations"))

    agent = payload.get("agent") if isinstance(payload.get("agent"), dict) else {}
    normalized_agent = {
        "runner": _text(agent.get("runner"), limit=40),
        "model": _text(agent.get("model"), limit=200),
        "tool_calls": int(agent.get("tool_calls") or 0) if str(agent.get("tool_calls") or 0).isdigit() else 0,
        "duration_ms": int(agent.get("duration_ms") or 0) if str(agent.get("duration_ms") or 0).isdigit() else 0,
    }
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "verdict": verdict,
        "confidence": confidence,
        "summary": summary,
        "reasons": reasons,
        "evidence": evidence,
        "claims": claims,
        "contradictions": contradictions,
        "recommendation": _text(payload.get("recommendation"), limit=1000),
        "checked": checked,
        "limitations": limitations,
        "agent": normalized_agent,
    }


def verdict_label(verdict: str) -> str:
    return VERDICT_LABELS.get(verdict, verdict or "-")


def confidence_percent(confidence: Any) -> int:
    try:
        value = float(confidence)
    except (TypeError, ValueError):
        return 0
    return max(0, min(100, round(value * 100)))


def _evidence_table(evidence: list[dict[str, Any]], *, excerpt: bool = False) -> list[str]:
    if not evidence:
        return ["_无_"]
    lines = ["| 文件 | 行 | 说明 |", "| --- | --- | --- |"]
    for item in evidence:
        line = str(item.get("line", ""))
        if item.get("end_line"):
            line = f'{line}–{item["end_line"]}'
        note = str(item.get("note", "")).replace("|", "\\|").replace("\n", " ")
        lines.append(f'| `{item.get("path", "")}` | {line} | {note} |')
        if excerpt and item.get("excerpt"):
            quoted = str(item["excerpt"]).replace("\n", " ").strip()[:300]
            lines.append(f"|  |  | _{quoted.replace('|', '\\|')}_ |")
    return lines


def render_adr_section(
    result: dict[str, Any],
    *,
    run_id: str = "",
    mode: str = "agent",
    runner: str = "",
    created_at: str = "",
) -> str:
    """Delimited section appended to the ADR Markdown."""
    lines = [
        SECTION_START,
        "## 回测记录",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 结论 | {verdict_label(result['verdict'])}（{result['verdict']}） |",
        f"| 置信度 | {confidence_percent(result.get('confidence'))}% |",
        f"| 执行方式 | {mode}{f' · {runner}' if runner else ''} |",
    ]
    if created_at:
        lines.append(f"| 回测时间 | {created_at} |")
    if run_id:
        lines.append(f"| 运行 | `{run_id}` |")
    lines.extend(["", f"**摘要**：{result.get('summary', '')}"])
    if result.get("claims"):
        lines.extend(["", "**核验声明**："])
        for claim in result["claims"]:
            status = {"supported": "已支持", "contradicted": "矛盾", "unverified": "未验证"}.get(
                claim["status"], claim["status"]
            )
            lines.append(f"- [{status}] {claim['claim']}")
    if result.get("contradictions"):
        lines.extend(["", "**矛盾证据**："])
        for item in result["contradictions"]:
            lines.append(f'- `{item["path"]}:{item["line"]}` {item["note"]}')
    lines.extend(["", "**证据**：", ""])
    lines.extend(_evidence_table(result.get("evidence") or []))
    if result.get("reasons"):
        lines.extend(["", "**理由**："])
        lines.extend(f"- {reason}" for reason in result["reasons"])
    if result.get("recommendation"):
        lines.extend(["", f"**建议**：{result['recommendation']}"])
    if result.get("limitations"):
        lines.extend(["", "**局限**："])
        lines.extend(f"- {item}" for item in result["limitations"])
    lines.append(SECTION_END)
    return "\n".join(lines)


def upsert_adr_section(markdown: str, section: str) -> str:
    """Replace the delimited backtest block, or append it once."""
    text = (markdown or "").rstrip("\n")
    start = text.find(SECTION_START)
    end = text.find(SECTION_END)
    if start >= 0 and end > start:
        before = text[:start].rstrip("\n")
        after = text[end + len(SECTION_END):].strip("\n")
        parts = [before, section]
        if after:
            parts.append(after)
        return "\n\n".join(part for part in parts if part) + "\n"
    return f"{text}\n\n{section}\n" if text else f"{section}\n"


def render_report(
    result: dict[str, Any],
    *,
    draft: dict[str, Any],
    run: dict[str, Any] | None = None,
    adr_path: str = "",
) -> str:
    """Standalone Markdown report for ``docs/adr/backtests``."""
    run = run or {}
    title = draft.get("title") or draft.get("slug") or draft.get("id") or "ADR"
    lines = [
        f"# {title} · 回测报告",
        "",
        f'- 草稿：`{draft.get("id", "")}`',
        f'- 来源：`{draft.get("source_kind", "")}:{draft.get("source_ref", "")}`',
        f'- 结论：**{verdict_label(result["verdict"])}**（`{result["verdict"]}`）· 置信度 {confidence_percent(result.get("confidence"))}%',
    ]
    if adr_path:
        lines.append(f"- ADR 文件：`{adr_path}`")
    if run.get("id"):
        lines.append(f'- 运行：`{run["id"]}` · {run.get("mode", "agent")} · {run.get("runner", "")}')
    lines.extend(["", "## 摘要", "", result.get("summary", "")])
    if result.get("claims"):
        lines.extend(["", "## 核验声明", ""])
        for claim in result["claims"]:
            status = {"supported": "✅ 已支持", "contradicted": "❌ 矛盾", "unverified": "❔ 未验证"}.get(
                claim["status"], claim["status"]
            )
            lines.append(f"- {status}：{claim['claim']}")
    lines.extend(["", "## 证据", ""])
    lines.extend(_evidence_table(result.get("evidence") or [], excerpt=True))
    if result.get("contradictions"):
        lines.extend(["", "## 矛盾证据", ""])
        for item in result["contradictions"]:
            lines.append(f'- `{item["path"]}:{item["line"]}` {item["note"]}')
            if item.get("excerpt"):
                lines.append(f"  > {item['excerpt'][:300]}")
    if result.get("reasons"):
        lines.extend(["", "## 理由", ""])
        lines.extend(f"- {reason}" for reason in result["reasons"])
    if result.get("recommendation"):
        lines.extend(["", "## 建议", "", result["recommendation"]])
    if result.get("checked"):
        lines.extend(["", "## 已核验", ""])
        lines.extend(f"- {item}" for item in result["checked"])
    if result.get("limitations"):
        lines.extend(["", "## 局限", ""])
        lines.extend(f"- {item}" for item in result["limitations"])
    if run.get("created_at"):
        lines.extend(["", f"_生成时间：{run.get('created_at')}_"])
    return "\n".join(lines).rstrip("\n") + "\n"


__all__ = [
    "BACKTEST_VERDICTS",
    "BacktestResultError",
    "REPORT_DIRNAME",
    "RESULT_SCHEMA_VERSION",
    "SECTION_END",
    "SECTION_START",
    "confidence_percent",
    "render_adr_section",
    "render_report",
    "upsert_adr_section",
    "validate_backtest_result",
    "verdict_label",
]
