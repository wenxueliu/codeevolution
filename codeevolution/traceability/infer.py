"""Infer requirement and issue clusters from commit history.

There is no external tracker in this build, so "requirement" and "issue" are
constructed from commit evidence:

* a requirement is a run of ``feat`` commits sharing a scope, close in time or
  similar in wording;
* an issue is the same for ``fix`` commits.

The result is explicitly an inference: each node carries a confidence and the
clustering rule in its evidence, and the UI labels it as such.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime

from .model import Cluster, Commit, Relation
from .paths import id_slug, strip_prefix

_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_STOPWORDS = {
    "the",
    "a",
    "an",
    "to",
    "of",
    "and",
    "for",
    "in",
    "on",
    "with",
    "from",
    "by",
    "add",
    "support",
    "implement",
    "update",
    "make",
    "use",
    "feat",
    "fix",
}

REQUIREMENT_GAP_DAYS = 45.0
REQUIREMENT_SAME_STREAM_DAYS = 7.0
REQUIREMENT_SIMILARITY = 0.12

ISSUE_GAP_DAYS = 21.0
ISSUE_SAME_STREAM_DAYS = 3.0
ISSUE_SIMILARITY = 0.2


def _tokens(text: str) -> set[str]:
    cleaned = strip_prefix(text).lower()
    words = {word for word in _WORD_RE.findall(cleaned) if word not in _STOPWORDS}
    cjk = "".join(_CJK_RE.findall(cleaned))
    bigrams = {cjk[index : index + 2] for index in range(len(cjk) - 1)}
    return words | bigrams


def similarity(left: str, right: str) -> float:
    first, second = _tokens(left), _tokens(right)
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def cluster_commits(
    commits: list[Commit],
    *,
    gap_days: float,
    same_stream_days: float,
    similarity_threshold: float,
    core_gap_days: float | None = None,
    core_same_stream_days: float | None = None,
    core_similarity: float | None = None,
    max_cluster_size: int = 20,
    core_max_cluster_size: int = 12,
) -> list[Cluster]:
    """Group commits by scope, splitting on long gaps or topic drift.

    ``core`` is a catch-all for commits that only touch shared plumbing, so it
    gets a tighter window and a smaller size cap; otherwise unrelated features
    collapse into one giant requirement.
    """
    by_scope: dict[str, list[Commit]] = defaultdict(list)
    for commit in sorted(commits, key=lambda item: item.when):
        by_scope[commit.scope].append(commit)

    clusters: list[Cluster] = []
    for scope, items in by_scope.items():
        effective_gap = gap_days
        effective_stream = same_stream_days
        effective_similarity = similarity_threshold
        effective_size = max_cluster_size
        if scope == "core":
            effective_gap = core_gap_days if core_gap_days is not None else gap_days
            effective_stream = (
                core_same_stream_days if core_same_stream_days is not None else same_stream_days
            )
            effective_similarity = (
                core_similarity if core_similarity is not None else similarity_threshold
            )
            effective_size = core_max_cluster_size
        current: list[Commit] = [items[0]]
        for commit in items[1:]:
            gap = _days_between(current[-1].when, commit.when)
            is_close = gap <= effective_stream
            is_similar = (
                similarity(current[-1].subject, commit.subject) >= effective_similarity
            )
            if gap <= effective_gap and (is_close or is_similar) and len(current) < effective_size:
                current.append(commit)
            else:
                clusters.append(Cluster(scope=scope, commits=current))
                current = [commit]
        clusters.append(Cluster(scope=scope, commits=current))
    clusters.sort(key=lambda cluster: cluster.first.when)
    return clusters


def _days_between(start: datetime, end: datetime) -> float:
    return max(0.0, (end - start).total_seconds() / 86400.0)


def _title(cluster: Cluster) -> str:
    title = re.sub(r"\s+", " ", strip_prefix(cluster.first.subject)).strip()
    if not title:
        title = cluster.first.subject.strip() or cluster.first.short_sha
    return title[:110]


def build_requirements(commits: list[Commit]) -> list[dict]:
    candidates = [
        commit
        for commit in commits
        if commit.change_type == "feature"
        and any(not item.is_noise and not item.is_test for item in commit.files)
    ]
    clusters = cluster_commits(
        candidates,
        gap_days=REQUIREMENT_GAP_DAYS,
        same_stream_days=REQUIREMENT_SAME_STREAM_DAYS,
        similarity_threshold=REQUIREMENT_SIMILARITY,
        core_gap_days=10.0,
        core_same_stream_days=2.0,
        core_similarity=0.22,
    )
    counters: dict[str, int] = defaultdict(int)
    requirements: list[dict] = []
    for cluster in clusters:
        counters[cluster.scope] += 1
        identifier = f"REQ-{id_slug(cluster.scope)}-{counters[cluster.scope]:02d}"
        confidence = 0.55
        if cluster.scope != "core":
            confidence += 0.08
        confidence += min(0.12, 0.03 * max(0, len(cluster.commits) - 1))
        requirements.append(
            {
                "id": identifier,
                "title": _title(cluster),
                "scope": cluster.scope,
                "confidence": round(min(confidence, 0.9), 3),
                "commit_ids": [commit.sha for commit in cluster.commits],
                "files": cluster.files,
                "code_files": cluster.code_files,
                "method": "commit_cluster",
                "evidence": {
                    "rule": "feat commits sharing scope and time/topic proximity",
                    "scope": cluster.scope,
                    "first_commit": cluster.first.short_sha,
                    "last_commit": cluster.last.short_sha,
                    "commit_count": len(cluster.commits),
                },
            }
        )
    return requirements


def build_issues(commits: list[Commit]) -> list[dict]:
    candidates = [commit for commit in commits if commit.change_type == "fix"]
    clusters = cluster_commits(
        candidates,
        gap_days=ISSUE_GAP_DAYS,
        same_stream_days=ISSUE_SAME_STREAM_DAYS,
        similarity_threshold=ISSUE_SIMILARITY,
        core_gap_days=7.0,
        core_same_stream_days=2.0,
        core_similarity=0.25,
    )
    counters: dict[str, int] = defaultdict(int)
    issues: list[dict] = []
    for cluster in clusters:
        counters[cluster.scope] += 1
        identifier = f"ISS-{id_slug(cluster.scope)}-{counters[cluster.scope]:02d}"
        confidence = 0.62 + min(0.2, 0.04 * max(0, len(cluster.commits) - 1))
        issues.append(
            {
                "id": identifier,
                "title": _title(cluster),
                "problem": _title(cluster),
                "scope": cluster.scope,
                "confidence": round(min(confidence, 0.9), 3),
                "commit_ids": [commit.sha for commit in cluster.commits],
                "files": cluster.files,
                "code_files": cluster.code_files,
                "method": "commit_cluster",
                "evidence": {
                    "rule": "fix commits sharing scope and time/topic proximity",
                    "scope": cluster.scope,
                    "first_commit": cluster.first.short_sha,
                    "last_commit": cluster.last.short_sha,
                    "commit_count": len(cluster.commits),
                },
            }
        )
    return issues


def link_issues_to_requirements(
    issues: list[dict], requirements: list[dict]
) -> list[Relation]:
    """Attach each issue to the requirement(s) it most plausibly regresses."""
    relations: list[Relation] = []
    for issue in issues:
        issue_files = set(issue.get("code_files") or [])
        scored: list[tuple[float, dict, set[str], float]] = []
        for requirement in requirements:
            requirement_files = set(requirement.get("code_files") or [])
            overlap = issue_files & requirement_files
            if overlap:
                jaccard = len(overlap) / len(issue_files | requirement_files)
                score = 0.35 + 0.5 * jaccard
                if issue["scope"] == requirement["scope"]:
                    score += 0.15
                if len(overlap) >= 2:
                    score += 0.05
                scored.append((min(score, 0.92), requirement, overlap, jaccard))
            elif issue["scope"] == requirement["scope"] and issue["scope"] != "core":
                scored.append((0.4, requirement, set(), 0.0))
        for score, requirement, overlap, jaccard in sorted(
            scored, key=lambda item: (-item[0], item[1]["id"])
        )[:2]:
            relations.append(
                Relation(
                    src_type="issue",
                    src_id=issue["id"],
                    dst_type="requirement",
                    dst_id=requirement["id"],
                    predicate="affects",
                    confidence=round(score, 3),
                    method="scope_file_overlap",
                    evidence={
                        "issue_scope": issue["scope"],
                        "requirement_scope": requirement["scope"],
                        "shared_files": sorted(overlap)[:8],
                        "jaccard": round(jaccard, 3),
                    },
                )
            )
    return relations
