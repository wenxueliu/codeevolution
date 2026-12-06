"""Knowledge extraction use cases."""

from collections import defaultdict


class KnowledgeService:
    def __init__(self, extractor, close=None):
        self.extractor = extractor
        self._close = close

    @classmethod
    def from_codegraph(cls, db_path: str):
        from ..infrastructure.codegraph_sqlite import SQLiteCodeGraphRepository
        from ..knowledge import KnowledgeExtractor

        repository = SQLiteCodeGraphRepository(db_path)
        return cls(KnowledgeExtractor(repository), repository.close)

    def report(self, include_llm: bool = False) -> dict:
        return self.extractor.extract_all(include_llm=include_llm)

    def section(self, name: str, **options):
        methods = {
            "api": self.extractor.extract_api_contract,
            "adr": self.extractor.extract_adr_records,
            "interface": self.extractor.extract_interface_contract,
            "modules": self.extractor.extract_module_topology,
            "entities": self.extractor.extract_core_entities,
            "layers": self.extractor.extract_layer_violations,
            "config": self.extractor.extract_config_consumption,
            "deps": self.extractor.extract_external_dependencies,
            "auth": self.extractor.extract_authorization_model,
            "heatmap": self.extractor.extract_heat_map,
            "errors": self.extractor.extract_error_catalog,
            "states": self.extractor.extract_state_machines,
        }
        return methods[name](**options)

    def __getattr__(self, name):
        """Keep delivery migration source-compatible without exposing construction."""
        return getattr(self.extractor, name)

    def close(self):
        if self._close:
            self._close()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


class GroupedKnowledgeService:
    """Combine current knowledge reports from repositories in one logical service."""

    def __init__(self, members: list[tuple[str, KnowledgeService, str]]):
        self.members = members

    def report(self, include_llm: bool = False) -> dict:
        reports = [
            (name, service.report(include_llm=include_llm))
            for name, service, _path in self.members
        ]
        result = merge_knowledge_reports(reports, include_llm=include_llm)
        from ..analysis.knowledge.frontend_calls import (
            attach_frontend_callers,
            extract_frontend_calls,
        )

        frontend_calls = [
            call for _name, _service, path in self.members for call in extract_frontend_calls(path)
        ]
        attach_frontend_callers(result["api_contract"]["endpoints"], frontend_calls)
        return result

    def close(self):
        for _, service, _path in self.members:
            service.close()


def _tag(items: list[dict], repository: str) -> list[dict]:
    return [{**item, "repository": repository} for item in items]


def merge_knowledge_reports(reports: list[tuple[str, dict]], include_llm: bool = False) -> dict:
    """Merge serialized member reports while retaining repository provenance."""
    api_endpoints = []
    interface_entries = []
    modules = []
    entities = []
    violations = []
    config_files = []
    auth_entries = []
    hot_functions = []
    warm_functions = []
    semantic = defaultdict(list)
    totals = defaultdict(float)
    roles, permissions = set(), set()

    for repository, report in reports:
        api = report["api_contract"]
        api_endpoints.extend(_tag(api.get("endpoints", []), repository))
        interface = report.get("interface_contract") or {}
        interface_entries.extend(_tag(interface.get("entries", []), repository))
        topology = report["module_topology"]
        modules.extend(_tag(topology.get("modules", []), repository))
        totals["coupling"] += float(topology.get("coupling_score") or 0)
        entities.extend(_tag(report.get("core_entities", []), repository))
        layers = report["layer_violations"]
        violations.extend(_tag(layers.get("violations", []), repository))
        config = report["config_consumption"]
        totals["config_keys"] += int(config.get("total_keys") or 0)
        totals["consumed_keys"] += int(config.get("consumed_keys") or 0)
        config_files.extend(_tag(config.get("files", []), repository))
        deps = report["external_dependencies"]
        totals["dependencies"] += int(deps.get("total_dependencies") or 0)
        auth = report["authorization_model"]
        totals["protected"] += int(auth.get("protected_endpoints") or 0)
        totals["middleware"] += int(auth.get("middleware_count") or 0)
        roles.update(auth.get("roles", []))
        permissions.update(auth.get("permissions", []))
        auth_entries.extend(_tag(auth.get("entries", []), repository))
        heat = report["heat_map"]
        for key in ("total_functions", "hot", "warm", "cold"):
            totals[key] += int(heat.get(key) or 0)
        hot_functions.extend(_tag(heat.get("hot_functions", []), repository))
        warm_functions.extend(_tag(heat.get("warm_functions", []), repository))
        if include_llm:
            for key in ("error_catalog", "state_machines"):
                semantic[key].extend(_tag(report.get(key, []), repository))

    disabled = {"note": "Set --llm flag to enable LLM analysis"}
    return {
        "repositories": [name for name, _ in reports],
        "api_contract": {"endpoint_count": len(api_endpoints), "endpoints": api_endpoints},
        "interface_contract": {
            "entry_count": len(interface_entries),
            "declared_count": sum(
                1 for item in interface_entries if item.get("public_surface") == "declared"
            ),
            "inferred_count": sum(
                1 for item in interface_entries if item.get("public_surface") == "root"
            ),
            "entries": interface_entries,
        },
        "module_topology": {
            "module_count": len(modules),
            "coupling_score": round(totals["coupling"] / max(len(reports), 1), 3),
            "modules": modules,
            "dependencies": {},
        },
        "core_entities": sorted(entities, key=lambda item: -item.get("score", 0))[:30],
        "layer_violations": {"violation_count": len(violations), "violations": violations},
        "config_consumption": {
            "config_files": len(config_files),
            "total_keys": int(totals["config_keys"]),
            "consumed_keys": int(totals["consumed_keys"]),
            "files": config_files,
        },
        "external_dependencies": _merge_dependency_reports(reports),
        "authorization_model": {
            "protected_endpoints": int(totals["protected"]),
            "middleware_count": int(totals["middleware"]),
            "roles": sorted(roles),
            "permissions": sorted(permissions),
            "entries": auth_entries,
        },
        "heat_map": {
            key: int(totals[key]) for key in ("total_functions", "hot", "warm", "cold")
        }
        | {"hot_functions": hot_functions, "warm_functions": warm_functions},
        **{
            key: semantic[key] if include_llm else disabled
            for key in ("error_catalog", "state_machines")
        },
    }


