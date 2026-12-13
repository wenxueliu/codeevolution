"""Render a traceability graph as a Markdown report."""

from __future__ import annotations

from typing import Any


def render_markdown(graph: dict[str, Any]) -> str:
    repo = graph.get("repo") or {}
    summary = graph.get("summary") or {}
    lines = [
        f"# 提交追溯图 — {repo.get('path', '')}",
        "",
        f"- HEAD: `{repo.get('head', '')}`（{repo.get('branch', '')}）",
        f"- 构建时间: {repo.get('built_at', '')}",
        f"- 提交 {summary.get('commits', 0)} / 需求 {summary.get('requirements', 0)} / "
        f"问题 {summary.get('issues', 0)} / 用例 {summary.get('tests', 0)} / "
        f"关系 {summary.get('relations', 0)}",
        "",
        "> 需求与问题由提交聚类推断，不是外部需求库；用例关系来自静态 import 与路径匹配，"
        "均应在工作台中人工复核。",
        "",
        "## 需求",
        "",
        "| ID | 标题 | 范围 | 提交 | 代码文件 | 用例 | 置信度 |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for item in graph.get("requirements", []):
        lines.append(
            f"| {item['id']} | {_escape(item['title'])} | {item.get('scope', '')} | "
            f"{item.get('commit_count', 0)} | {item.get('file_count', 0)} | "
            f"{len(item.get('test_ids', []))} | {_percent(item.get('confidence'))} |"
        )
    lines.extend(
        [
            "",
            "## 问题",
            "",
            "| ID | 标题 | 范围 | 提交 | 代码文件 | 关联需求 | 用例 | 置信度 |",
            "|---|---|---|---:|---:|---|---:|---:|",
        ]
    )
    for item in graph.get("issues", []):
        lines.append(
            f"| {item['id']} | {_escape(item['title'])} | {item.get('scope', '')} | "
            f"{item.get('commit_count', 0)} | {item.get('file_count', 0)} | "
            f"{', '.join(item.get('requirement_ids', []))} | "
            f"{len(item.get('test_ids', []))} | {_percent(item.get('confidence'))} |"
        )
    lines.extend(["", "## 提交 → 需求 / 问题", ""])
    for item in graph.get("commits", []):
        if not item.get("requirement_ids") and not item.get("issue_ids"):
            continue
        links = ", ".join(
            [f"需求 {value}" for value in item.get("requirement_ids", [])]
            + [f"问题 {value}" for value in item.get("issue_ids", [])]
        )
        lines.append(f"- `{item['short_sha']}` {_escape(item['subject'])} → {links}")
    lines.extend(["", "## 代码文件 → 用例（前 50 条）", ""])
    count = 0
    for item in graph.get("tests", []):
        for covered in item.get("covered", []):
            lines.append(f"- `{covered['path']}` ← {_escape(item['name'])}（{item['path']}）")
            count += 1
            if count >= 50:
                break
        if count >= 50:
            break
    lines.append("")
    return "\n".join(lines)


def _escape(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _percent(value: Any) -> str:
    try:
        return f"{round(float(value) * 100)}%"
    except (TypeError, ValueError):
        return "-"
