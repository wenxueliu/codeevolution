"""On-demand explanation for one public interface entry.

The API contract generates endpoint explanations through a dedicated pipeline;
this service gives the non-HTTP public surface the same three pieces:
feature explanation, business description and business rules.  The result is
persisted as a node rule so later exports and the rule map read it without
calling the model again.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from .. import llm


class InterfaceExplanationError(Exception):
    status = 422


class InterfaceExplanationUnavailable(InterfaceExplanationError):
    status = 409


class InterfaceExplanationNotFound(InterfaceExplanationError):
    status = 404


class InterfaceExplanationService:
    def __init__(self, queries, node_rule_store=None):
        self.queries = queries
        self.store = node_rule_store

    def explain(self, snapshot_id: str, qualified_name: str) -> dict:
        entry = self._entry(snapshot_id, qualified_name)
        with self.queries.open(snapshot_id) as handle:
            source, start, end, members = self._source(handle, entry)
            prompt = llm.public_interface_prompt(
                qualified_name=entry.get("qualified_name") or entry.get("name") or "",
                kind=entry.get("kind") or "symbol",
                module=entry.get("module") or "",
                signature=entry.get("signature") or "",
                docstring=entry.get("docstring") or "",
                source=self._numbered_source(source, start),
                members=members,
            )
        if not llm.is_available():
            raise InterfaceExplanationUnavailable("LLM is not configured")
        result = llm.complete_json(prompt)
        if not result:
            raise InterfaceExplanationError("LLM did not return a valid explanation")
        details = self._details(entry, result)
        self._persist(snapshot_id, entry, prompt, source, details)
        return details

    def _entry(self, snapshot_id: str, qualified_name: str) -> dict:
        try:
            section = self.queries.interface_contract(snapshot_id)
        except (KeyError, RuntimeError, ValueError) as error:
            raise InterfaceExplanationNotFound("snapshot not found") from error
        entries = section.get("entries") or []
        entry = next(
            (
                item for item in entries
                if qualified_name in {item.get("qualified_name"), item.get("name")}
            ),
            None,
        )
        if entry is None:
            raise InterfaceExplanationNotFound("public interface entry not found")
        return entry

    @staticmethod
    def _source(handle, entry: dict) -> tuple[str, int, int, list[str]]:
        file_path = entry.get("file_path") or ""
        qualified = entry.get("qualified_name") or ""
        start = int(entry.get("line") or 1)
        end = start
        members: list[str] = []
        if entry.get("kind") == "class" and qualified:
            try:
                symbols = handle.graph.symbols_in_file(file_path)
            except Exception:
                symbols = []
            class_row = next(
                (row for row in symbols if row.get("qualified_name") == qualified),
                None,
            )
            if class_row:
                start = int(class_row.get("start_line") or start)
                end = int(class_row.get("end_line") or start)
            prefix = qualified + "::"
            members = [
                f"{row.get('name')}{row.get('signature') or '()'}"
                for row in symbols
                if row.get("kind") == "method"
                and (row.get("qualified_name") or "").startswith(prefix)
                and not (row.get("name") or "").startswith("_")
            ]
        else:
            node = handle.graph.get_function_by_id(entry.get("node_id") or "")
            if node is not None:
                start = node.start_line or start
                end = node.end_line or start
        if end <= start:
            end = start + 120
        end = min(end, start + 240)
        source = handle.sources.snippet(file_path, start, end) or ""
        return source, start, end, members

    @staticmethod
    def _numbered_source(source: str, start: int) -> str:
        return "\n".join(
            f"{start + index}: {line}" for index, line in enumerate(source.splitlines())
        )

    @staticmethod
    def _details(entry: dict, result: dict) -> dict:
        rules = []
        for item in result.get("business_rules") or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("rule") or "").strip()
            if not text:
                continue
            lines = [
                int(line) for line in (item.get("evidence_lines") or [])
                if isinstance(line, (int, float))
            ]
            rules.append(
                {
                    "text": text,
                    "rule_type": str(item.get("rule_type") or "business"),
                    "condition": str(item.get("condition") or ""),
                    "failure_mode": str(item.get("failure_mode") or ""),
                    "evidence": {
                        "surface": "interface",
                        "name": entry.get("name") or "",
                        "qualified_name": entry.get("qualified_name") or "",
                        "module": entry.get("module") or "",
                        "file": entry.get("file_path") or "",
                        "line": entry.get("line") or 0,
                        "method": entry.get("name") or "",
                        "lines": lines,
                    },
                }
            )
        feature = str(result.get("feature_explanation") or "").strip()
        description = str(result.get("business_description") or "").strip()
        return {
            "feature_explanation": feature,
            "business_description": description,
            "business_rules": rules,
            "explanation_status": "explained" if feature or description or rules else "missing",
        }

    def _persist(self, snapshot_id: str, entry: dict, prompt: str, source: str, details: dict) -> None:
        if self.store is None or not entry.get("node_id"):
            return
        now = datetime.now(timezone.utc).isoformat()
        subject_key = f"{snapshot_id}::{entry['node_id']}"
        payload = {
            "business_purpose_zh": details["business_description"],
            "business_purpose_en": details["business_description"],
            "feature_explanation": details["feature_explanation"],
            "business_rules": details["business_rules"],
        }
        try:
            candidate = self.store.create_rule_candidate(
                rule_kind="node",
                snapshot_id=snapshot_id,
                subject_key=subject_key,
                prompt=prompt,
                input_digest=hashlib.sha256((source + prompt).encode("utf-8")).hexdigest(),
                now=now,
            )
            self.store.finish_rule_candidate(
                candidate["id"],
                status="completed",
                now=now,
                result=json.dumps(payload, ensure_ascii=False),
            )
        except (KeyError, OSError, ValueError):
            # Persistence is optional; the generated answer is still returned.
            return