def _merge_dependency_reports(reports: list[tuple[str, dict]]) -> dict:
    """Merge dependency inventories by (category, label) across repositories.

    A service split over several checkouts (``mall`` + ``mall-admin-web``) must
    show one Redis row, not one per repository, so rows are keyed by the
    classified pair and only the evidence is tagged with its repository.
    """
    merged: dict[str, dict[str, dict]] = defaultdict(dict)
    sources: dict[str, int] = defaultdict(int)
    config_files: set[tuple[str, str]] = set()
    manifest_files: set[tuple[str, str]] = set()
    for repository, report in reports:
        inventory = report.get("external_dependencies") or {}
        for category in inventory.get("by_category", []):
            name = str(category.get("category") or "")
            if not name:
                continue
            for dependency in category.get("dependencies", []):
                label = str(dependency.get("label") or "")
                if not label:
                    continue
                row = merged[name].setdefault(
                    label,
                    {
                        "label": label,
                        "files": set(),
                        "sources": defaultdict(int),
                        "config_keys": [],
                        "artifacts": [],
                        "evidence": [],
                        "repositories": set(),
                    },
                )
                row["repositories"].add(repository)
                row["files"].update(dependency.get("files") or [])
                for origin, count in (dependency.get("sources") or {}).items():
                    row["sources"][origin] += int(count or 0)
                    sources[origin] += int(count or 0)
                for key in dependency.get("config_keys") or []:
                    if key not in row["config_keys"]:
                        row["config_keys"].append(key)
                for artifact in dependency.get("artifacts") or []:
                    if artifact not in row["artifacts"]:
                        row["artifacts"].append(artifact)
                for item in dependency.get("evidence") or []:
                    if len(row["evidence"]) >= 8:
                        break
                    row["evidence"].append({**item, "repository": repository})
                    if item.get("file"):
                        if item.get("source") in {"config", "compose"}:
                            config_files.add((repository, item["file"]))
                        elif item.get("source") == "manifest":
                            manifest_files.add((repository, item["file"]))
    categories = []
    for name, rows in sorted(merged.items()):
        dependencies = []
        for label, row in sorted(rows.items()):
            dependencies.append(
                {
                    "label": label,
                    "file_count": len(row["files"]),
                    "files": sorted(row["files"])[:10],
                    "sources": dict(sorted(row["sources"].items())),
                    "config_keys": row["config_keys"][:6],
                    "artifacts": row["artifacts"][:6],
                    "evidence": row["evidence"],
                    "repositories": sorted(row["repositories"]),
                }
            )
        categories.append(
            {"category": name, "dependency_count": len(dependencies), "dependencies": dependencies}
        )
    return {
        "version": 2,
        "categories": len(categories),
        "total_dependencies": sum(item["dependency_count"] for item in categories),
        "sources": dict(sorted(sources.items())),
        "config_files": len(config_files),
        "manifest_files": len(manifest_files),
        "by_category": categories,
    }
