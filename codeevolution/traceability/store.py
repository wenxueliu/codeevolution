"""SQLite persistence for traceability graphs.

One database holds many repositories; every row is keyed by ``repo_id`` so a
rebuild replaces exactly one repository's graph.  Commits, requirements,
issues and tests keep their API payload as JSON, while relations stay in a
typed table so they can be queried by either endpoint.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from .model import TraceGraph

_SCHEMA = """
CREATE TABLE IF NOT EXISTS trace_repos (
    repo_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    head TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    built_at TEXT NOT NULL,
    commit_count INTEGER NOT NULL DEFAULT 0
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_trace_repos_path ON trace_repos(path);

CREATE TABLE IF NOT EXISTS trace_commits (
    repo_id TEXT NOT NULL,
    sha TEXT NOT NULL,
    committed_at TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    PRIMARY KEY (repo_id, sha)
);

CREATE TABLE IF NOT EXISTS trace_requirements (
    repo_id TEXT NOT NULL,
    id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (repo_id, id)
);

CREATE TABLE IF NOT EXISTS trace_issues (
    repo_id TEXT NOT NULL,
    id TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL,
    PRIMARY KEY (repo_id, id)
);

CREATE TABLE IF NOT EXISTS trace_tests (
    repo_id TEXT NOT NULL,
    id TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL,
    PRIMARY KEY (repo_id, id)
);

CREATE TABLE IF NOT EXISTS trace_relations (
    repo_id TEXT NOT NULL,
    src_type TEXT NOT NULL,
    src_id TEXT NOT NULL,
    dst_type TEXT NOT NULL,
    dst_id TEXT NOT NULL,
    predicate TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0,
    method TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (repo_id, src_type, src_id, dst_type, dst_id, predicate)
);
CREATE INDEX IF NOT EXISTS idx_trace_relations_dst
    ON trace_relations(repo_id, dst_type, dst_id, predicate);
CREATE INDEX IF NOT EXISTS idx_trace_relations_src
    ON trace_relations(repo_id, src_type, src_id, predicate);
"""


class TraceStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._connection = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA journal_mode=WAL")
        self._lock = threading.RLock()
        with self._lock:
            self._connection.executescript(_SCHEMA)
            self._connection.commit()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def save(self, graph: TraceGraph) -> None:
        repo = graph.repo
        with self._lock, self._connection:
            self._connection.execute("DELETE FROM trace_commits WHERE repo_id=?", (repo["id"],))
            self._connection.execute(
                "DELETE FROM trace_requirements WHERE repo_id=?", (repo["id"],)
            )
            self._connection.execute("DELETE FROM trace_issues WHERE repo_id=?", (repo["id"],))
            self._connection.execute("DELETE FROM trace_tests WHERE repo_id=?", (repo["id"],))
            self._connection.execute(
                "DELETE FROM trace_relations WHERE repo_id=?", (repo["id"],)
            )
            self._connection.execute(
                """INSERT OR REPLACE INTO trace_repos
                   (repo_id, path, head, branch, built_at, commit_count)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    repo["id"],
                    repo["path"],
                    repo.get("head", ""),
                    repo.get("branch", ""),
                    repo["built_at"],
                    repo.get("commit_count", 0),
                ),
            )
            self._connection.executemany(
                """INSERT INTO trace_commits (repo_id, sha, committed_at, payload_json)
                   VALUES (?, ?, ?, ?)""",
                [
                    (
                        repo["id"],
                        item["sha"],
                        item.get("committed_at", ""),
                        _dump(item),
                    )
                    for item in graph.commits
                ],
            )
            self._connection.executemany(
                """INSERT INTO trace_requirements (repo_id, id, scope, confidence, payload_json)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (repo["id"], item["id"], item.get("scope", ""), item.get("confidence", 0), _dump(item))
                    for item in graph.requirements
                ],
            )
            self._connection.executemany(
                """INSERT INTO trace_issues (repo_id, id, scope, confidence, payload_json)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (repo["id"], item["id"], item.get("scope", ""), item.get("confidence", 0), _dump(item))
                    for item in graph.issues
                ],
            )
            self._connection.executemany(
                """INSERT INTO trace_tests (repo_id, id, path, kind, payload_json)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (repo["id"], item["id"], item.get("path", ""), item.get("kind", ""), _dump(item))
                    for item in graph.tests
                ],
            )
            self._connection.executemany(
                """INSERT INTO trace_relations
                   (repo_id, src_type, src_id, dst_type, dst_id, predicate, confidence, method, evidence_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        repo["id"],
                        relation.src_type,
                        relation.src_id,
                        relation.dst_type,
                        relation.dst_id,
                        relation.predicate,
                        float(relation.confidence),
                        relation.method,
                        _dump(relation.evidence),
                    )
                    for relation in graph.relations
                ],
            )

    def get(self, repo_path: str | Path) -> dict[str, Any] | None:
        resolved = str(Path(repo_path).resolve())
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM trace_repos WHERE path=?", (resolved,)
            ).fetchone()
        if row is None:
            return None
        return self.load(row["repo_id"])

    def load(self, repo_id: str) -> dict[str, Any] | None:
        with self._lock:
            repo_row = self._connection.execute(
                "SELECT * FROM trace_repos WHERE repo_id=?", (repo_id,)
            ).fetchone()
            if repo_row is None:
                return None
            commits = self._connection.execute(
                "SELECT payload_json FROM trace_commits WHERE repo_id=? ORDER BY committed_at, sha",
                (repo_id,),
            ).fetchall()
            requirements = self._connection.execute(
                "SELECT payload_json FROM trace_requirements WHERE repo_id=? ORDER BY id",
                (repo_id,),
            ).fetchall()
            issues = self._connection.execute(
                "SELECT payload_json FROM trace_issues WHERE repo_id=? ORDER BY id",
                (repo_id,),
            ).fetchall()
            tests = self._connection.execute(
                "SELECT payload_json FROM trace_tests WHERE repo_id=? ORDER BY path, id",
                (repo_id,),
            ).fetchall()
            relation_count = self._connection.execute(
                "SELECT COUNT(*) AS n FROM trace_relations WHERE repo_id=?", (repo_id,)
            ).fetchone()["n"]

        commit_items = [_load(item["payload_json"]) for item in commits]
        requirement_items = [_load(item["payload_json"]) for item in requirements]
        issue_items = [_load(item["payload_json"]) for item in issues]
        test_items = [_load(item["payload_json"]) for item in tests]
        return {
            "built": True,
            "repo": {
                "id": repo_row["repo_id"],
                "path": repo_row["path"],
                "head": repo_row["head"],
                "branch": repo_row["branch"],
                "built_at": repo_row["built_at"],
                "commit_count": repo_row["commit_count"],
            },
            "summary": {
                "commits": len(commit_items),
                "requirements": len(requirement_items),
                "issues": len(issue_items),
                "tests": len(test_items),
                "relations": relation_count,
            },
            "commits": commit_items,
            "requirements": requirement_items,
            "issues": issue_items,
            "tests": test_items,
        }

    def relations(
        self,
        repo_id: str,
        *,
        src_type: str = "",
        src_id: str = "",
        dst_type: str = "",
        dst_id: str = "",
        predicate: str = "",
        limit: int = 5000,
    ) -> list[dict[str, Any]]:
        clauses = ["repo_id=?"]
        parameters: list[Any] = [repo_id]
        for column, value in (
            ("src_type", src_type),
            ("src_id", src_id),
            ("dst_type", dst_type),
            ("dst_id", dst_id),
            ("predicate", predicate),
        ):
            if value:
                clauses.append(f"{column}=?")
                parameters.append(value)
        sql = (
            "SELECT * FROM trace_relations WHERE "
            + " AND ".join(clauses)
            + " ORDER BY confidence DESC LIMIT ?"
        )
        parameters.append(max(1, min(int(limit), 20000)))
        with self._lock:
            rows = self._connection.execute(sql, parameters).fetchall()
        return [
            {
                "src_type": row["src_type"],
                "src_id": row["src_id"],
                "dst_type": row["dst_type"],
                "dst_id": row["dst_id"],
                "predicate": row["predicate"],
                "confidence": row["confidence"],
                "method": row["method"],
                "evidence": _load(row["evidence_json"]),
            }
            for row in rows
        ]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load(value: str) -> Any:
    try:
        return json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
