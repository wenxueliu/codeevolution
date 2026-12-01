"""Compose cross-service rules from a Graph View topology artifact.

Phase 4 of ``design/business-rule-hierarchy.md``: join caller/callee service
rule maps along confirmed topology edges and emit contract, consistency,
security and budget obligations/assumptions/mismatches.  The result is a
read-only projection; every statement keeps the source rule atoms and the
artifact edge that produced it.
"""

from __future__ import annotations

import json
from typing import Any

from .rule_map_service import RuleMapService

_AUTH_WORDS = ("权限", "授权", "租户", "角色", "登录", "authorization", "tenant", "permission", "role")
_RETRY_WORDS = ("重试", "幂等", "retry", "idempot", "重复", "顺序", "consistency")
_BUDGET_WORDS = ("超时", "限流", "重试", "timeout", "rate limit", "retry", "预算", "budget")


def _payload(cached: dict | None) -> dict:
    if not cached:
        return {}
    value = cached.get("payload_json")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    if isinstance(value, dict):
        return value
    value = cached.get("payload")
    return value if isinstance(value, dict) else {}


def _normalize_path(path: str) -> str:
    return str(path or "").replace("{", ":").replace("}", "")


def _rule_refs(rules: list[dict], limit: int = 8) -> list[dict]:
    return [
        {
            "atom_id": rule.get("atom_id") or "",
            "text": rule.get("text") or "",
            "rule_type": rule.get("rule_type") or "business",
            "role": rule.get("role") or "local",
        }
        for rule in rules[:limit]
    ]


def _matching(rules: list[dict], words: tuple[str, ...]) -> list[dict]:
    return [
        rule for rule in rules
        if any(word in str(rule.get("text") or "").lower() for word in words)
    ]


