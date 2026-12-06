"""Snapshot-only single-repository query use cases."""

from __future__ import annotations

import json

from codeevolution.analysis.knowledge.api_contract import ApiContractExtractor
from codeevolution.analysis.knowledge.node_rule import SnapshotNodeRuleService
from codeevolution.analysis.knowledge.public_members import class_members
from codeevolution.analysis.knowledge.python_accessors import accessor_index
from codeevolution.infrastructure.snapshot_bundle_resolver import (
    RepositorySnapshotHandle,
    SnapshotBundleResolver,
)


class SnapshotQueryService:
    """Project immutable facts and graph data from one published Snapshot.

    No method accepts a repository path or consults the registry; this is the
    boundary that makes deleting a registered checkout safe for historical
    reads.
    """

    def __init__(self, resolver: SnapshotBundleResolver):
        self.resolver = resolver
        # Read-boundary projections re-render legacy sequence diagrams.  The
        # renderer is deterministic for a frozen snapshot, so keep its output
        # in memory instead of rebuilding it on every knowledge read.
        self._sequence_cache: dict[tuple[str, str, str], str] = {}

    def open(self, snapshot_id: str, *, member_id: str | None = None) -> RepositorySnapshotHandle:
        return self.resolver.open(snapshot_id, member_id=member_id)

    def view_snapshot(self, view_id: str, snapshot_id: str) -> str:
        view = self.resolver.store.get_view(view_id)
        if view is None:
            raise KeyError(view_id)
        if not any(item.snapshot_id == snapshot_id for item in view.members):
            raise ValueError("snapshot_view_mismatch")
        return snapshot_id

    def view_knowledge(self, view_id: str, *, member_id: str | None = None) -> dict:
        view = self.resolver.store.get_view(view_id)
        if view is None:
            raise KeyError(view_id)
        selected = [item for item in view.members if member_id is None or item.member_id == member_id]
        if member_id is not None and not selected:
            raise ValueError("member is not part of view")
        reports = []
        unavailable = []
        for item in selected:
            if item.snapshot_id is None:
                unavailable.append({"member_id": item.member_id, "availability": item.availability.value})
                continue
            report = self.knowledge(item.snapshot_id)
            report["member_id"] = item.member_id
            report["repository_snapshot_id"] = item.snapshot_id
            reports.append(report)
        if member_id is not None:
            return reports[0] if reports else {"member_id": member_id, "availability": unavailable[0]["availability"]}
        from .knowledge_service import merge_knowledge_reports
        merged = merge_knowledge_reports([(item["member_id"], item) for item in reports]) if reports else {"repositories": []}
        merged["view_id"] = view_id
        merged["view_digest"] = view.digest
        merged["unavailable_members"] = unavailable
        return merged

    def knowledge(self, snapshot_id: str, *, section: str | None = None) -> dict:
        with self.open(snapshot_id) as handle:
            facts = handle.snapshot.facts
            if facts is None:
                raise RuntimeError("snapshot facts are unavailable")
            # Repository-wide business descriptions/rules were retired; old
            # immutable snapshots may still carry their disabled placeholder.
            facts = {
                key: value
                for key, value in facts.items()
                if key not in {"business_descriptions", "business_rules"}
            }
            # Older immutable snapshots predate ApiEndpoint.node_id.  Their
            # call_chain already records the entry CodeGraph id, so project it
            # at the read boundary without mutating the historical facts.
            facts = _project_api_node_ids(facts)
            # Snapshots published before frontend-page extraction have no
            # page facts; project them from the bundle's frozen sources so
            # every consumer (terms included) sees the same page set.
            facts = self._with_frontend_pages(handle, facts)
            # Page-to-API attribution derives from the frozen sources plus the
            # frozen CodeGraph import edges, so it can also be projected at
            # the read boundary for snapshots published before this existed.
            facts = self._with_page_api_map(handle, facts)
            # Module topology is a pure function of the frozen CodeGraph, so an
            # extractor that changed after this snapshot was published can be
            # projected at the read boundary rather than republishing facts.
            facts = self._with_module_topology(handle, facts)
            # Heat maps persisted before the call-graph fix ranked type nodes.
            # The call graph is frozen in the snapshot, so recompute at read.
            facts = self._with_heat_map(handle, facts)
            # Older snapshots matched config keys by name substrings; rebuild
            # from real read sites when the frozen payload predates this.
            facts = self._with_config_consumption(handle, facts)
            # Dependency inventory now reads configuration and build manifests
            # as well as imports; rebuild the older facts from frozen sources.
            facts = self._with_external_dependencies(handle, facts)
            facts = self._with_interface_contract(handle, facts)
            # ADR files live outside the frozen source manifest, so snapshots
            # published before this dimension existed cannot be projected.
            # Serve a stable empty report rather than failing the section.
            facts = self._with_adr(facts)
            if section is None:
                # API contracts were historically persisted with only the
                # first 100 endpoints.  Keep the normal knowledge boundary
                # complete so every consumer (dashboard, batch jobs, views,
                # and topology) sees the same endpoint set.
                api_contract = self._complete_api_contract(handle, facts)
                return {**facts, "api_contract": api_contract}
            aliases = {"deps": "external_dependencies", "auth": "authorization_model", "layers": "layer_violations", "config": "config_consumption", "api": "api_contract", "adr": "adr", "interface": "interface_contract", "modules": "module_topology", "entities": "core_entities", "heatmap": "heat_map", "pages": "page_api_map", "errors": "error_catalog", "states": "state_machines"}
            key = aliases.get(section, section)
            if key not in facts:
                raise KeyError(section)
            if key == "api_contract":
                return {key: self._complete_api_contract(handle, facts)}
            return {key: facts[key]}

    def _with_frontend_pages(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        existing = facts.get("frontend_pages")
        if isinstance(existing, dict) and existing.get("pages"):
            return facts
        from codeevolution.analysis.knowledge.frontend_pages import FrontendPageExtractor

        try:
            pages = FrontendPageExtractor(handle.sources).extract()
        except Exception:
            return facts
        if not pages:
            return facts
        return {**facts, "frontend_pages": {"page_count": len(pages), "pages": pages}}

    def _with_page_api_map(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        """Project page-to-API attribution from the frozen frontend sources."""
        from codeevolution.analysis.knowledge.page_api_map import (
            PAGE_API_MAP_VERSION,
            extract_page_api_calls,
        )

        existing = facts.get("page_api_map")
        if isinstance(existing, dict) and existing.get("version") == PAGE_API_MAP_VERSION:
            return facts
        pages = (facts.get("frontend_pages") or {}).get("pages")
        if not pages:
            return facts
        endpoints = (facts.get("api_contract") or {}).get("endpoints")
        if not isinstance(endpoints, list):
            endpoints = []
        try:
            graph_edges = handle.graph.module_import_edges()
        except Exception:
            graph_edges = ()
        try:
            result = extract_page_api_calls(handle.sources, pages, endpoints, graph_edges)
        except Exception:
            return facts
        if not result.get("pages"):
            return facts
        return {**facts, "page_api_map": result}

    def _with_module_topology(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        """Serve the current module topology for an older snapshot's report.

        The layout and its coupling derive only from the frozen CodeGraph, so
        the current extractor can answer for a snapshot published by an earlier
        one without touching the immutable facts.  A report already carrying
        the current ``MODULE_TOPOLOGY_VERSION`` is returned untouched.

        An LLM business taxonomy -- when one was requested for this snapshot --
        outranks both the stored report and the deterministic classifier.
        """
        from codeevolution.analysis.knowledge.module_topology import (
            MODULE_TOPOLOGY_VERSION,
            ModuleTopologyExtractor,
            serialize_module_topology,
        )

        record = self._business_taxonomy(getattr(handle.snapshot, "id", ""))
        existing = facts.get("module_topology")
        if (
            isinstance(existing, dict)
            and existing.get("version") == MODULE_TOPOLOGY_VERSION
            and not record
        ):
            return facts
        try:
            taxonomy = (record or {}).get("payload") or None
            topology = ModuleTopologyExtractor(handle.graph).extract(taxonomy=taxonomy)
        except Exception:
            return facts
        if not topology.modules:
            return facts
        serialized = serialize_module_topology(topology)
        if record:
            serialized["taxonomy"] = {
                "model": record.get("model", ""),
                "prompt_version": record.get("prompt_version", ""),
                "created_at": record.get("created_at", ""),
                "stats": self._taxonomy_stats((taxonomy or {}).get("stats"), serialized["modules"]),
                "issues": (taxonomy or {}).get("issues", []),
            }
        return {**facts, "module_topology": serialized}

    def _with_adr(self, facts: dict) -> dict:
        from codeevolution.analysis.knowledge.adr import empty_adr_report

        existing = facts.get("adr")
        if isinstance(existing, dict) and existing.get("version"):
            return facts
        return {**facts, "adr": empty_adr_report("snapshot predates ADR extraction")}

    def _with_heat_map(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        from codeevolution.analysis.knowledge.heatmap import HEATMAP_VERSION

        existing = facts.get("heat_map")
        if isinstance(existing, dict) and existing.get("version") == HEATMAP_VERSION:
            return facts
        from codeevolution.knowledge import KnowledgeExtractor

        try:
            extractor = KnowledgeExtractor(handle.graph, handle.sources)
            # handle.sources is the frozen source inventory, so Python
            # @property/accessor evidence is reproducible without the checkout.
            heat_map = KnowledgeExtractor._serialize_heat_map(extractor.extract_heat_map())
        except Exception:
            return facts
        return {**facts, "heat_map": heat_map}

    def _with_config_consumption(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        from codeevolution.analysis.knowledge.config_usage import CONFIG_USAGE_VERSION

        existing = facts.get("config_consumption")
        if isinstance(existing, dict) and existing.get("version") == CONFIG_USAGE_VERSION:
            return facts
        from codeevolution.knowledge import KnowledgeExtractor

        try:
            extractor = KnowledgeExtractor(handle.graph, handle.sources)
            # handle.sources is the frozen source inventory, so Python
            # @property/accessor evidence is reproducible without the checkout.
            config = KnowledgeExtractor._serialize_config_consumption(
                extractor.extract_config_consumption()
            )
        except Exception:
            return facts
        return {**facts, "config_consumption": config}

    def _with_external_dependencies(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        from codeevolution.analysis.knowledge.dependencies import DEPENDENCY_INVENTORY_VERSION

        existing = facts.get("external_dependencies")
        if (
            isinstance(existing, dict)
            and existing.get("version") == DEPENDENCY_INVENTORY_VERSION
        ):
            return facts
        from codeevolution.knowledge import KnowledgeExtractor

        try:
            extractor = KnowledgeExtractor(handle.graph, handle.sources)
            # handle.sources is the frozen source inventory, so Spring Boot
            # application.yml/pom.xml evidence is reproducible without the
            # live checkout.
            dependencies = KnowledgeExtractor._serialize_external_deps(
                extractor.extract_external_dependencies()
            )
        except Exception:
            return facts
        return {**facts, "external_dependencies": dependencies}

    def _with_interface_contract(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        """Public interface surface derives purely from the frozen CodeGraph,
        so snapshots published before this extractor existed are projected at
        the read boundary without touching the immutable facts."""
        from codeevolution.analysis.knowledge.interface_contract import INTERFACE_VERSION
        from codeevolution.analysis.knowledge.interface_policy import (
            InterfacePolicy,
            builtin_policy,
        )

        policy = self._interface_policy(facts)
        signature = _policy_signature(policy)
        existing = facts.get("interface_contract")
        if (
            isinstance(existing, dict)
            and existing.get("version") == INTERFACE_VERSION
            and existing.get("policy_digest") == signature
        ):
            return facts
        from codeevolution.knowledge import KnowledgeExtractor

        try:
            extractor = KnowledgeExtractor(handle.graph, handle.sources)
            # handle.sources is the frozen source inventory, so Python
            # @property/accessor evidence is reproducible without the checkout.
            interface = KnowledgeExtractor._serialize_interface(
                extractor.extract_interface_contract(policy)
            )
            interface["policy_digest"] = signature
            interface["policy"] = policy.to_dict()
        except Exception:
            return facts
        return {**facts, "interface_contract": interface}

    def _interface_policy(self, facts: dict):
        """The exclusion policy that governs this snapshot's public surface.

        The declaration is frozen into ``facts`` at analysis time, so historical
        reads stay deterministic after the checkout is gone or the file is
        edited.  Snapshots published before the policy existed fall back to the
        built-in default, which is exactly the previously hardcoded rule.
        """
        from codeevolution.analysis.knowledge.interface_policy import (
            InterfacePolicy,
            builtin_policy,
        )

        frozen = facts.get("interface_policy")
        if isinstance(frozen, dict):
            try:
                return InterfacePolicy.from_dict(frozen, origin="snapshot")
            except ValueError:
                return builtin_policy()
        return builtin_policy()

    @staticmethod
    def _taxonomy_stats(stored: dict | None, modules: list[dict]) -> dict:
        """Recount a stored taxonomy against the modules actually served.

        The stored numbers describe the file inventory at classification time.
        The topology filter (tests, generated files) can change since then, so
        the counters are recomputed instead of reporting a total the tree no
        longer contains.
        """
        stats = dict(stored or {})
        total = sum(len(module.get("files") or []) for module in modules)
        unclassified = sum(
            len(module.get("files") or [])
            for module in modules
            if module["id"].startswith("shared/unclassified")
        )
        stats["file_count"] = total
        stats["assigned_count"] = total - unclassified
        stats["unclassified_count"] = unclassified
        stats["domain_count"] = sum(1 for module in modules if module["kind"] == "domain")
        stats["entity_count"] = sum(1 for module in modules if module["kind"] == "entity")
        return stats

    def module_evidence(self, snapshot_id: str, module_id: str) -> dict:
        """Files and declared symbols behind one module.

        A module name is a claim; the files and the classes/functions they
        declare are the evidence a reviewer checks it against.  Symbol lookup is
        kept off the topology payload because a repository has thousands of
        them and only the expanded module is ever inspected.
        """
        from codeevolution.analysis.knowledge.module_topology import ModuleTopologyExtractor

        record = self._business_taxonomy(snapshot_id)
        with self.open(snapshot_id) as handle:
            topology = ModuleTopologyExtractor(handle.graph).extract(
                taxonomy=(record or {}).get("payload") or None
            )
            node = next((item for item in topology.modules if item["id"] == module_id), None)
            if node is None:
                raise KeyError(module_id)
            paths = self._module_files(topology.modules, module_id)
            symbols, method_counts = self._file_symbols(handle.graph)
        return {
            "module_id": module_id,
            "file_count": len(paths),
            "files": [
                {
                    "path": path,
                    "symbols": symbols.get(path, []),
                    "method_count": method_counts.get(path, 0),
                }
                for path in paths
            ],
        }

    @staticmethod
    def _module_files(modules: list[dict], module_id: str) -> list[str]:
        paths: set[str] = set()
        for module in modules:
            key = module["id"]
            if key == module_id or module_id == "." or key.startswith(module_id + "/"):
                paths.update(module.get("files") or [])
        return sorted(paths)

    @staticmethod
    def _file_symbols(graph) -> tuple[dict[str, list[dict]], dict[str, int]]:
        """Declared classes/functions per file, plus a method count.

        Methods are folded into their class: listing 1,100 of them would bury
        the evidence instead of supporting it.
        """
        getter = getattr(graph, "file_symbols", None)
        if not callable(getter):
            return {}, {}
        symbols: dict[str, list[dict]] = {}
        methods: dict[str, int] = {}
        for row in getter() or []:
            kind = str(row.get("kind") or "")
            path = str(row.get("file_path") or "")
            name = str(row.get("name") or "")
            if not path or not name:
                continue
            if name.startswith("_"):
                # Private helpers are implementation detail, not the public
                # surface a reviewer uses to recognise what the module does.
                continue
            if kind == "method":
                methods[path] = methods.get(path, 0) + 1
            elif kind in {"class", "function", "component"}:
                symbols.setdefault(path, []).append({"name": name, "kind": kind})
        return symbols, methods

    def _business_taxonomy(self, snapshot_id: str) -> dict | None:
        if not snapshot_id:
            return None
        store = getattr(self.resolver, "store", None)
        getter = getattr(store, "get_business_taxonomy", None)
        if not callable(getter):
            return None
        try:
            return getter(snapshot_id)
        except Exception:
            return None

    def api_contract(self, snapshot_id: str) -> dict:
        """Return the complete API contract, including legacy-truncated facts.

        Older published reports intentionally retained only the first 100
        endpoints for the dashboard payload.  The frozen CodeGraph still has
        the complete route data, so exports must rebuild the contract from the
        snapshot graph when the persisted count is larger than that list.
        """
        with self.open(snapshot_id) as handle:
            facts = handle.snapshot.facts
            if facts is None:
                raise RuntimeError("snapshot facts are unavailable")
            return self._complete_api_contract(handle, facts)

    def node_rules(self, snapshot_id: str) -> list[dict]:
        """Current per-node business rules generated for one snapshot.

        Phase 2 of the rule map reads these as an interface-rule source; a
        snapshot without any generated node rules simply yields an empty list.
        """
        store = getattr(self.resolver, "store", None)
        getter = getattr(store, "list_current_rules", None)
        if not callable(getter):
            return []
        try:
            return getter(rule_kind="node", snapshot_id=snapshot_id)
        except (KeyError, OSError, RuntimeError, ValueError):
            return []

    def interface_contract(self, snapshot_id: str) -> dict:
        """Return the classified public surface for an SDK/library snapshot."""
        with self.open(snapshot_id) as handle:
            facts = handle.snapshot.facts
            if facts is None:
                raise RuntimeError("snapshot facts are unavailable")
            return self._with_interface_contract(handle, facts)["interface_contract"]

    def interface_contract_export(self, snapshot_id: str, explanation_store=None) -> list[dict]:
        """Per-entry contract facts for the Markdown/JSON exporter.

        The section payload stays lean; the export adds each entry's direct
        downstream calls (the contract's "what does it hand off to" evidence),
        the public methods a class exposes, and the interface-level feature
        explanation / business description / business rules already available
        from call-chain node explanations and generated node rules.
        """
        with self.open(snapshot_id) as handle:
            facts = handle.snapshot.facts
            if facts is None:
                raise RuntimeError("snapshot facts are unavailable")
            facts = self._with_interface_contract(handle, facts)
            contract = facts["interface_contract"]
            node_rules = _node_rule_index(self.node_rules(snapshot_id))
            explanation_nodes = _interface_explanation_index(explanation_store, snapshot_id)
            entries = []
            for entry in contract.get("entries") or []:
                node_id = entry.get("node_id") or ""
                calls: list[dict] = []
                if node_id:
                    try:
                        rows = handle.graph.get_callee_rows(node_id, limit=20)
                    except Exception:
                        rows = []
                    calls = [
                        {
                            "name": row.get("name") or "",
                            "qualified_name": row.get("qualified_name") or "",
                            "file": row.get("file_path") or "",
                            "line": row.get("start_line") or 0,
                            "call_line": row.get("call_line") or 0,
                        }
                        for row in rows
                    ]
                members: list[dict] = []
                if entry.get("kind") == "class" and entry.get("qualified_name"):
                    try:
                        symbols = handle.graph.symbols_in_file(entry["file_path"])
                    except Exception:
                        symbols = []
                    members = [
                        {
                            "name": row.get("name") or "",
                            "signature": row.get("signature") or "",
                            "line": row.get("start_line") or 0,
                        }
                        for row in class_members(
                            symbols, entry["qualified_name"], accessor_index(getattr(handle, "sources", None))
                        )
                    ][:50]
                entries.append(
                    {
                        **entry,
                        "calls": calls,
                        "members": members,
                        **_interface_entry_details(handle, entry, node_rules, explanation_nodes),
                    }
                )
            return entries

    def _complete_api_contract(self, handle: RepositorySnapshotHandle, facts: dict) -> dict:
        projected = _project_api_node_ids(facts)
        api = projected.get("api_contract") or {}
        endpoints = api.get("endpoints") if isinstance(api, dict) else None
        expected_count = api.get("endpoint_count", 0) if isinstance(api, dict) else 0
        if isinstance(endpoints, list) and len(endpoints) >= expected_count:
            return self._with_api_sequence(handle, api)

        contract = ApiContractExtractor(handle.graph).extract()
        serialized = [_serialize_api_endpoint(item) for item in contract.endpoints]
        # Preserve fields captured in the historical report (notably frontend
        # callers) when a legacy endpoint is rebuilt from the frozen graph.
        previous_by_key = {
            _api_endpoint_key(item): item
            for item in endpoints or []
            if isinstance(item, dict)
        }
        merged = []
        for item in serialized:
            previous = previous_by_key.get(_api_endpoint_key(item), {})
            combined = {**previous, **item}
            if not item.get("frontend_callers") and previous.get("frontend_callers"):
                combined["frontend_callers"] = previous["frontend_callers"]
            merged.append(combined)
        return {
            "endpoint_count": len(merged),
            "endpoints": merged,
            "resource_groups": {
                name: [
                    {"method": item.method, "path": item.path, "handler": item.handler_name}
                    for item in items
                ]
                for name, items in contract.resource_groups.items()
            },
        }

    def _with_api_sequence(self, handle: RepositorySnapshotHandle, api: dict) -> dict:
        """Project class-aware sequence diagrams for older snapshots.

        The diagram is a pure function of the frozen call chain, class
        containment and call edges, so an extractor change can be served
        without republishing the immutable facts.  Endpoints whose diagram
        already carries the current marker are left untouched.
        """
        from ..domain.sequence import is_current_sequence, render_api_sequence_diagrams

        endpoints = api.get("endpoints") if isinstance(api, dict) else None
        if not isinstance(endpoints, list) or not endpoints:
            return api
        graph = getattr(handle, "graph", None)
        if graph is None or not hasattr(graph, "call_chain_owners"):
            return api

        chains: dict[int, tuple[str, list[dict]]] = {}
        rendered: dict[int, str] = {}
        cache = getattr(self, "_sequence_cache", None)
        if cache is None:
            cache = self._sequence_cache = {}
        snapshot_id = str(getattr(getattr(handle, "snapshot", None), "id", ""))
        for index, endpoint in enumerate(endpoints):
            if not isinstance(endpoint, dict):
                continue
            if is_current_sequence(endpoint.get("call_chain_mermaid")):
                continue
            chain = [
                node
                for node in endpoint.get("call_chain") or []
                if isinstance(node, dict) and node.get("id")
            ]
            if not chain:
                continue
            entry = str(endpoint.get("node_id") or chain[0]["id"])
            cache_key = (snapshot_id, _api_endpoint_key(endpoint), entry)
            cached = cache.get(cache_key)
            if cached is not None:
                rendered[index] = cached
            else:
                chains[index] = (entry, chain)
        if chains:
            try:
                missing = render_api_sequence_diagrams(graph, chains)
            except Exception:
                missing = {}
            for index, text in missing.items():
                entry = chains[index][0]
                cache_key = (snapshot_id, _api_endpoint_key(endpoints[index]), entry)
                cache[cache_key] = text
            rendered.update(missing)
        if not rendered:
            return api
        updated = list(endpoints)
        for index, text in rendered.items():
            updated[index] = {**endpoints[index], "call_chain_mermaid": text}
        return {**api, "endpoints": updated}

    def call_tree_children(self, snapshot_id: str, node_id: str) -> dict:
        with self.open(snapshot_id) as handle:
            return _children(handle, node_id)

    def node_rule_context(self, snapshot_id: str, node_id: str) -> dict | None:
        with self.open(snapshot_id) as handle:
            return SnapshotNodeRuleService().resolve(handle, node_id)


def _children(handle: RepositorySnapshotHandle, node_id: str) -> dict:
    node = handle.graph.get_function_by_id(node_id)
    if node is None:
        return {"repository_snapshot_id": handle.snapshot.id, "root": None, "children": [], "truncated": False}
    rows = handle.graph.get_callee_rows(node_id, 200)
    children = [{
        "type": "func", "id": row.get("id"), "node_id": row.get("id"),
        "repository_snapshot_id": handle.snapshot.id, "name": row.get("name"),
        "qualified_name": row.get("qualified_name"), "kind": row.get("kind"),
        "file": row.get("file_path"), "line": row.get("start_line"),
        "call_line": row.get("call_line"), "signature": row.get("signature"), "expandable": True,
    } for row in rows[:60]]
    return {
        "repository_snapshot_id": handle.snapshot.id,
        "root": {"id": node.node_id, "node_id": node.node_id, "name": node.name,
                 "qualified_name": node.qualified_name, "file": node.file_path,
                 "line": node.start_line},
        "children": children, "truncated": len(rows) > 60,
    }


def _project_api_node_ids(facts: dict) -> dict:
    api = facts.get("api_contract")
    if not isinstance(api, dict) or not isinstance(api.get("endpoints"), list):
        return facts
    endpoints = []
    changed = False
    for endpoint in api["endpoints"]:
        if not isinstance(endpoint, dict) or endpoint.get("node_id"):
            endpoints.append(endpoint)
            continue
        chain = endpoint.get("call_chain")
        entry_id = chain[0].get("id") if isinstance(chain, list) and chain and isinstance(chain[0], dict) else None
        if entry_id:
            endpoints.append({**endpoint, "node_id": entry_id})
            changed = True
        else:
            endpoints.append(endpoint)
    if not changed:
        return facts
    return {**facts, "api_contract": {**api, "endpoints": endpoints}}


def _serialize_api_endpoint(endpoint) -> dict:
    """Use the stable report shape when serializing a freshly rebuilt contract."""
    return {
        "method": endpoint.method,
        "path": endpoint.path,
        "handler": endpoint.handler_name,
        "node_id": endpoint.node_id,
        "file": endpoint.file_path,
        "line": endpoint.line,
        "params": endpoint.params,
        "return_type": endpoint.return_type,
        "request_headers": endpoint.request_headers,
        "query_params": endpoint.query_params,
        "path_params": endpoint.path_params,
        "request_body": endpoint.request_body,
        "response_body": endpoint.response_body,
        "call_chain": endpoint.call_chain,
        "call_chain_mermaid": endpoint.call_chain_mermaid,
        "frontend_callers": endpoint.frontend_callers,
    }


def _api_endpoint_key(endpoint: dict) -> str:
    return "|".join(
        (
            str(endpoint.get("method") or "").upper(),
            str(endpoint.get("path") or ""),
            str(endpoint.get("handler") or ""),
        )
    )


def _json_dict(value) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _node_rule_index(rows) -> dict[str, dict]:
    """Node-rule results keyed by the node id embedded in ``subject_key``."""
    index: dict[str, dict] = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        node_id = str(row.get("subject_key") or "").rsplit("::", 1)[-1]
        result = _json_dict(row.get("result"))
        if not node_id or not result:
            continue
        index[node_id] = {
            "rules": result.get("business_rules") or [],
            "description": result.get("business_purpose_zh")
            or result.get("business_purpose_en")
            or "",
        }
    return index


def _interface_explanation_index(store, snapshot_id: str) -> dict[str, dict]:
    """Local explanation nodes keyed by graph node id for one snapshot."""
    if store is None:
        return {}
    index: dict[str, dict] = {}
    try:
        snapshots = store.list_snapshots_for_repository_snapshot(snapshot_id)
    except (AttributeError, OSError, ValueError):
        return {}
    for snapshot in snapshots:
        try:
            nodes = store.list_nodes(snapshot.id)
        except (AttributeError, OSError, ValueError):
            continue
        for node in nodes:
            node_id = node.node_key.rsplit("::", 1)[-1]
            if node_id in index:
                continue
            local = _json_dict(node.local_explanation)
            if local:
                index[node_id] = local
    return index


def _entry_node_ids(handle, entry: dict) -> list[tuple[str, str]]:
    """Graph nodes that carry an interface entry's business behaviour."""
    nodes: list[tuple[str, str]] = []
    qualified = entry.get("qualified_name") or ""
    file_path = entry.get("file_path") or ""
    if entry.get("kind") == "class" and qualified and file_path:
        try:
            symbols = handle.graph.symbols_in_file(file_path)
        except Exception:
            symbols = []
        nodes.extend(
            (row.get("id") or "", row.get("name") or "")
            for row in class_members(symbols, qualified, accessor_index(getattr(handle, "sources", None)))
        )
    if entry.get("node_id"):
        nodes.append((entry["node_id"], entry.get("name") or ""))
    deduped: list[tuple[str, str]] = []
    seen: set[str] = set()
    for node_id, name in nodes:
        if node_id and node_id not in seen:
            seen.add(node_id)
            deduped.append((node_id, name))
    return deduped


def _interface_entry_details(
    handle, entry: dict, node_rules: dict[str, dict], explanation_nodes: dict[str, dict]
) -> dict:
    """Feature explanation, business description and rules for one entry.

    Sources are the same frozen artifacts the API contract uses: generated
    per-node rules and call-chain local explanations.  No model is called at
    read time; a missing source yields an explicit ``missing`` status instead
    of fabricated text.
    """
    rules: list[dict] = []
    descriptions: list[str] = []
    explained_sources = 0
    for node_id, member_name in _entry_node_ids(handle, entry):
        node_rule = node_rules.get(node_id) or {}
        explanation = explanation_nodes.get(node_id) or {}
        node_rules_list = node_rule.get("rules") or explanation.get("business_rules") or []
        if node_rules_list:
            explained_sources += 1
        description = node_rule.get("description") or explanation.get("summary") or ""
        if description:
            descriptions.append(str(description))
        for rule in node_rules_list:
            if isinstance(rule, str):
                text, rule_type, condition, failure = rule.strip(), "business", "", ""
                lines: list[int] = []
                source_node = ""
            elif isinstance(rule, dict):
                text = str(
                    rule.get("rule") or rule.get("text") or rule.get("description") or ""
                ).strip()
                rule_type = str(rule.get("rule_type") or "business")
                condition = str(rule.get("condition") or "")
                failure = str(rule.get("failure_mode") or "")
                raw_lines = rule.get("evidence_lines") or []
                lines = [int(line) for line in raw_lines if isinstance(line, (int, float))]
                source_node = str(rule.get("source_node") or "")
            else:
                continue
            if not text:
                continue
            rules.append(
                {
                    "text": text,
                    "rule_type": rule_type,
                    "condition": condition,
                    "failure_mode": failure,
                    "evidence": {
                        "surface": "interface",
                        "name": entry.get("name") or "",
                        "qualified_name": entry.get("qualified_name") or "",
                        "module": entry.get("module") or "",
                        "file": entry.get("file_path") or "",
                        "line": entry.get("line") or 0,
                        "method": member_name,
                        "node_id": node_id,
                        "source_node": source_node,
                        "lines": lines,
                    },
                }
            )

    deduped_rules: list[dict] = []
    seen_text: set[str] = set()
    for rule in rules:
        key = rule["text"].strip().lower()
        if not key or key in seen_text:
            continue
        seen_text.add(key)
        deduped_rules.append(rule)

    description = descriptions[0] if descriptions else (entry.get("docstring") or "")
    surface = "declared export" if entry.get("public_surface") == "declared" else "inferred root"
    feature = (
        f"{entry.get('name') or ''} is a public {entry.get('kind') or 'symbol'} in "
        f"{entry.get('module') or 'its module'} ({surface}). "
        f"{len(deduped_rules)} business rule(s) and {len(descriptions)} description source(s) "
        f"are available from {explained_sources} call-chain explanation node(s)."
    )
    status = "explained" if deduped_rules or descriptions else "missing"
    return {
        "feature_explanation": feature,
        "business_description": description,
        "business_rules": deduped_rules,
        "explanation_status": status,
    }


def _policy_signature(policy) -> str:
    """Stable digest of an interface policy, used to detect stale facts."""
    import hashlib

    body = json.dumps(policy.to_dict(), sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(body.encode()).hexdigest()
