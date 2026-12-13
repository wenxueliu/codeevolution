"""Domain objects for commit-centred traceability.

The graph is deliberately commit-first.  A commit is a change event, a
requirement or issue is an *inferred* intent node (this build has no external
tracker to read), and a test case is a verification node.  Every relation is
many-to-many and carries its own confidence, method and evidence, because real
histories contain squashed, mixed and duplicated work.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class FileChange:
    """One path touched by a commit, with its git status letter."""

    path: str
    change_type: str = "M"

    @property
    def is_test(self) -> bool:
        from .paths import is_test_path

        return is_test_path(self.path)

    @property
    def is_noise(self) -> bool:
        from .paths import is_noise_path

        return is_noise_path(self.path)


@dataclass
class Commit:
    """A git commit with the files it touched."""

    sha: str
    parents: str
    author: str
    committed_at: str
    subject: str
    body: str
    files: list[FileChange] = field(default_factory=list)
    change_type: str = "other"
    scope: str = "core"

    @property
    def short_sha(self) -> str:
        return self.sha[:8]

    @property
    def when(self) -> datetime:
        try:
            return datetime.fromisoformat(self.committed_at.replace("Z", "+00:00"))
        except ValueError:
            return datetime.now(timezone.utc)

    @property
    def code_files(self) -> list[FileChange]:
        return [item for item in self.files if not item.is_test and not item.is_noise]

    @property
    def test_files(self) -> list[FileChange]:
        return [item for item in self.files if item.is_test]

    @property
    def is_merge(self) -> bool:
        return len(self.parents.split()) > 1


@dataclass
class Cluster:
    """A group of commits that share one inferred intent."""

    scope: str
    commits: list[Commit] = field(default_factory=list)

    @property
    def first(self) -> Commit:
        return self.commits[0]

    @property
    def last(self) -> Commit:
        return self.commits[-1]

    @property
    def files(self) -> list[str]:
        seen: list[str] = []
        for commit in self.commits:
            for item in commit.files:
                if item.path not in seen:
                    seen.append(item.path)
        return seen

    @property
    def code_files(self) -> list[str]:
        return [path for path in self.files if not _is_test_or_noise(path)]


def _is_test_or_noise(path: str) -> bool:
    from .paths import is_noise_path, is_test_path

    return is_test_path(path) or is_noise_path(path)


@dataclass
class TestCase:
    """One executable test case (or a file-level fallback)."""

    id: str
    path: str
    name: str
    kind: str
    line: int = 0
    covered: list[tuple[str, float, str]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "name": self.name,
            "kind": self.kind,
            "line": self.line,
            "covered": [
                {"path": path, "confidence": confidence, "method": method}
                for path, confidence, method in self.covered
            ],
        }


@dataclass(frozen=True)
class Relation:
    """A typed, many-to-many edge between two traceability nodes."""

    src_type: str
    src_id: str
    dst_type: str
    dst_id: str
    predicate: str
    confidence: float
    method: str
    evidence: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> tuple[str, str, str, str, str]:
        return (self.src_type, self.src_id, self.dst_type, self.dst_id, self.predicate)

    def as_dict(self) -> dict[str, Any]:
        return {
            "src_type": self.src_type,
            "src_id": self.src_id,
            "dst_type": self.dst_type,
            "dst_id": self.dst_id,
            "predicate": self.predicate,
            "confidence": round(float(self.confidence), 3),
            "method": self.method,
            "evidence": self.evidence,
        }


@dataclass
class TraceGraph:
    """The whole build result for one repository."""

    repo: dict[str, Any]
    commits: list[dict[str, Any]] = field(default_factory=list)
    requirements: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    tests: list[dict[str, Any]] = field(default_factory=list)
    relations: list[Relation] = field(default_factory=list)

    def as_dict(self, *, include_relations: bool = False) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "built": True,
            "repo": self.repo,
            "summary": {
                "commits": len(self.commits),
                "requirements": len(self.requirements),
                "issues": len(self.issues),
                "tests": len(self.tests),
                "relations": len(self.relations),
            },
            "commits": self.commits,
            "requirements": self.requirements,
            "issues": self.issues,
            "tests": self.tests,
        }
        if include_relations:
            payload["relations"] = [item.as_dict() for item in self.relations]
        return payload
