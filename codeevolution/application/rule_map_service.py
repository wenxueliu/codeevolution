"""Deterministic interface -> group -> service business-rule map.

Phase 1 collects the business rules and integration contracts already published
in API explanation snapshots, normalises them into atoms, and rolls them up by
resource group and service.

Phase 2 adds the non-HTTP public surface (node rules + call-chain node
explanations), deterministic near-duplicate candidates and explicit conflict
detection.  Atoms and sets stay a read-only projection; only the human review
status of a conflict is persisted (see ``RuleMapReviewStore``).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import math
import re
import unicodedata
from collections import defaultdict
from typing import Any

from ..analysis.knowledge.api_contract import ApiContractExtractor

RULE_MAP_VERSION = 2

_TRAILING = re.compile(r"[\s。.;；,，、]+$")
_SPACES = re.compile(r"\s+")

CROSS_SERVICE_KINDS = frozenset({"http", "rpc", "message"})
KNOWN_INTEGRATION_KINDS = frozenset({
    "http", "rpc", "message", "database", "cache", "file", "external", "function",
})

_NEGATIVE_MARKERS = (
    "不允许", "不能", "禁止", "不得", "不可以", "must not", "cannot", "not allowed", "forbidden",
)
_POSITIVE_MARKERS = ("允许", "可以", "支持", "allowed", "permitted", "must")
_BOUND = re.compile(
    r"(大于等于|小于等于|不少于|不超过|至少|最多|大于|小于|>=|<=|>|<|≥|≤)\s*(-?\d+(?:\.\d+)?)"
)
_BOUND_OPS = {
    "大于": ">", "大于等于": ">=", "小于": "<", "小于等于": "<=",
    "不少于": ">=", "不超过": "<=", "至少": ">=", "最多": "<=",
    "≥": ">=", "≤": "<=",
}

MERGE_SIMILARITY = 0.82
CONFLICT_CONTEXT_SIMILARITY = 0.55


def api_key(method: str, path: str, handler: str) -> str:
    return "|".join((str(method or "").upper(), str(path or ""), str(handler or "")))


def normalize_rule_text(text: str) -> str:
    """Stable comparison form; the original text stays untouched for display."""
    value = unicodedata.normalize("NFKC", str(text or ""))
    value = value.replace("≥", ">=").replace("≤", "<=").replace("＞", ">").replace("＜", "<")
    value = _SPACES.sub(" ", value).strip()
    return _TRAILING.sub("", value)


def _as_dict(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _rule_text(rule: Any) -> str:
    if isinstance(rule, str):
        return rule.strip()
    if isinstance(rule, dict):
        for key in ("rule", "text", "description", "description_zh", "description_en"):
            value = rule.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _rule_field(rule: Any, *keys: str) -> str:
    if not isinstance(rule, dict):
        return ""
    for key in keys:
        value = rule.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _rule_lines(rule: Any) -> list[int]:
    if not isinstance(rule, dict):
        return []
    lines = rule.get("evidence_lines")
    if not isinstance(lines, list):
        return []
    return [int(line) for line in lines if isinstance(line, (int, float))]


def _integration_kind(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return "external"
    for part in raw.replace("|", ",").replace("/", ",").split(","):
        token = part.strip()
        if token in KNOWN_INTEGRATION_KINDS:
            return token
    return "external"


def _similarity(left: str, right: str) -> float:
    return difflib.SequenceMatcher(None, left, right).ratio()


def _strip_markers(text: str) -> str:
    value = text
    for marker in _NEGATIVE_MARKERS + _POSITIVE_MARKERS:
        value = value.replace(marker, "")
    return normalize_rule_text(value)


def _polarity(text: str) -> tuple[bool, bool]:
    low = text.lower()
    negative = any(marker in low for marker in _NEGATIVE_MARKERS)
    positive = any(marker in low for marker in _POSITIVE_MARKERS)
    return negative, positive


def _bounds(text: str) -> list[tuple[str, float]]:
    result = []
    for operator, number in _BOUND.findall(text):
        result.append((_BOUND_OPS.get(operator, operator), float(number)))
    return result


def _bounds_conflict(left: tuple[str, float], right: tuple[str, float]) -> bool:
    (left_op, left_value), (right_op, right_value) = left, right
    lower_ops = {">", ">="}
    upper_ops = {"<", "<="}
    if left_op in lower_ops and right_op in upper_ops:
        lower, upper = left_value, right_value
        lower_strict = left_op == ">"
        upper_strict = right_op == "<"
    elif right_op in lower_ops and left_op in upper_ops:
        lower, upper = right_value, left_value
        lower_strict = right_op == ">"
        upper_strict = left_op == "<"
    else:
        return False
    if lower > upper:
        return True
    return lower == upper and (lower_strict or upper_strict)


class RuleMapService:
    """Project interface rules into atoms, groups, quality signals and views."""

    def __init__(self, queries, explanation_store=None, review_store=None):
        self.queries = queries
        self.store = explanation_store
        self.review_store = review_store
        self._explanation_index: dict[str, list[Any]] | None = None

    def build(self, snapshot_id: str, *, level: str = "group") -> dict[str, Any]:
        del level  # the projection always carries every level; callers choose what to render
        api_atoms, api_interfaces, integrations = self._build_api(snapshot_id)
        interface_atoms, interface_entries = self._build_interface(snapshot_id)
        api_groups = self._groups(api_interfaces, api_atoms, surface="api")
        interface_groups = self._groups(
            interface_entries, interface_atoms, surface="interface"
        )

        statuses = {}
        if self.review_store is not None:
            try:
                statuses = self.review_store.statuses(snapshot_id)
            except (AttributeError, OSError, ValueError):
                statuses = {}
        quality = self._quality(
            [("api", api_groups, api_atoms), ("interface", interface_groups, interface_atoms)],
            statuses,
        )
        api_summary = self._summary(api_interfaces, api_atoms, api_groups)
        api_summary.update(
            {
                "merge_candidate_count": sum(
                    1 for item in quality["merge_candidates"] if item["surface"] == "api"
                ),
                "conflict_count": sum(
                    1 for item in quality["conflicts"] if item["surface"] == "api"
                ),
            }
        )
        interface_summary = self._summary(
            interface_entries, interface_atoms, interface_groups
        )
        interface_summary.update(
            {
                "merge_candidate_count": sum(
                    1 for item in quality["merge_candidates"] if item["surface"] == "interface"
                ),
                "conflict_count": sum(
                    1 for item in quality["conflicts"] if item["surface"] == "interface"
                ),
            }
        )

        api_service = self._service_projection(api_atoms, len(api_groups))
        interface_service = self._service_projection(interface_atoms, len(interface_groups))
        combined_atoms = {**api_atoms, **interface_atoms}
        combined_groups = len({group for atom in combined_atoms.values() for group in atom["groups"]})
        service_all = self._service_projection(combined_atoms, combined_groups)
        service_all["groups"] = [
            {
                "group_key": group["group_key"],
                "surface": group["surface"],
                "interface_count": group["interface_count"],
                "rule_count": group["rule_count"],
                "coverage": group["coverage"],
            }
            for group in [*api_groups, *interface_groups]
        ]
        service_all["coverage"] = round(
            sum(1 for group in service_all["groups"] if group["rule_count"])
            / len(service_all["groups"]),
            4,
        ) if service_all["groups"] else 0.0
        integration_summary = self._integration_summary(integrations)
        digest = self._digest(api_atoms, interface_atoms, integrations)
        return {
            "version": RULE_MAP_VERSION,
            "digest": digest,
            "repository_snapshot_id": snapshot_id,
            "summary": {
                **api_summary,
                "interface_rule_count": interface_summary["rule_count"],
                "interface_count": api_summary["interface_count"],
                "public_interface_count": interface_summary["interface_count"],
                "public_interfaces_with_rules": interface_summary["interfaces_with_rules"],
                "integration_count": integration_summary["total"],
                "cross_service_integration_count": integration_summary["cross_service_count"],
                "merge_candidate_count": len(quality["merge_candidates"]),
                "conflict_count": len(quality["conflicts"]),
                "service_rule_count": service_all["rule_count"],
                "service_invariant_count": service_all["invariant_count"],
            },
            "service": api_service,
            "service_all": service_all,
            "groups": api_groups,
            "interfaces": api_interfaces,
            "interface_surface": {
                "summary": interface_summary,
                "service": interface_service,
                "groups": interface_groups,
                "entries": interface_entries,
            },
            "integrations": integration_summary,
            "quality": quality,
            "generated_from": "api_explanations+interface_rules",
        }

    # ---- API surface -----------------------------------------------------

    def _build_api(self, snapshot_id: str) -> tuple[dict, list[dict], list[dict]]:
        contract = self.queries.api_contract(snapshot_id)
        endpoints = [item for item in contract.get("endpoints") or [] if isinstance(item, dict)]
        atoms: dict[str, dict[str, Any]] = {}
        interfaces: list[dict[str, Any]] = []
        integrations: list[dict[str, Any]] = []
        for endpoint in endpoints:
            method = str(endpoint.get("method") or "").upper()
            path = str(endpoint.get("path") or "")
            handler = str(endpoint.get("handler") or "")
            key = api_key(method, path, handler)
            group_key = ApiContractExtractor.resource_prefix(path) or "root"
            aggregate, local = self._explanations_for(snapshot_id, key)
            atom_ids: list[str] = []
            for rule in self._rules(aggregate, local):
                atom = self._atom(snapshot_id, group_key, key, endpoint, rule)
                if atom is None:
                    continue
                identifier = atom["atom_id"]
                atom_ids.append(identifier)
                existing = atoms.get(identifier)
                if existing is None:
                    atoms[identifier] = atom
                else:
                    self._merge(existing, atom)
            integrations.extend(self._integrations(key, endpoint, aggregate, local))
            interfaces.append(
                {
                    "interface_key": key,
                    "label": f"{method} {path}".strip(),
                    "method": method,
                    "path": path,
                    "handler": handler,
                    "kind": "endpoint",
                    "surface": "api",
                    "group_key": group_key,
                    "file": endpoint.get("file") or "",
                    "line": endpoint.get("line") or 0,
                    "rule_count": len(dict.fromkeys(atom_ids)),
                    "atom_ids": list(dict.fromkeys(atom_ids)),
                }
            )
        self._attach_rules(interfaces, atoms)
        return atoms, interfaces, integrations

    # ---- public interface surface ---------------------------------------

    def _build_interface(self, snapshot_id: str) -> tuple[dict, list[dict]]:
        getter = getattr(self.queries, "interface_contract", None)
        if not callable(getter):
            return {}, []
        try:
            section = getter(snapshot_id)
        except (KeyError, OSError, RuntimeError, ValueError):
            return {}, []
        entries = [item for item in section.get("entries") or [] if isinstance(item, dict)]
        if not entries:
            return {}, []
        node_rules = self._node_rule_index(snapshot_id)
        explanations = self._interface_explanation_index(snapshot_id)
        atoms: dict[str, dict[str, Any]] = {}
        output: list[dict[str, Any]] = []
        with self.queries.open(snapshot_id) as handle:
            for entry in entries:
                key = f"interface:{entry.get('qualified_name') or entry.get('name') or ''}"
                group_key = str(entry.get("module") or "interface")
                atom_ids: list[str] = []
                for node_id, member_name in self._interface_nodes(handle, entry):
                    rules = list(node_rules.get(node_id) or []) + list(
                        explanations.get(node_id) or []
                    )
                    for rule in rules:
                        atom = self._interface_atom(
                            snapshot_id, group_key, key, entry, node_id, member_name, rule
                        )
                        if atom is None:
                            continue
                        identifier = atom["atom_id"]
                        atom_ids.append(identifier)
                        existing = atoms.get(identifier)
                        if existing is None:
                            atoms[identifier] = atom
                        else:
                            self._merge(existing, atom)
                output.append(
                    {
                        "interface_key": key,
                        "label": entry.get("name") or entry.get("qualified_name") or "",
                        "name": entry.get("name") or "",
                        "kind": entry.get("kind") or "symbol",
                        "surface": "interface",
                        "module": group_key,
                        "group_key": group_key,
                        "file": entry.get("file_path") or "",
                        "line": entry.get("line") or 0,
                        "rule_count": len(dict.fromkeys(atom_ids)),
                        "atom_ids": list(dict.fromkeys(atom_ids)),
                    }
                )
        self._attach_rules(output, atoms)
        return atoms, output

    @staticmethod
    def _interface_nodes(handle, entry: dict[str, Any]) -> list[tuple[str, str]]:
        nodes: list[tuple[str, str]] = []
        file_path = entry.get("file_path") or ""
        qualified = entry.get("qualified_name") or ""
        if entry.get("kind") == "class" and file_path and qualified:
            try:
                symbols = handle.graph.symbols_in_file(file_path)
            except Exception:
                symbols = []
            prefix = qualified + "::"
            nodes = [
                (row.get("id") or "", row.get("name") or "")
                for row in symbols
                if row.get("kind") == "method"
                and (row.get("qualified_name") or "").startswith(prefix)
                and not (row.get("name") or "").startswith("_")
            ]
        node_id = entry.get("node_id") or ""
        if node_id:
            nodes.append((node_id, entry.get("name") or ""))
        deduped: list[tuple[str, str]] = []
        seen: set[str] = set()
        for node_id, name in nodes:
            if node_id and node_id not in seen:
                seen.add(node_id)
                deduped.append((node_id, name))
        return deduped

    def _node_rule_index(self, snapshot_id: str) -> dict[str, list[Any]]:
        getter = getattr(self.queries, "node_rules", None)
        if not callable(getter):
            return {}
        index: dict[str, list[Any]] = defaultdict(list)
        try:
            rows = getter(snapshot_id) or []
        except (KeyError, OSError, RuntimeError, ValueError):
            return {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            node_id = str(row.get("subject_key") or "").rsplit("::", 1)[-1]
            result = _as_dict(row.get("result"))
            rules = result.get("business_rules")
            if not node_id or not isinstance(rules, list):
                continue
            index[node_id].extend(rules)
        return dict(index)

    def _interface_explanation_index(self, snapshot_id: str) -> dict[str, list[Any]]:
        if self._explanation_index is not None:
            return self._explanation_index
        if self.store is None:
            self._explanation_index = {}
            return self._explanation_index
        index: dict[str, list[Any]] = {}
        try:
            snapshots = self.store.list_snapshots_for_repository_snapshot(snapshot_id)
        except (AttributeError, OSError, ValueError):
            self._explanation_index = {}
            return self._explanation_index
        for snapshot in snapshots:
            try:
                nodes = self.store.list_nodes(snapshot.id)
            except (AttributeError, OSError, ValueError):
                continue
            for node in nodes:
                node_id = node.node_key.rsplit("::", 1)[-1]
                if node_id in index:
                    continue
                for explanation in (node.local_explanation, node.aggregate_explanation):
                    rules = _as_dict(explanation).get("business_rules")
                    if isinstance(rules, list) and rules:
                        index[node_id] = rules
                        break
        self._explanation_index = index
        return index

    def _interface_atom(
        self,
        snapshot_id: str,
        group_key: str,
        key: str,
        entry: dict[str, Any],
        node_id: str,
        member_name: str,
        rule: Any,
    ) -> dict[str, Any] | None:
        text = _rule_text(rule)
        normalized = normalize_rule_text(text)
        if not normalized:
            return None
        rule_type = _rule_field(rule, "rule_type", "type") or "business"
        identifier = hashlib.sha1(
            f"{snapshot_id}|interface|{normalized}|{rule_type}".encode("utf-8")
        ).hexdigest()[:16]
        file_path = entry.get("file_path") or ""
        return {
            "atom_id": identifier,
            "surface": "interface",
            "text": text,
            "normalized_text": normalized,
            "rule_type": rule_type,
            "condition": _rule_field(rule, "condition"),
            "failure_mode": _rule_field(rule, "failure_mode", "failure"),
            "groups": [group_key],
            "interface_keys": [key],
            "evidence": [
                {
                    "surface": "interface",
                    "name": entry.get("name") or "",
                    "qualified_name": entry.get("qualified_name") or "",
                    "module": group_key,
                    "file": file_path,
                    "line": entry.get("line") or 0,
                    "method": member_name,
                    "node_id": node_id,
                    "source_node": _rule_field(rule, "source_node", "node_key"),
                    "lines": _rule_lines(rule),
                }
            ],
        }

    # ---- explanation resolution -----------------------------------------

    def _explanations_for(self, snapshot_id: str, key: str) -> tuple[dict, dict]:
        if self.store is None:
            return {}, {}
        try:
            snapshots = self.store.list_snapshots_for_repository_snapshot(snapshot_id, key)
        except (AttributeError, OSError, ValueError):
            return {}, {}
        for snapshot in snapshots:
            node = self.store.get_node(snapshot.id, snapshot.entry_node_key)
            if node is None:
                continue
            aggregate = _as_dict(node.aggregate_explanation)
            local = _as_dict(node.local_explanation)
            if aggregate or local:
                return aggregate, local
        return {}, {}

    @staticmethod
    def _rules(aggregate: dict, local: dict) -> list[Any]:
        for explanation in (aggregate, local):
            rules = explanation.get("business_rules")
            if isinstance(rules, list) and rules:
                return rules
        return []

    # ---- atoms -----------------------------------------------------------

    def _atom(
        self, snapshot_id: str, group_key: str, key: str, endpoint: dict[str, Any], rule: Any
    ) -> dict[str, Any] | None:
        text = _rule_text(rule)
        normalized = normalize_rule_text(text)
        if not normalized:
            return None
        rule_type = _rule_field(rule, "rule_type", "type") or "business"
        identifier = hashlib.sha1(
            f"{snapshot_id}|{normalized}|{rule_type}".encode("utf-8")
        ).hexdigest()[:16]
        return {
            "atom_id": identifier,
            "surface": "api",
            "text": text,
            "normalized_text": normalized,
            "rule_type": rule_type,
            "condition": _rule_field(rule, "condition"),
            "failure_mode": _rule_field(rule, "failure_mode", "failure"),
            "groups": [group_key],
            "interface_keys": [key],
            "evidence": [
                {
                    "surface": "api",
                    "method": str(endpoint.get("method") or "").upper(),
                    "path": endpoint.get("path") or "",
                    "handler": endpoint.get("handler") or "",
                    "file": endpoint.get("file") or "",
                    "line": endpoint.get("line") or 0,
                    "source_node": _rule_field(rule, "source_node", "node_key"),
                    "lines": _rule_lines(rule),
                }
            ],
        }

    @staticmethod
    def _merge(target: dict[str, Any], incoming: dict[str, Any]) -> None:
        for field in ("groups", "interface_keys"):
            for value in incoming[field]:
                if value not in target[field]:
                    target[field].append(value)
        target["evidence"].extend(incoming["evidence"])

    @staticmethod
    def _attach_rules(
        interfaces: list[dict[str, Any]], atoms: dict[str, dict[str, Any]]
    ) -> None:
        for interface in interfaces:
            interface["rules"] = [atoms[atom_id] for atom_id in interface["atom_ids"]]

    # ---- integration contracts ------------------------------------------

    def _integrations(
        self, key: str, endpoint: dict[str, Any], aggregate: dict, local: dict
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for explanation in (aggregate, local):
            contracts = explanation.get("integration_contracts")
            if not isinstance(contracts, list):
                continue
            for contract in contracts:
                if not isinstance(contract, dict):
                    continue
                target = str(contract.get("target") or "").strip()
                if not target:
                    continue
                kind = _integration_kind(contract.get("kind"))
                identifier = hashlib.sha1(
                    f"{key}|{kind}|{target}|{contract.get('operation') or ''}".encode("utf-8")
                ).hexdigest()[:16]
                items.append(
                    {
                        "integration_id": identifier,
                        "kind": kind,
                        "scope": "cross_service" if kind in CROSS_SERVICE_KINDS else "resource",
                        "target": target,
                        "operation": str(contract.get("operation") or "").strip(),
                        "input_or_key": str(contract.get("input_or_key") or "").strip(),
                        "result_usage": str(contract.get("result_usage") or "").strip(),
                        "source_interface": key,
                        "method": str(endpoint.get("method") or "").upper(),
                        "path": endpoint.get("path") or "",
                        "handler": endpoint.get("handler") or "",
                        "file": endpoint.get("file") or "",
                        "line": endpoint.get("line") or 0,
                        "evidence_lines": _rule_lines(contract),
                    }
                )
            if items:
                break
        deduped: dict[str, dict[str, Any]] = {}
        for item in items:
            deduped.setdefault(item["integration_id"], item)
        return list(deduped.values())

    @staticmethod
    def _integration_summary(items: list[dict[str, Any]]) -> dict[str, Any]:
        by_kind: dict[str, int] = defaultdict(int)
        by_target: dict[str, int] = defaultdict(int)
        for item in items:
            by_kind[item["kind"]] += 1
            by_target[item["target"]] += 1
        return {
            "total": len(items),
            "cross_service_count": sum(1 for item in items if item["scope"] == "cross_service"),
            "by_kind": [
                {"kind": kind, "count": count} for kind, count in sorted(by_kind.items())
            ],
            "by_target": [
                {"target": target, "count": count}
                for target, count in sorted(by_target.items(), key=lambda item: (-item[1], item[0]))
            ],
            "items": sorted(
                items,
                key=lambda item: (item["scope"] != "cross_service", item["kind"], item["target"]),
            ),
        }

    # ---- group / service projections -------------------------------------

    def _groups(
        self, interfaces: list[dict[str, Any]], atoms: dict[str, dict[str, Any]], *, surface: str
    ) -> list[dict[str, Any]]:
        by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for interface in interfaces:
            by_group[interface["group_key"]].append(interface)
        groups = []
        for group_key in sorted(by_group):
            members = by_group[group_key]
            atom_ids = list(
                dict.fromkeys(atom_id for member in members for atom_id in member["atom_ids"])
            )
            group_atoms = [atoms[atom_id] for atom_id in atom_ids]
            groups.append(
                {
                    "group_key": group_key,
                    "surface": surface,
                    "kind": "resource" if surface == "api" else "module",
                    "interface_count": len(members),
                    "interfaces_with_rules": sum(1 for item in members if item["rule_count"]),
                    "rule_count": len(group_atoms),
                    "shared_rule_count": sum(
                        1 for atom in group_atoms if len(atom["interface_keys"]) >= 2
                    ),
                    "coverage": round(
                        sum(1 for item in members if item["rule_count"]) / len(members), 4
                    ),
                    "interfaces": [
                        {
                            "interface_key": item["interface_key"],
                            "label": item.get("label") or item.get("name") or item["interface_key"],
                            "kind": item.get("kind") or ("endpoint" if surface == "api" else "symbol"),
                            "method": item.get("method") or "",
                            "path": item.get("path") or "",
                            "name": item.get("name") or "",
                            "rule_count": item["rule_count"],
                        }
                        for item in sorted(members, key=lambda item: item["interface_key"])
                    ],
                    "rules": [
                        self._rule_payload(atom, "interface_keys") for atom in group_atoms
                    ],
                    "merge_candidates": [],
                    "conflicts": [],
                }
            )
        return groups

    def _service_projection(
        self, atoms: dict[str, dict[str, Any]], group_count: int
    ) -> dict[str, Any]:
        threshold = max(2, math.ceil(group_count * 0.5)) if group_count >= 2 else 1
        rules = []
        for atom in atoms.values():
            payload = self._rule_payload(atom, "groups")
            groups = len(set(atom["groups"]))
            if group_count >= 2 and groups >= threshold:
                role = "invariant"
            elif groups >= 2:
                role = "shared"
            else:
                role = "local"
            payload["role"] = role
            payload["group_count"] = groups
            rules.append(payload)
        rules.sort(key=lambda item: ({"invariant": 0, "shared": 1, "local": 2}[item["role"]], item["text"]))
        return {
            "rule_count": len(rules),
            "invariant_count": sum(1 for item in rules if item["role"] == "invariant"),
            "shared_rule_count": sum(1 for item in rules if item["role"] == "shared"),
            "local_rule_count": sum(1 for item in rules if item["role"] == "local"),
            "group_count": group_count,
            "invariant_threshold": threshold,
            "invariants": [item for item in rules if item["role"] == "invariant"],
            "rules": rules,
        }

    def synthesize_service(self, snapshot_id: str, surface: str = "all") -> dict[str, Any]:
        """Ask the model for service-level rules that cite existing atoms."""
        from .. import llm

        if not llm.is_available():
            raise RuntimeError("LLM is not configured")
        payload = self.build(snapshot_id)
        if surface == "api":
            source = (payload.get("service") or {}).get("rules") or []
        elif surface == "interface":
            source = ((payload.get("interface_surface") or {}).get("service") or {}).get("rules") or []
        else:
            source = (payload.get("service_all") or {}).get("rules") or []
        source = source[:120]
        if not source:
            raise ValueError("no rule atoms to synthesize")
        last_error: ValueError | None = None
        for _attempt in range(2):
            result = llm.synthesize_service_rules(source)
            if not result:
                last_error = ValueError("LLM did not return service rules")
                continue
            try:
                service_rules = self._parse_service_rules(result, source)
            except ValueError as error:
                last_error = error
                continue
            return {
                "snapshot_id": snapshot_id,
                "surface": surface,
                "source_rule_count": len(source),
                "service_rules": service_rules,
                "uncertainties": result.get("uncertainties") or [],
            }
        raise last_error or ValueError("LLM returned no valid service rules")

    @staticmethod
    def _parse_service_rules(result: dict, source: list[dict]) -> list[dict]:
        atom_by_id = {item["atom_id"]: item for item in source}
        valid_ids = set(atom_by_id)
        service_rules = []
        for item in result.get("service_rules") or []:
            if not isinstance(item, dict):
                continue
            cited = {str(atom_id) for atom_id in (item.get("source_rule_ids") or [])
                     if isinstance(atom_id, str)}
            if not cited or not cited <= valid_ids:
                raise ValueError("service rule must cite existing source_rule_ids")
            groups = sorted(
                {
                    group
                    for atom_id in cited
                    for group in (atom_by_id[atom_id].get("groups") or [])
                }
            )
            # Do not let the model relabel a single-group rule as an
            # invariant: the deterministic group span decides the kind.
            kind = "invariant" if len(groups) >= 2 else "capability"
            service_rules.append(
                {
                    "statement": str(item.get("statement") or "").strip(),
                    "rule_type": str(item.get("rule_type") or "business"),
                    "kind": kind,
                    "groups": groups,
                    "source_rule_ids": sorted(cited),
                    "rationale": str(item.get("rationale") or "").strip(),
                }
            )
        if not service_rules:
            raise ValueError("LLM returned no valid service rules")
        return service_rules

    def _summary(
        self, interfaces: list[dict[str, Any]], atoms: dict[str, dict[str, Any]],
        groups: list[dict[str, Any]],
    ) -> dict[str, Any]:
        covered = sum(1 for item in interfaces if item["rule_count"])
        return {
            "interface_count": len(interfaces),
            "interfaces_with_rules": covered,
            "rule_count": len(atoms),
            "group_count": len(groups),
            "shared_rule_count": sum(
                1 for atom in atoms.values() if len(atom["interface_keys"]) >= 2
            ),
            "coverage": round(covered / len(interfaces), 4) if interfaces else 0.0,
        }

    @staticmethod
    def _rule_payload(atom: dict[str, Any], shared_key: str = "interface_keys") -> dict[str, Any]:
        return {
            "atom_id": atom["atom_id"],
            "surface": atom.get("surface") or "api",
            "text": atom["text"],
            "rule_type": atom["rule_type"],
            "condition": atom["condition"],
            "failure_mode": atom["failure_mode"],
            "role": "shared" if len(atom[shared_key]) >= 2 else "local",
            "groups": atom["groups"],
            "source_interfaces": atom["interface_keys"],
            "evidence": atom["evidence"],
        }

    def merge_candidate(self, snapshot_id: str, candidate_id: str) -> dict[str, Any]:
        """Ask the model for one canonical rule, enforcing both source ids."""
        from .. import llm

        if not llm.is_available():
            raise RuntimeError("LLM is not configured")
        payload = self.build(snapshot_id)
        candidate = next(
            (
                item for item in (payload.get("quality") or {}).get("merge_candidates") or []
                if item.get("candidate_id") == candidate_id
            ),
            None,
        )
        if candidate is None:
            raise ValueError("merge candidate not found")
        merged = llm.merge_rule_pair(candidate["atom_a"], candidate["atom_b"])
        if not merged:
            raise ValueError("LLM did not return a merge suggestion")
        required = {
            candidate["atom_a"].get("atom_id"),
            candidate["atom_b"].get("atom_id"),
        }
        cited = {
            str(atom_id) for atom_id in (merged.get("source_atom_ids") or [])
            if isinstance(atom_id, str)
        }
        if not required <= cited:
            raise ValueError("merge suggestion must cite both source_atom_ids")
        return {
            "candidate_id": candidate_id,
            "merged_text": str(merged.get("merged_text") or "").strip(),
            "rule_type": str(merged.get("rule_type") or candidate["rule_type"]),
            "condition": str(merged.get("condition") or "").strip(),
            "failure_mode": str(merged.get("failure_mode") or "").strip(),
            "rationale": str(merged.get("rationale") or "").strip(),
            "source_atom_ids": sorted(required),
        }

    # ---- quality: merge candidates + conflicts ---------------------------

    def _quality(
        self,
        surfaces: list[tuple[str, list[dict[str, Any]], dict[str, dict[str, Any]]]],
        statuses: dict[str, str],
    ) -> dict[str, Any]:
        candidates: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        seen_candidates: set[tuple[str, str, str]] = set()
        seen_conflicts: set[tuple[str, str, str]] = set()
        for surface, groups, atoms in surfaces:
            by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for atom in atoms.values():
                for group_key in atom["groups"]:
                    by_group[group_key].append(atom)
            for group in groups:
                group_atoms = by_group.get(group["group_key"], [])[:200]
                group_candidates, group_conflicts = self._analyze_group(
                    surface, group["group_key"], group_atoms, statuses,
                    seen_candidates, seen_conflicts,
                )
                group["merge_candidates"] = group_candidates
                group["conflicts"] = group_conflicts
                candidates.extend(group_candidates)
                conflicts.extend(group_conflicts)
        return {
            "merge_candidates": candidates[:200],
            "conflicts": conflicts[:200],
            "summary": {
                "merge_candidate_count": len(candidates),
                "conflict_count": len(conflicts),
            },
        }

    def _analyze_group(
        self, surface: str, group_key: str, atoms: list[dict[str, Any]],
        statuses: dict[str, str], seen_candidates: set[tuple[str, str, str]],
        seen_conflicts: set[tuple[str, str, str]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        candidates: list[dict[str, Any]] = []
        conflicts: list[dict[str, Any]] = []
        for index, left in enumerate(atoms):
            for right in atoms[index + 1:]:
                if left["rule_type"] != right["rule_type"]:
                    continue
                if left["normalized_text"] == right["normalized_text"]:
                    continue
                pair = tuple(sorted((left["atom_id"], right["atom_id"])))
                conflict = self._conflict_between(left, right)
                if conflict is not None:
                    key = (surface, pair[0], pair[1])
                    if key in seen_conflicts:
                        continue
                    seen_conflicts.add(key)
                    conflict_id = hashlib.sha1(
                        f"{surface}|{pair[0]}|{pair[1]}|{conflict['kind']}".encode("utf-8")
                    ).hexdigest()[:16]
                    conflicts.append(
                        {
                            "conflict_id": conflict_id,
                            "surface": surface,
                            "group_key": group_key,
                            "kind": conflict["kind"],
                            "subject": conflict.get("subject") or "",
                            "detail": conflict["detail"],
                            "status": statuses.get(conflict_id, "open"),
                            "atom_a": self._rule_payload(left),
                            "atom_b": self._rule_payload(right),
                        }
                    )
                    continue
                similarity = _similarity(left["normalized_text"], right["normalized_text"])
                if similarity < MERGE_SIMILARITY:
                    continue
                key = (surface, pair[0], pair[1])
                if key in seen_candidates:
                    continue
                seen_candidates.add(key)
                candidate_id = hashlib.sha1(
                    f"{surface}|{pair[0]}|{pair[1]}".encode("utf-8")
                ).hexdigest()[:16]
                candidates.append(
                    {
                        "candidate_id": candidate_id,
                        "surface": surface,
                        "group_key": group_key,
                        "similarity": round(similarity, 3),
                        "rule_type": left["rule_type"],
                        "reason": "normalized_text_similarity",
                        "atom_a": self._rule_payload(left),
                        "atom_b": self._rule_payload(right),
                    }
                )
        return candidates, conflicts

    @staticmethod
    def _conflict_between(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any] | None:
        left_bounds, right_bounds = _bounds(left["text"]), _bounds(right["text"])
        if left_bounds and right_bounds:
            left_base = normalize_rule_text(_BOUND.sub("", left["text"]))
            right_base = normalize_rule_text(_BOUND.sub("", right["text"]))
            if _similarity(left_base, right_base) >= CONFLICT_CONTEXT_SIMILARITY:
                for left_bound in left_bounds:
                    for right_bound in right_bounds:
                        if _bounds_conflict(left_bound, right_bound):
                            return {
                                "kind": "numeric_bound",
                                "subject": left_base[:120],
                                "detail": (
                                    f"`{left_bound[0]} {left_bound[1]:g}` 与 "
                                    f"`{right_bound[0]} {right_bound[1]:g}` 无法同时满足"
                                ),
                            }

        left_negative, left_positive = _polarity(left["text"])
        right_negative, right_positive = _polarity(right["text"])
        if (left_negative and right_positive) or (left_positive and right_negative):
            if _similarity(_strip_markers(left["text"]), _strip_markers(right["text"])) >= 0.6:
                return {
                    "kind": "negation",
                    "subject": _strip_markers(left["text"])[:120],
                    "detail": "一条规则允许，另一条规则禁止同一业务行为",
                }

        left_condition = normalize_rule_text(left.get("condition") or "")
        right_condition = normalize_rule_text(right.get("condition") or "")
        left_failure = normalize_rule_text(left.get("failure_mode") or "")
        right_failure = normalize_rule_text(right.get("failure_mode") or "")
        if (
            left_condition and left_condition == right_condition
            and left_failure and right_failure and left_failure != right_failure
        ):
            return {
                "kind": "failure_mode",
                "subject": left_condition,
                "detail": f"相同条件 `{left_condition}` 对应不同失败模式",
            }
        return None

    @staticmethod
    def _digest(
        api_atoms: dict[str, dict[str, Any]], interface_atoms: dict[str, dict[str, Any]],
        integrations: list[dict[str, Any]],
    ) -> str:
        payload = {
            "version": RULE_MAP_VERSION,
            "api_atoms": sorted(api_atoms),
            "interface_atoms": sorted(interface_atoms),
            "integrations": sorted(item["integration_id"] for item in integrations),
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
