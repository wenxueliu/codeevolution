"""Compatibility facade for composable knowledge extractors."""

from collections import defaultdict
from pathlib import Path
from typing import Any

import networkx as nx

from .analysis.knowledge.adr import AdrExtractor
from .analysis.knowledge.api_contract import ApiContractExtractor
from .analysis.knowledge.authorization import AuthorizationExtractor
from .analysis.knowledge.config_usage import CONFIG_USAGE_VERSION, ConfigUsageExtractor
from .analysis.knowledge.core_entities import CoreEntityExtractor
from .analysis.knowledge.dependencies import (
    DEPENDENCY_INVENTORY_VERSION,
    DependencyExtractor,
)
from .analysis.knowledge.frontend_pages import FrontendPageExtractor
from .analysis.knowledge.heatmap import HEATMAP_VERSION, HeatmapExtractor
from .analysis.knowledge.interface_contract import INTERFACE_VERSION, InterfaceContractExtractor
from .analysis.knowledge.layer_config import LayerConfig, load_repo_layers_config
from .analysis.knowledge.layer_rules import LayerRuleExtractor
from .analysis.knowledge.module_topology import (
    ModuleTopologyExtractor,
    serialize_module_topology,
)
from .analysis.knowledge.semantic import SemanticExtractor
from .analysis.knowledge.term_facts import TermFactExtractor
from .codegraph_reader import CodeGraphReader, FunctionDef
from .domain.knowledge import (
    ApiContract,
    ApiEndpoint,
    CoreEntity,
    LayerViolation,
    ModuleTopology,
)
from .infrastructure.source_filesystem import FileSystemSourceProvider
from .ports import SourceProvider


def serialize_layer_violations(violations: list[LayerViolation]) -> dict:
    """Freeze violations into the report shape every consumer already reads."""
    return {
        "violation_count": len(violations),
        "violations": [
            {
                "source": item.source_name,
                "source_file": item.source_file,
                "source_layer": item.source_layer,
                "target": item.target_name,
                "target_file": item.target_file,
                "target_layer": item.target_layer,
            }
            for item in violations[:50]
        ],
    }


