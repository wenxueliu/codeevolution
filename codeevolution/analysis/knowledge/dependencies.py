"""External dependency inventory from code, configuration, and build manifests.

Why three sources: a Spring Boot service rarely ``import``s its middleware.
It declares ``spring.datasource.url`` in ``application.yml`` and
``mysql-connector-j`` in ``pom.xml``; the Java code only imports
``javax.sql.DataSource``.  Reading the graph alone used to report nothing for
such a service, and the operationally interesting facts (which database, which
broker, which object store) live in configuration, not in the import list.

So the inventory aggregates three evidence families into one row per
``(category, label)``:

* ``code`` — import / decorator references from the frozen CodeGraph;
* ``config`` — Spring Boot ``application.{yml,yaml,properties}`` (and any other
  recognized configuration file) keys and connection URLs;
* ``manifest`` — Maven/Gradle/npm/pip/Go/Cargo declared coordinates.

Every row keeps its evidence (file, line, key or coordinate) so a finding can be
checked without re-running the analysis, and values are redacted before they
reach the report.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Any, Protocol

from .config_dependencies import (
    classify_code_reference,
    classify_config_entry,
    classify_manifest,
    evidence_value,
)
from .config_files import (
    discover_paths,
    is_config_file,
    is_manifest_file,
    iter_config_entries,
    iter_manifest_dependencies,
    parse_manifest,
    read_text,
    MAX_CONFIG_BYTES,
    MAX_MANIFEST_BYTES,
)

# Bumped whenever the inventory can produce different facts from the same
# frozen snapshot, so the read boundary can re-project older snapshots.
DEPENDENCY_INVENTORY_VERSION = 2

_MAX_EVIDENCE = 8
_MAX_FILES = 10
# Evidence is published in priority order: a Spring config key explains *why*
# the dependency is used, a compose image only says what was deployed.
_EVIDENCE_PRIORITY = {"config": 0, "manifest": 1, "code": 2, "compose": 3}

# Kept as public entry points: older callers import these names.
PATTERNS = {
    "requests.": ("http-client", "Python requests"),
    "httpx.": ("http-client", "Python httpx"),
    "axios.": ("http-client", "JS axios"),
    "fetch(": ("http-client", "JS fetch"),
    "sqlalchemy": ("database", "SQLAlchemy"),
    "psycopg": ("database", "PostgreSQL driver"),
    "pymongo": ("database", "MongoDB driver"),
    "redis.": ("database", "Redis client"),
    "kafka": ("message-queue", "Apache Kafka"),
    "rabbitmq": ("message-queue", "RabbitMQ"),
    "amqp.": ("message-queue", "AMQP"),
    "celery": ("message-queue", "Celery task queue"),
    "memcached": ("cache", "Memcached"),
    "boto3": ("cloud", "AWS SDK (boto3)"),
    "google-cloud": ("cloud", "Google Cloud SDK"),
    "elasticsearch": ("search", "Elasticsearch"),
    "opentelemetry": ("observability", "OpenTelemetry"),
    "sentry": ("observability", "Sentry error tracking"),
    "oauth": ("auth", "OAuth"),
    "jwt.": ("auth", "JWT"),
    "bcrypt": ("auth", "bcrypt"),
}


class _Source(Protocol):
    def import_nodes(self) -> list[dict[str, Any]]: ...
    def decorator_nodes(self) -> list[dict[str, Any]]: ...


class DependencyExtractor:
    def __init__(self, source: _Source | Callable[[], list[dict]], sources: Any = None):
        self.source = source
        # ``sources`` is the SourceProvider (frozen snapshot inventory or a live
        # checkout). Optional: a graph-only caller still gets the code evidence.
        self.sources = sources

    def extract(self) -> list[dict]:
        if callable(self.source) and not hasattr(self.source, "import_nodes"):
            return self.source()
        rows: dict[tuple[str, str], dict[str, Any]] = {}

        def add(
            category: str | None,
            label: str | None,
            *,
            origin: str,
            path: str,
            line: int,
            detail: str,
            key: str = "",
            value: str = "",
        ) -> None:
            if not category or not label:
                return
            row = rows.setdefault(
                (category, label),
                {
                    "category": category,
                    "label": label,
                    "files": set(),
                    "sources": defaultdict(int),
                    "evidence": [],
                    "config_keys": [],
                    "artifacts": [],
                },
            )
            if path:
                row["files"].add(path)
            row["sources"][origin] += 1
            if row["sources"][origin] <= _MAX_EVIDENCE:
                item = {"source": origin, "file": path, "line": int(line or 0), "detail": detail}
                if key:
                    item["key"] = key
                if value:
                    item["value"] = value
                row["evidence"].append(item)
            if origin in {"config", "compose"} and key and key not in row["config_keys"]:
                row["config_keys"].append(key)
            if origin == "manifest" and detail and detail not in row["artifacts"]:
                row["artifacts"].append(detail)

        for row in self.source.import_nodes():
            name = row.get("import_name") or (row.get("signature") or "")
            category, label = self.classify(str(name))
            add(
                category,
                label,
                origin="code",
                path=row.get("importer_file") or "",
                line=row.get("start_line") or 0,
                detail=str(name),
            )
        for row in self.source.decorator_nodes():
            for value in self._decorators(row.get("decorators")):
                category, label = self.classify(str(value))
                add(
                    category,
                    label,
                    origin="code",
                    path=row.get("file_path") or "",
                    line=row.get("start_line") or 0,
                    detail=str(value),
                )

        self._add_config_evidence(add)
        self._add_manifest_evidence(add)

        grouped: dict[str, list[dict]] = defaultdict(list)
        for (category, _label), row in rows.items():
            evidence = sorted(
                row["evidence"], key=lambda item: _EVIDENCE_PRIORITY.get(item["source"], 9)
            )
            grouped[category].append(
                {
                    "label": row["label"],
                    "file_count": len(row["files"]),
                    "files": sorted(row["files"])[:_MAX_FILES],
                    "sources": dict(sorted(row["sources"].items())),
                    "config_keys": row["config_keys"][:6],
                    "artifacts": row["artifacts"][:6],
                    "evidence": evidence[:_MAX_EVIDENCE],
                }
            )
        return [
            {
                "category": category,
                "dependency_count": len(items),
                "dependencies": sorted(items, key=lambda item: item["label"].lower()),
            }
            for category, items in sorted(grouped.items())
        ]

    # ------------------------------------------------------------------ input

    def _add_config_evidence(self, add) -> None:
        """Declared middleware from configuration files, keyed by line."""
        if self.sources is None:
            return
        seen: set[tuple[str, str]] = set()
        for entry in iter_config_entries(self.sources):
            if not entry.value:
                continue
            category, label = classify_config_entry(entry)
            if not category:
                continue
            ident = (entry.path, entry.key)
            if ident in seen:
                continue
            seen.add(ident)
            value = evidence_value(entry)
            add(
                category,
                label,
                origin=_config_origin(entry.path),
                path=entry.path,
                line=entry.line,
                detail=f"{entry.key} = {value}".strip(),
                key=entry.key,
                value=value,
            )

    def _add_manifest_evidence(self, add) -> None:
        """Declared client libraries from build manifests, keyed by line."""
        if self.sources is None:
            return
        seen: set[tuple[str, str]] = set()
        for dependency in iter_manifest_dependencies(self.sources):
            ident = (dependency.path, dependency.name)
            if ident in seen:
                continue
            seen.add(ident)
            category, label = classify_manifest(dependency)
            if not category:
                continue
            detail = dependency.name
            if dependency.version and not dependency.version.startswith("${"):
                detail = f"{detail} {dependency.version}"
            add(
                category,
                label,
                origin="manifest",
                path=dependency.path,
                line=dependency.line,
                detail=detail,
            )

    @staticmethod
    def _decorators(raw: Any) -> list[str]:
        if raw is None:
            return []
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                return [raw]
        else:
            parsed = raw
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
        return [str(parsed)]

    @staticmethod
    def classify(name: str) -> tuple[str | None, str | None]:
        return classify_code_reference(name)


_COMPOSE_NAMES = ("docker-compose", "compose.")


def _config_origin(path: str) -> str:
    """Deployment compose files are evidence too, but keep them distinguishable."""
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    return "compose" if name.startswith(_COMPOSE_NAMES) else "config"


__all__ = [
    "DEPENDENCY_INVENTORY_VERSION",
    "DependencyExtractor",
    "PATTERNS",
    "discover_paths",
    "is_config_file",
    "is_manifest_file",
    "parse_manifest",
    "read_text",
    "MAX_CONFIG_BYTES",
    "MAX_MANIFEST_BYTES",
]
