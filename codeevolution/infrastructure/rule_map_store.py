"""Persistence for rule-map sets, rule atoms and conflict decisions.

The rule map is a deterministic projection of frozen snapshot data; this store
keeps an explicit saved copy (digest + payload + atoms) and the reviewer's
decision for each conflict (``open`` / ``accepted`` / ``resolved``).  It never
rewrites the immutable snapshot facts.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
CREATE TABLE IF NOT EXISTS rule_map_sets (
    id TEXT PRIMARY KEY,
    repository_snapshot_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(repository_snapshot_id, digest)
);
CREATE TABLE IF NOT EXISTS rule_atoms (
    atom_id TEXT PRIMARY KEY,
    repository_snapshot_id TEXT NOT NULL,
    surface TEXT NOT NULL,
    group_key TEXT NOT NULL,
    text TEXT NOT NULL,
    rule_type TEXT NOT NULL,
    evidence_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rule_atoms_snapshot
ON rule_atoms(repository_snapshot_id, surface, group_key);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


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

    # ---- conflict review -------------------------------------------------

    def statuses(self, snapshot_id: str) -> dict[str, str]:
        rows = self.connection.execute(
            "SELECT conflict_id, status FROM rule_conflict_reviews WHERE repository_snapshot_id=?",
            (snapshot_id,),
        ).fetchall()
        return {row["conflict_id"]: row["status"] for row in rows}

    def set_status(self, snapshot_id: str, conflict_id: str, status: str, note: str = "") -> dict:
        if status not in VALID_STATUSES:
            raise ValueError("invalid conflict status")
        now = _now()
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

    # ---- saved rule map --------------------------------------------------

    def save_map(self, snapshot_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        digest = str(payload.get("digest") or "")
        if not digest:
            raise ValueError("rule map payload has no digest")
        now = _now()
        atoms = self._atoms(payload)
        with self.connection:
            existing = self.connection.execute(
                "SELECT id FROM rule_map_sets WHERE repository_snapshot_id=? AND digest=?",
                (snapshot_id, digest),
            ).fetchone()
            if existing is None:
                self.connection.execute(
                    "INSERT INTO rule_map_sets(id, repository_snapshot_id, digest, payload_json, created_at)"
                    " VALUES (?,?,?,?,?)",
                    (str(uuid.uuid4()), snapshot_id, digest,
                     json.dumps(payload, ensure_ascii=False), now),
                )
            for atom in atoms:
                self.connection.execute(
                    """INSERT INTO rule_atoms
                       (atom_id, repository_snapshot_id, surface, group_key, text, rule_type, evidence_json)
                       VALUES (?,?,?,?,?,?,?)
                       ON CONFLICT(atom_id) DO UPDATE SET
                         surface=excluded.surface, group_key=excluded.group_key,
                         text=excluded.text, rule_type=excluded.rule_type,
                         evidence_json=excluded.evidence_json""",
                    (atom["atom_id"], snapshot_id, atom["surface"], atom["group_key"],
                     atom["text"], atom["rule_type"],
                     json.dumps(atom["evidence"], ensure_ascii=False)),
                )
        return {"digest": digest, "saved_at": now, "atom_count": len(atoms)}

    def latest_map(self, snapshot_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """SELECT payload_json, digest, created_at FROM rule_map_sets
               WHERE repository_snapshot_id=? ORDER BY created_at DESC LIMIT 1""",
            (snapshot_id,),
        ).fetchone()
        if row is None:
            return None
        return {
            "digest": row["digest"],
            "created_at": row["created_at"],
            "payload": json.loads(row["payload_json"]),
        }

    def list_atoms(self, snapshot_id: str, surface: str = "") -> list[dict[str, Any]]:
        sql = "SELECT * FROM rule_atoms WHERE repository_snapshot_id=?"
        params: list[Any] = [snapshot_id]
        if surface:
            sql += " AND surface=?"
            params.append(surface)
        rows = self.connection.execute(sql + " ORDER BY surface, group_key, atom_id", params).fetchall()
        return [
            {
                "atom_id": row["atom_id"],
                "surface": row["surface"],
                "group_key": row["group_key"],
                "text": row["text"],
                "rule_type": row["rule_type"],
                "evidence": json.loads(row["evidence_json"]),
            }
            for row in rows
        ]

    @staticmethod
    def _atoms(payload: dict[str, Any]) -> list[dict[str, Any]]:
        atoms: dict[str, dict[str, Any]] = {}
        services = [
            ("api", payload.get("service") or {}),
            ("interface", (payload.get("interface_surface") or {}).get("service") or {}),
        ]
        for surface, service in services:
            for rule in service.get("rules") or []:
                atom_id = rule.get("atom_id")
                if not atom_id or atom_id in atoms:
                    continue
                groups = rule.get("groups") or []
                atoms[atom_id] = {
                    "atom_id": atom_id,
                    "surface": rule.get("surface") or surface,
                    "group_key": groups[0] if groups else "",
                    "text": rule.get("text") or "",
                    "rule_type": rule.get("rule_type") or "business",
                    "evidence": rule.get("evidence") or [],
                }
        return list(atoms.values())

    def close(self) -> None:
        self.connection.close()