class KnowledgeExtractor:
    """Legacy public API delegating each dimension to an independent analyzer."""

    def __init__(
        self,
        reader: CodeGraphReader,
        source_provider: SourceProvider | None = None,
        layers_config: LayerConfig | None = None,
    ):
        self.reader = reader
        repo_root = Path(reader.db_path).parent.parent
        self.source_provider = source_provider or FileSystemSourceProvider(repo_root)
        self._api = ApiContractExtractor(reader)
        self._adr = AdrExtractor(repo_root)
        self._modules = ModuleTopologyExtractor(reader)
        # Layers are repository data, not a built-in table: read the repo's own
        # declaration when it has one and fall back to the legacy defaults.
        self._layers = LayerRuleExtractor(
            reader,
            layers_config if layers_config is not None else load_repo_layers_config(repo_root),
        )
        self._entities = CoreEntityExtractor(reader, self._layers.classify_file)
        self._config = ConfigUsageExtractor(reader, self.source_provider)
        # External dependencies come from code *and* configuration: a
        # Spring Boot service declares its datasource/Redis/Kafka peers in
        # application.yml and pom.xml, often with no import to match.
        self._dependencies = DependencyExtractor(reader, self.source_provider)
        # Python @property evidence comes from source, which the facade
        # already owns; the frozen snapshot provider is used when publishing.
        self._interface = InterfaceContractExtractor(reader, self.source_provider)
        self._authorization = AuthorizationExtractor(reader)
        self._pages = FrontendPageExtractor(self.source_provider)
        self._heatmap = HeatmapExtractor(reader, self._get_call_graph, self._layers.classify_file)
        self._semantic = SemanticExtractor(
            reader, self.source_provider, self.extract_core_entities, self._layers.classify_file
        )
        self._term_facts = TermFactExtractor(reader, self.source_provider)

    def extract_api_contract(self) -> ApiContract:
        return self._api.extract()

    def extract_adr_records(self) -> dict:
        return self._adr.extract()

    def extract_module_topology(self, resolution: float = 0.8) -> ModuleTopology:
        return self._modules.extract(resolution)

    def extract_core_entities(self, top_n: int = 30) -> list[CoreEntity]:
        return self._entities.extract(top_n)

    def extract_layer_violations(self) -> list[LayerViolation]:
        return self._layers.extract()

    def extract_config_consumption(self) -> list[dict]:
        return self._config.extract()

    def extract_external_dependencies(self) -> list[dict]:
        return self._dependencies.extract()

    def extract_interface_contract(self, policy: Any = None) -> list[dict]:
        """Public surface under the repository's exclusion policy.

        ``policy`` is the declaration frozen into the snapshot (or the built-in
        default).  It is applied per call so one extractor instance can serve
        both published and rebuilt snapshots.
        """
        if policy is not None:
            self._interface.policy = policy
        return self._interface.extract()

    def extract_authorization_model(self) -> list[dict]:
        return self._authorization.extract()

    def extract_frontend_pages(self) -> list[dict]:
        return self._pages.extract()

    def extract_heat_map(self) -> list[dict]:
        return self._heatmap.extract()

    def extract_error_catalog(self, func_names=None, limit=20):
        return self._semantic.error_catalog(func_names, limit)

    def extract_state_machines(self):
        return self._semantic.state_machines()

    def extract_all(self, include_llm: bool = False) -> dict:
        api = self.extract_api_contract()
        modules = self.extract_module_topology()
        entities = self.extract_core_entities(30)
        violations = self.extract_layer_violations()
        term_facts = self._term_facts.extract()
        disabled = {"note": "Set --llm flag to enable LLM analysis"}
        return {
            "api_contract": {
                "endpoint_count": len(api.endpoints),
                "endpoints": [
                    {
                        "method": item.method,
                        "path": item.path,
                        "handler": item.handler_name,
                        "node_id": item.node_id,
                        "file": item.file_path,
                        "line": item.line,
                        "params": item.params,
                        "return_type": item.return_type,
                        "request_headers": item.request_headers,
                        "query_params": item.query_params,
                        "path_params": item.path_params,
                        "request_body": item.request_body,
                        "response_body": item.response_body,
                        "call_chain": item.call_chain,
                        "call_chain_mermaid": item.call_chain_mermaid,
                        "frontend_callers": item.frontend_callers,
                    }
                    for item in api.endpoints
                ],
                "resource_groups": {
                    name: [
                        {"method": item.method, "path": item.path, "handler": item.handler_name}
                        for item in items
                    ]
                    for name, items in api.resource_groups.items()
                },
            },
            "adr": self.extract_adr_records(),
            "module_topology": serialize_module_topology(modules),
            "interface_contract": self._serialize_interface(
                self.extract_interface_contract()
            ),
            "term_facts": term_facts,
            "core_entities": [
                {
                    "name": item.name,
                    "qualified_name": item.qualified_name,
                    "file_path": item.file_path,
                    "kind": item.kind,
                    "pagerank": item.pagerank,
                    "in_degree": item.in_degree,
                    "out_degree": item.out_degree,
                    "layer": item.layer,
                    "node_id": item.node_id,
                    "field_count": item.field_count,
                    "relationship_count": item.relationship_count,
                    "start_line": item.start_line,
                    "score": item.score,
                    "annotations": item.annotations,
                    "fields": item.fields,
                    "language": item.language,
                    "score_breakdown": item.score_breakdown,
                }
                for item in entities
            ],
            "layer_violations": serialize_layer_violations(violations),
            "config_consumption": self._serialize_config_consumption(
                self.extract_config_consumption()
            ),
            "external_dependencies": self._serialize_external_deps(
                self.extract_external_dependencies()
            ),
            "authorization_model": self._serialize_auth_model(self.extract_authorization_model()),
            "heat_map": self._serialize_heat_map(self.extract_heat_map()),
            "frontend_pages": {
                "page_count": len(pages := self.extract_frontend_pages()),
                "pages": pages,
            },
            "error_catalog": self.extract_error_catalog(limit=15) if include_llm else disabled,
            "state_machines": self.extract_state_machines() if include_llm else disabled,
        }

    # Legacy helper entry points retained for callers that used implementation details.
    _infer_path = staticmethod(ApiContractExtractor.infer_path)
    _resource_prefix = staticmethod(ApiContractExtractor.resource_prefix)
    _parse_params = staticmethod(ApiContractExtractor.parse_params)
    _parse_return_type = staticmethod(ApiContractExtractor.parse_return_type)
    _common_prefix = staticmethod(ModuleTopologyExtractor.common_prefix)
    _classify_file_layer = staticmethod(LayerRuleExtractor.classify_file)
    _classify_import = staticmethod(DependencyExtractor.classify)
    _extract_enum_usage_lines = staticmethod(SemanticExtractor.enum_usage)

    def _build_module_graph(self):
        return self._modules.build_graph()

    def _get_call_graph(self):
        graph = nx.DiGraph()
        for function in self.reader.functions():
            graph.add_node(function.node_id)
        for edge in self.reader.call_edges():
            graph.add_edge(edge["source"], edge["target"])
        return graph

    def _extract_config_keys(self, file_path):
        return self._config.extract_keys(file_path)

    def _read_source_snippet(self, file_path, start_line, end_line, context_lines=5):
        return self.source_provider.snippet(
            file_path, max(1, start_line - context_lines), end_line + context_lines
        )

    def _query(self, sql, params=None):
        return self.reader.query(sql, params)

    @staticmethod
    def _pagerank_python(graph: nx.DiGraph, alpha=0.85, max_iter=100, tol=1e-6):
        return CoreEntityExtractor.pagerank(graph, alpha, max_iter, tol)

    @staticmethod
    def _serialize_config_consumption(data):
        return {
            "version": CONFIG_USAGE_VERSION,
            "config_files": len(data),
            "total_keys": sum(item["key_count"] for item in data),
            "consumed_keys": sum(item["consumed_keys"] for item in data),
            "files": data[:20],
        }

    @staticmethod
    def _serialize_interface(data):
        # The public surface is already the filtered contract, so it is served
        # whole.  The cap is a payload safety valve, never silent truncation.
        limit = 1000
        return {
            "version": INTERFACE_VERSION,
            "entry_count": len(data),
            "declared_count": sum(1 for item in data if item["public_surface"] == "declared"),
            "inferred_count": sum(1 for item in data if item["public_surface"] == "root"),
            "file_count": len({item["file_path"] for item in data}),
            "truncated": len(data) > limit,
            "entries": data[:limit],
        }

    @staticmethod
    def _serialize_external_deps(data):
        sources = defaultdict(int)
        config_files: set[str] = set()
        manifest_files: set[str] = set()
        for category in data:
            for dependency in category.get("dependencies", []):
                for origin, count in (dependency.get("sources") or {}).items():
                    sources[origin] += int(count or 0)
                for item in dependency.get("evidence", []):
                    if item.get("source") in {"config", "compose"} and item.get("file"):
                        config_files.add(item["file"])
                    if item.get("source") == "manifest" and item.get("file"):
                        manifest_files.add(item["file"])
        return {
            "version": DEPENDENCY_INVENTORY_VERSION,
            "categories": len(data),
            "total_dependencies": sum(item["dependency_count"] for item in data),
            "sources": dict(sorted(sources.items())),
            "config_files": len(config_files),
            "manifest_files": len(manifest_files),
            "by_category": data,
        }

    @staticmethod
    def _serialize_auth_model(data):
        endpoints = [item for item in data if item["auth_level"] != "middleware"]
        return {
            "protected_endpoints": len(endpoints),
            "middleware_count": len(data) - len(endpoints),
            "roles": sorted({role for item in data for role in item["roles"]}),
            "permissions": sorted(
                {permission for item in data for permission in item["permissions"]}
            ),
            "entries": data[:100],
        }

    @staticmethod
    def _serialize_heat_map(data):
        counts = defaultdict(int)
        for item in data:
            counts[item["heat"]] += 1
        return {
            "version": HEATMAP_VERSION,
            "total_functions": len(data),
            "hot": counts["hot"],
            "warm": counts["warm"],
            "cold": counts["cold"],
            "hot_functions": [item for item in data if item["heat"] == "hot"][:30],
            "warm_functions": [item for item in data if item["heat"] == "warm"][:30],
        }


__all__ = [
    "ApiContract",
    "ApiEndpoint",
    "CoreEntity",
    "FunctionDef",
    "KnowledgeExtractor",
    "LayerViolation",
    "ModuleTopology",
]