class CrossServiceRuleService:
    def __init__(self, queries, explanation_store=None, review_store=None, artifact_service=None):
        self.queries = queries
        self.explanation_store = explanation_store
        self.review_store = review_store
        self.artifact_service = artifact_service

    def build(self, view_id: str) -> dict[str, Any]:
        if self.artifact_service is None:
            raise RuntimeError("topology artifact service is unavailable")
        cached = self.artifact_service.get(view_id, "topology", {})
        artifact = _payload(cached)
        if not artifact:
            raise RuntimeError("topology artifact not generated")
        services = {
            item.get("member_id"): item
            for item in artifact.get("services") or []
            if isinstance(item, dict) and item.get("member_id")
        }
        rule_maps: dict[str, dict] = {}
        service_summaries = []
        for member_id, service in services.items():
            snapshot_id = service.get("snapshot_id") or ""
            if not snapshot_id:
                service_summaries.append(
                    {
                        "member_id": member_id,
                        "snapshot_id": "",
                        "availability": service.get("availability") or "unavailable",
                        "rule_count": 0,
                        "invariant_count": 0,
                    }
                )
                continue
            if snapshot_id not in rule_maps:
                rule_maps[snapshot_id] = RuleMapService(
                    self.queries, self.explanation_store, self.review_store
                ).build(snapshot_id)
            rule_map = rule_maps[snapshot_id]
            service_summaries.append(
                {
                    "member_id": member_id,
                    "display_name": service.get("display_name") or member_id,
                    "snapshot_id": snapshot_id,
                    "availability": service.get("availability") or "available",
                    "rule_count": (rule_map.get("service_all") or {}).get("rule_count", 0),
                    "invariant_count": (rule_map.get("service_all") or {}).get("invariant_count", 0),
                }
            )

        edges = []
        for dependency in artifact.get("endpoint_dependencies") or []:
            if not isinstance(dependency, dict):
                continue
            edge = self._edge(dependency, services, rule_maps)
            if edge is not None:
                edges.append(edge)

        counts = {"obligation": 0, "assumption": 0, "mismatch": 0}
        for edge in edges:
            for rule in edge["rules"]:
                counts[rule["kind"]] = counts.get(rule["kind"], 0) + 1
        return {
            "view_id": view_id,
            "artifact_digest": artifact.get("payload_digest") or "",
            "summary": {
                "services": len(service_summaries),
                "edges": len(edges),
                "rules": sum(len(edge["rules"]) for edge in edges),
                "obligations": counts["obligation"],
                "assumptions": counts["assumption"],
                "mismatches": counts["mismatch"],
            },
            "services": sorted(service_summaries, key=lambda item: item["member_id"]),
            "edges": edges,
        }

    def _edge(self, dependency: dict, services: dict, rule_maps: dict) -> dict | None:
        source = dependency.get("source") or {}
        target = dependency.get("target") or {}
        caller_id = source.get("member_id") or ""
        callee_id = target.get("member_id") or ""
        if not caller_id or not callee_id:
            return None
        caller = services.get(caller_id) or {}
        callee = services.get(callee_id) or {}
        caller_iface = self._interface(
            rule_maps.get(caller.get("snapshot_id") or ""), caller, source.get("entry_id")
        )
        callee_iface = self._interface(
            rule_maps.get(callee.get("snapshot_id") or ""),
            callee,
            (target.get("entry_ids") or [None])[0],
        )
        caller_rules = (caller_iface or {}).get("rules") or []
        callee_rules = (callee_iface or {}).get("rules") or []
        transport = dependency.get("transport") or {}
        kind = dependency.get("kind") or transport.get("protocol") or "http"
        path = (caller_iface or {}).get("path") or transport.get("path") or ""
        method = (caller_iface or {}).get("method") or transport.get("method") or ""
        rules = self._derive_rules(
            caller_id, callee_id, kind, method, path,
            caller_iface, callee_iface, caller_rules, callee_rules,
        )
        return {
            "edge_id": dependency.get("edge_id") or "",
            "kind": kind,
            "transport": transport,
            "caller": {
                "member_id": caller_id,
                "display_name": caller.get("display_name") or caller_id,
                "entry": caller_iface or {"entry_id": source.get("entry_id") or ""},
            },
            "callee": {
                "member_id": callee_id,
                "display_name": callee.get("display_name") or callee_id,
                "entry": callee_iface or {"entry_id": (target.get("entry_ids") or [""])[0]},
            },
            "evidence": dependency.get("evidence") or {},
            "rules": rules,
        }

    @staticmethod
    def _interface(rule_map: dict | None, service: dict, entry_id: str | None) -> dict | None:
        if not rule_map or not entry_id:
            return None
        entries = {
            entry.get("entry_id"): entry
            for entry in service.get("entries") or []
            if isinstance(entry, dict) and entry.get("entry_id")
        }
        entry = entries.get(entry_id) or {}
        handler = (entry.get("handler") or {}).get("qualified_name") or ""
        method = entry.get("method") or ""
        path = entry.get("path_template") or ""
        interfaces = rule_map.get("interfaces") or []
        for iface in interfaces:
            if method and path and iface.get("method") == method \
                    and _normalize_path(iface.get("path", "")) == _normalize_path(path):
                return iface
        for iface in interfaces:
            if handler and iface.get("handler") == handler:
                return iface
        return None

    def _derive_rules(
        self, caller_id: str, callee_id: str, kind: str, method: str, path: str,
        caller_iface: dict | None, callee_iface: dict | None,
        caller_rules: list[dict], callee_rules: list[dict],
    ) -> list[dict]:
        rules: list[dict] = []
        route = f"{method} {path}".strip()
        source_rules = _rule_refs([*caller_rules, *callee_rules])
        rules.append(
            {
                "category": "contract",
                "kind": "obligation" if callee_iface else "assumption",
                "statement": (
                    f"{caller_id} calls {callee_id} via {route or kind}; the caller must honour "
                    f"the callee contract"
                    if callee_iface else
                    f"{caller_id} calls {callee_id} via {route or kind}, but the callee entry "
                    f"could not be resolved to an API contract"
                ),
                "source_rules": source_rules,
            }
        )

        caller_auth = _matching(caller_rules, _AUTH_WORDS)
        callee_auth = _matching(callee_rules, _AUTH_WORDS)
        if caller_auth and callee_iface and not callee_auth:
            rules.append(
                {
                    "category": "security",
                    "kind": "mismatch",
                    "statement": (
                        f"{caller_id} documents authorization rules, but {callee_id} has no "
                        f"documented authorization rule for this entry"
                    ),
                    "source_rules": _rule_refs(caller_auth),
                }
            )
        elif caller_auth and callee_auth:
            rules.append(
                {
                    "category": "security",
                    "kind": "obligation",
                    "statement": (
                        f"Identity/tenant context enforced by {caller_id} must be propagated "
                        f"to {callee_id}"
                    ),
                    "source_rules": _rule_refs([*caller_auth, *callee_auth]),
                }
            )

        caller_retry = _matching(caller_rules, _RETRY_WORDS)
        callee_retry = _matching(callee_rules, _RETRY_WORDS)
        if caller_retry and not callee_retry:
            rules.append(
                {
                    "category": "consistency",
                    "kind": "assumption",
                    "statement": (
                        f"{caller_id} applies retry idempotency/ordering rules; {callee_id} "
                        f"does not document idempotency for this entry"
                    ),
                    "source_rules": _rule_refs(caller_retry),
                }
            )

        caller_budget = _matching(caller_rules, _BUDGET_WORDS)
        if caller_budget:
            rules.append(
                {
                    "category": "budget",
                    "kind": "obligation",
                    "statement": (
                        f"{callee_id} must respect the timeout/retry budget documented by "
                        f"{caller_id}"
                    ),
                    "source_rules": _rule_refs(caller_budget),
                }
            )
        return rules
