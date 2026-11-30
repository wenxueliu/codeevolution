"""Persistent human decisions for rule-map conflicts.

The rule map itself stays a deterministic projection of frozen snapshot data;
only the reviewer's decision (``open`` / ``accepted`` / ``resolved``) is
stored, keyed by ``(repository_snapshot_id, conflict_id)``.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ..platform import ensure_supported_storage_path, set_private_permissions

VALID_STATUSES = frozenset({"open", "accepted", "resolved"})

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rule_conflict_reviews (
    repository_snapshot_id TEXT NOT NULL,
    conflict_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('open','accepted','resolved')),
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (repository_snapshot_id, conflict_id)
);
"""


class RuleMapReviewStore:
    def __init__(self, db_path: str | Path):
        path = Path(db_path)
        ensure_supported_storage_path(path.parent)
        path.parent.mkdir(parents=True, exist_ok=True)
        set_private_permissions(path.parent, directory=True)
        self.connection = sqlite3.connect(path, check_same_thread=False)
        set_private_permissions(path)
        self.connection.row_factory = sqlite3.Row
        self.connection.executescript(_SCHEMA)
        self.connection.commit()

    def statuses(self, snapshot_id: str) -> dict[str, str]:
        rows = self.connection.execute(
            "SELECT conflict_id, status FROM rule_conflict_reviews WHERE repository_snapshot_id=?",
            (snapshot_id,),
        ).fetchall()
        return {row["conflict_id"]: row["status"] for row in rows}

    def set_status(self, snapshot_id: str, conflict_id: str, status: str, note: str = "") -> dict:
        if status not in VALID_STATUSES:
            raise ValueError("invalid conflict status")
        now = datetime.now(timezone.utc).isoformat()
        with self.connection:
            self.connection.execute(
                """INSERT INTO rule_conflict_reviews
                   (repository_snapshot_id, conflict_id, status, note, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(repository_snapshot_id, conflict_id)
                   DO UPDATE SET status=excluded.status, note=excluded.note, updated_at=excluded.updated_at""",
                (snapshot_id, conflict_id, status, note, now),
            )
        return {"conflict_id": conflict_id, "status": status, "note": note, "updated_at": now}

    def close(self) -> None:
        self.connection.close()
