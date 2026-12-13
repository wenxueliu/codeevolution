"""Build the commit -> requirement/issue -> file/test traceability graph."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .classify import classify
from .git_history import (
    current_branch,
    head_commit,
    is_git_repo,
    read_commits,
)
from .infer import build_issues, build_requirements, link_issues_to_requirements
from .model import Relation, TestCase, TraceGraph
from .paths import is_noise_path, is_test_path
from .tests_scan import discover_tests

MAX_REQUIREMENT_TESTS = 10
MAX_ISSUE_TESTS = 8
MAX_COMMIT_TEST_LINKS = 5


def repo_id_for(path: str | Path) -> str:
    digest = hashlib.sha1(str(Path(path).resolve()).encode("utf-8")).hexdigest()
    return digest[:16]


def build_graph(repo_path: str | Path) -> TraceGraph:
    root = Path(repo_path).resolve()
    if not root.is_dir():
        raise ValueError(f"repository path does not exist: {root}")
    if not is_git_repo(root):
        raise ValueError(f"not a git repository: {root}")

    commits = [classify(commit) for commit in read_commits(root)]
    tests = discover_tests(root)
    requirements = build_requirements(commits)
    issues = build_issues(commits)

    relations: list[Relation] = []
    seen: dict[tuple[str, str, str, str, str], int] = {}

    def add(relation: Relation) -> None:
        position = seen.get(relation.key)
        if position is None:
            seen[relation.key] = len(relations)
            relations.append(relation)
        elif relation.confidence > relations[position].confidence:
            relations[position] = relation

    commit_dicts: list[dict] = []
    commits_by_sha = {}
    for commit in commits:
        item = {
            "sha": commit.sha,
            "short_sha": commit.short_sha,
            "subject": commit.subject,
            "author": commit.author,
            "committed_at": commit.committed_at,
            "change_type": commit.change_type,
            "scope": commit.scope,
            "files": [
                {"path": change.path, "change_type": change.change_type}
                for change in commit.files
            ],
            "requirement_ids": [],
            "issue_ids": [],
            "test_ids": [],
        }
        commit_dicts.append(item)
        commits_by_sha[commit.sha] = item
        for change in commit.files:
            add(
                Relation(
                    src_type="commit",
                    src_id=commit.sha,
                    dst_type="file",
                    dst_id=change.path,
                    predicate="touches",
                    confidence=1.0,
                    method="git",
                    evidence={"change_type": change.change_type},
                )
            )

    requirement_by_id = {requirement["id"]: requirement for requirement in requirements}
    issue_by_id = {issue["id"]: issue for issue in issues}

    for requirement in requirements:
        requirement["issue_ids"] = []
        requirement["test_ids"] = []
        for sha in requirement["commit_ids"]:
            item = commits_by_sha.get(sha)
            if item is None:
                continue
            item["requirement_ids"].append(requirement["id"])
            add(
                Relation(
                    src_type="commit",
                    src_id=sha,
                    dst_type="requirement",
                    dst_id=requirement["id"],
                    predicate="implements",
                    confidence=requirement["confidence"],
                    method="commit_cluster",
                    evidence={"scope": requirement["scope"], "inference": True},
                )
            )

    for issue in issues:
        issue["requirement_ids"] = []
        issue["test_ids"] = []
        for sha in issue["commit_ids"]:
            item = commits_by_sha.get(sha)
            if item is None:
                continue
            item["issue_ids"].append(issue["id"])
            add(
                Relation(
                    src_type="commit",
                    src_id=sha,
                    dst_type="issue",
                    dst_id=issue["id"],
                    predicate="fixes",
                    confidence=issue["confidence"],
                    method="commit_cluster",
                    evidence={"scope": issue["scope"], "inference": True},
                )
            )

    for relation in link_issues_to_requirements(issues, requirements):
        add(relation)
        issue_by_id[relation.src_id]["requirement_ids"].append(relation.dst_id)
        requirement_by_id[relation.dst_id]["issue_ids"].append(relation.src_id)

    # A malformed commit can serve more than one requirement.  The primary
    # cluster edge above is one per commit; add conservative secondary edges
    # when the commit shares at least two code files with another requirement.
    requirement_files = {
        requirement["id"]: set(requirement.get("code_files") or [])
        for requirement in requirements
    }
    for commit in commits:
        item = commits_by_sha[commit.sha]
        primary = set(item["requirement_ids"])
        commit_files = {change.path for change in commit.code_files}
        if not commit_files:
            continue
        secondary: list[tuple[float, str, set[str]]] = []
        for requirement in requirements:
            requirement_id = requirement["id"]
            if requirement_id in primary:
                continue
            shared = commit_files & requirement_files[requirement_id]
            if len(shared) < 2:
                continue
            union = commit_files | requirement_files[requirement_id]
            jaccard = len(shared) / len(union) if union else 0.0
            if jaccard >= 0.35:
                secondary.append((jaccard, requirement_id, shared))
        for jaccard, requirement_id, shared in sorted(
            secondary, key=lambda entry: (-entry[0], entry[1])
        )[:2]:
            add(
                Relation(
                    src_type="commit",
                    src_id=commit.sha,
                    dst_type="requirement",
                    dst_id=requirement_id,
                    predicate="implements",
                    confidence=round(min(0.45, 0.2 + 0.35 * jaccard), 3),
                    method="file_overlap",
                    evidence={
                        "shared_files": sorted(shared)[:8],
                        "jaccard": round(jaccard, 3),
                        "secondary": True,
                    },
                )
            )
            item["requirement_ids"].append(requirement_id)

    test_dicts = _test_dicts(tests)
    tests_by_path: dict[str, list[dict]] = defaultdict(list)
    tests_covering: dict[str, list[dict]] = defaultdict(list)
    for test in test_dicts:
        tests_by_path[test["path"]].append(test)
        for covered in test["covered"]:
            tests_covering[covered["path"]].append(test)

    for test in test_dicts:
        for covered in test["covered"]:
            add(
                Relation(
                    src_type="test",
                    src_id=test["id"],
                    dst_type="file",
                    dst_id=covered["path"],
                    predicate="covers",
                    confidence=covered["confidence"],
                    method=covered["method"],
                    evidence={"test": test["path"]},
                )
            )

    for commit in commits:
        changed_tests = [
            change.path for change in commit.files if is_test_path(change.path)
        ]
        linked_tests = 0
        for path in changed_tests:
            for test in tests_by_path.get(path, []):
                if linked_tests >= 10:
                    break
                add(
                    Relation(
                        src_type="commit",
                        src_id=commit.sha,
                        dst_type="test",
                        dst_id=test["id"],
                        predicate="changes_test",
                        confidence=0.9,
                        method="same_commit",
                        evidence={"test_file": path},
                    )
                )
                commits_by_sha[commit.sha]["test_ids"].append(test["id"])
                test["commit_ids"].append(commit.sha)
                linked_tests += 1
            if linked_tests >= 10:
                break

        limited: list[tuple[float, dict]] = []
        for change in commit.code_files:
            for test in tests_covering.get(change.path, []):
                confidence = min(
                    0.75,
                    max(item["confidence"] for item in test["covered"] if item["path"] == change.path)
                    * 0.8,
                )
                limited.append((confidence, test))
        for confidence, test in sorted(limited, key=lambda item: -item[0])[:MAX_COMMIT_TEST_LINKS]:
            add(
                Relation(
                    src_type="test",
                    src_id=test["id"],
                    dst_type="commit",
                    dst_id=commit.sha,
                    predicate="verifies",
                    confidence=round(confidence, 3),
                    method="static_cover",
                    evidence={"commit": commit.short_sha},
                )
            )
            test["commit_ids"].append(commit.sha)

    for requirement in requirements:
        _link_tests(
            requirement,
            tests_by_path,
            tests_covering,
            commits_by_sha,
            requirement["commit_ids"],
            limit=MAX_REQUIREMENT_TESTS,
        )
        for test_id in requirement["test_ids"]:
            add(
                Relation(
                    src_type="requirement",
                    src_id=requirement["id"],
                    dst_type="test",
                    dst_id=test_id,
                    predicate="verified_by",
                    confidence=0.8
                    if any(
                        test_id in commits_by_sha[sha]["test_ids"]
                        for sha in requirement["commit_ids"]
                        if sha in commits_by_sha
                    )
                    else 0.55,
                    method="same_commit_or_cover",
                    evidence={"inference": True},
                )
            )

    for issue in issues:
        _link_tests(
            issue,
            tests_by_path,
            tests_covering,
            commits_by_sha,
            issue["commit_ids"],
            limit=MAX_ISSUE_TESTS,
        )
        for test_id in issue["test_ids"]:
            add(
                Relation(
                    src_type="issue",
                    src_id=issue["id"],
                    dst_type="test",
                    dst_id=test_id,
                    predicate="verified_by",
                    confidence=0.85
                    if any(
                        test_id in commits_by_sha[sha]["test_ids"]
                        for sha in issue["commit_ids"]
                        if sha in commits_by_sha
                    )
                    else 0.5,
                    method="regression_or_cover",
                    evidence={"inference": True},
                )
            )

    for item in requirements:
        item["test_ids"] = _unique(item["test_ids"])[:MAX_REQUIREMENT_TESTS]
        item["file_count"] = len(item.get("code_files") or [])
        item["commit_count"] = len(item["commit_ids"])
    for item in issues:
        item["test_ids"] = _unique(item["test_ids"])[:MAX_ISSUE_TESTS]
        item["file_count"] = len(item.get("code_files") or [])
        item["commit_count"] = len(item["commit_ids"])

    repo = {
        "id": repo_id_for(root),
        "path": str(root),
        "head": head_commit(root),
        "branch": current_branch(root),
        "built_at": datetime.now(timezone.utc).isoformat(),
        "commit_count": len(commit_dicts),
    }

    _link_test_back_references(test_dicts, requirements, issues)
    return TraceGraph(
        repo=repo,
        commits=commit_dicts,
        requirements=requirements,
        issues=issues,
        tests=test_dicts,
        relations=relations,
    )


def _test_dicts(tests: list[TestCase]) -> list[dict]:
    return [
        {
            "id": test.id,
            "path": test.path,
            "name": test.name,
            "kind": test.kind,
            "line": test.line,
            "covered": [
                {"path": path, "confidence": confidence, "method": method}
                for path, confidence, method in test.covered
            ],
            "requirement_ids": [],
            "issue_ids": [],
            "commit_ids": [],
        }
        for test in tests
    ]


def _link_tests(
    node: dict,
    tests_by_path: dict[str, list[dict]],
    tests_covering: dict[str, list[dict]],
    commits_by_sha: dict[str, dict],
    commit_ids: list[str],
    *,
    limit: int,
    coverage_limit: int = 3,
) -> None:
    same_commit: dict[str, float] = {}
    for sha in commit_ids:
        item = commits_by_sha.get(sha)
        if item is None:
            continue
        for file in item["files"]:
            if not is_test_path(file["path"]):
                continue
            for test in tests_by_path.get(file["path"], []):
                same_commit[test["id"]] = 0.85

    coverage: dict[str, float] = {}
    for path in node.get("code_files") or []:
        if is_noise_path(path):
            continue
        for test in tests_covering.get(path, []):
            score = max(
                item["confidence"] for item in test["covered"] if item["path"] == path
            )
            coverage[test["id"]] = max(coverage.get(test["id"], 0.0), min(score, 0.7))

    picked = dict(same_commit)
    for test_id, score in sorted(coverage.items(), key=lambda item: (-item[1], item[0]))[
        :coverage_limit
    ]:
        picked.setdefault(test_id, score)
    node["test_ids"] = [
        test_id
        for test_id, _score in sorted(picked.items(), key=lambda item: (-item[1], item[0]))[:limit]
    ]


def _link_test_back_references(
    tests: list[dict], requirements: list[dict], issues: list[dict]
) -> None:
    for test in tests:
        for requirement in requirements:
            if test["id"] in requirement["test_ids"]:
                test["requirement_ids"].append(requirement["id"])
        for issue in issues:
            if test["id"] in issue["test_ids"]:
                test["issue_ids"].append(issue["id"])
        test["requirement_ids"] = _unique(test["requirement_ids"])
        test["issue_ids"] = _unique(test["issue_ids"])
        test["commit_ids"] = _unique(test["commit_ids"])


def _unique(values: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            output.append(value)
    return output
