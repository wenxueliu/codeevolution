"""Configuration and build-manifest files as first-class analysis inputs.

CodeGraph indexes source code, not configuration.  A Spring Boot service keeps
its real external surface in ``application.yml`` / ``application.properties``
(plus profile variants) and ``pom.xml``/``build.gradle``: the datasource URL,
Redis/Kafka hosts, object-storage endpoints and the client libraries are all
declared there, often with no corresponding ``import`` in code at all.  Reading
only the graph therefore misses exactly the evidence operations needs.

This module owns the two things every config-aware extractor must agree on:

* **discovery** — which paths count as configuration / manifest input, from a
  frozen snapshot inventory *or* a live checkout, without depending on the
  CodeGraph ``files`` table (which never contains ``.toml``/``.json``/``.env``);
* **parsing** — dotted key paths with the line that declares them, for YAML,
  ``.properties``, TOML/INI, JSON and ``KEY=VALUE`` files, and the declared
  coordinates of Maven/Gradle/npm/pip/Go/Cargo manifests.

Values are parsed because they carry the signal (``jdbc:mysql://``): they are
returned verbatim here and redacted by ``redact_value`` before any report is
published.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Iterable, Iterator

from ...text_encoding import decode_text_bytes

# Extensions the dependency/config extractors treat as configuration input.
CONFIG_EXTENSIONS = frozenset(
    {
        ".yaml",
        ".yml",
        ".properties",
        ".json",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".env",
    }
)

SPRING_CONFIG_PATTERN = re.compile(
    r"^(?:application|bootstrap)(?:[-.][\w.-]+)?\.(?:ya?ml|properties)$", re.IGNORECASE
)

# Directories that never carry first-party configuration worth analyzing.
_SKIP_DIRECTORY_NAMES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".codegraph",
        ".codeevolution",
        ".idea",
        ".vscode",
        ".venv",
        "venv",
        "node_modules",
        "bower_components",
        "jspm_packages",
        "vendor",
        "third_party",
        "third-party",
        "dist",
        "build",
        "target",
        "out",
        "coverage",
        "__pycache__",
        "site-packages",
        "public",
        "static",
        "assets",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".ico", ".svg", ".woff", ".woff2")

MAX_CONFIG_BYTES = 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
MAX_CONFIG_FILES = 400
MAX_MANIFEST_FILES = 200

MANIFEST_NAMES = frozenset(
    {
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "package.json",
        "requirements.txt",
        "pyproject.toml",
        "pipfile",
        "go.mod",
        "cargo.toml",
        "composer.json",
        "gemfile",
        "pubspec.yaml",
        "build.sbt",
    }
)

_SECRET_KEY_TOKENS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "credential",
    "accesskey",
    "access-key",
    "privatekey",
    "private-key",
    "apikey",
    "api-key",
    "appkey",
    "app-key",
    "appsecret",
    "app-secret",
    "clientsecret",
    "client-secret",
    "connection-string",
)


@dataclass(frozen=True)
class ConfigEntry:
    """One declared key in a configuration file."""

    path: str
    key: str
    value: str
    line: int
    kind: str


@dataclass(frozen=True)
class ManifestDependency:
    """One declared third-party coordinate in a build manifest."""

    path: str
    name: str
    version: str
    scope: str
    line: int
    ecosystem: str


def normalize_extension(path: str) -> str:
    suffix = PurePosixPath(path.replace("\\", "/")).suffix
    return suffix.lower()


def is_config_file(path: str) -> bool:
    """Whether ``path`` should be parsed as configuration."""
    normalized = path.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1].lower()
    if normalize_extension(normalized) not in CONFIG_EXTENSIONS:
        return False
    if any(part.lower() in _SKIP_DIRECTORY_NAMES for part in normalized.split("/")[:-1]):
        return False
    if name.endswith(_IMAGE_SUFFIXES):
        return False
    return True


def is_manifest_file(path: str) -> bool:
    normalized = path.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1].lower()
    if any(part.lower() in _SKIP_DIRECTORY_NAMES for part in normalized.split("/")[:-1]):
        return False
    return name in MANIFEST_NAMES


def discover_paths(sources: Any, predicate, *, limit: int) -> list[str]:
    """List paths from a ``SourceProvider`` (snapshot inventory or checkout).

    Providers are optional and may refuse or fail; discovery never raises, it
    returns the paths it managed to enumerate so a broken provider degrades to
    "no config evidence" rather than failing the whole knowledge report.
    """
    if sources is None:
        return []
    list_files = getattr(sources, "list_files", None)
    if not callable(list_files):
        return []
    found: list[str] = []
    seen: set[str] = set()
    try:
        entries = list_files()
    except Exception:
        return []
    for entry in entries or ():
        path = _entry_path(entry)
        if not path or path in seen or not predicate(path):
            continue
        seen.add(path)
        found.append(path)
        if len(found) >= limit:
            break
    return found


def _entry_path(entry: Any) -> str:
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        value = entry.get("path") or ""
    else:
        value = getattr(entry, "path", "") or ""
    return str(value).replace("\\", "/")


def read_text(sources: Any, path: str, *, limit: int) -> str | None:
    """Read a configuration file, tolerating non-UTF-8 repository content.

    Spring projects committed from Windows are routinely UTF-8-BOM or GBK, and
    ``FileSystemSourceProvider.read_text`` is deliberately strict for source
    snippets. Prefer bytes with the shared tolerant decoder, then fall back to
    a plain ``read_text`` for providers that only expose text.
    """
    if sources is None:
        return None
    tolerant = getattr(sources, "read_text_tolerant", None)
    try:
        if callable(tolerant):
            text = tolerant(path)
        else:
            read_bytes = getattr(sources, "read_bytes", None)
            if callable(read_bytes):
                raw = read_bytes(path)
                text = decode_text_bytes(raw)[0] if raw is not None else None
            else:
                text = sources.read_text(path)
    except Exception:
        return None
    if not text or len(text.encode("utf-8", errors="ignore")) > limit:
        return None
    return text


# --------------------------------------------------------------------------
# configuration parsing
# --------------------------------------------------------------------------


def parse_config(path: str, text: str) -> list[ConfigEntry]:
    """Parse ``text`` into dotted key entries carrying their source line."""
    extension = normalize_extension(path)
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if extension in {".yaml", ".yml"}:
        return _parse_yaml(path, text)
    if extension == ".properties":
        return _parse_properties(path, text)
    if extension == ".json":
        return _parse_json(path, text)
    if extension in {".toml", ".ini", ".cfg", ".conf"}:
        return _parse_sectioned(path, text, toml=extension == ".toml")
    if extension == ".env" or name.startswith("env."):
        return _parse_env(path, text)
    return []


def iter_config_entries(sources: Any) -> Iterator[ConfigEntry]:
    """Yield entries for every configuration file a provider exposes."""
    for path in discover_paths(sources, is_config_file, limit=MAX_CONFIG_FILES):
        text = read_text(sources, path, limit=MAX_CONFIG_BYTES)
        if not text:
            continue
        yield from parse_config(path, text)


def iter_manifest_dependencies(sources: Any) -> Iterator[ManifestDependency]:
    """Yield declared coordinates for every build manifest a provider exposes."""
    for path in discover_paths(sources, is_manifest_file, limit=MAX_MANIFEST_FILES):
        text = read_text(sources, path, limit=MAX_MANIFEST_BYTES)
        if not text:
            continue
        yield from parse_manifest(path, text)


def _strip_inline_comment(value: str) -> str:
    if not value:
        return ""
    quote: str | None = None
    for index, char in enumerate(value):
        if quote:
            if char == quote and value[index - 1] != "\\":
                quote = None
            continue
        if char in {'"', "'"}:
            quote = char
            continue
        if char == "#" and index and value[index - 1] in {" ", "\t"}:
            return value[:index].rstrip()
    return value.strip()


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def _parse_yaml(path: str, text: str) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []
    stack: list[tuple[int, str]] = []
    block_indent: int | None = None
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip(" \t"))
        if block_indent is not None:
            if not stripped or indent > block_indent:
                continue
            block_indent = None
        if not stripped or stripped.startswith("#") or stripped in {"---", "..."}:
            continue
        if stripped.startswith("- ") or stripped == "-":
            # List items belong to the enclosing key; their own scalar lines are
            # not addressable configuration keys.
            continue
        match = re.match(r"^([^:]+?)\s*:(?:\s+|$)", raw.lstrip())
        if not match:
            continue
        key = _strip_quotes(match.group(1).strip())
        if not key or key.startswith("<<"):
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        dotted = ".".join([item[1] for item in stack] + [key])
        remainder = raw.lstrip()[match.end() :].strip()
        if not remainder or remainder.startswith("#"):
            stack.append((indent, key))
            continue
        if remainder[0] in {"|", ">"}:
            block_indent = indent
            entries.append(ConfigEntry(path, dotted, "", number, "yaml"))
            continue
        value = _strip_quotes(_strip_inline_comment(remainder))
        entries.append(ConfigEntry(path, dotted, value, number, "yaml"))
    return entries


def _parse_properties(path: str, text: str) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []
    pending: list[str] = []
    start_line = 0
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip()
        if not pending:
            start_line = number
        else:
            line = line.lstrip()
        if line.endswith("\\") and not line.endswith("\\\\"):
            pending.append(line[:-1])
            continue
        combined = "".join(pending + [line])
        pending = []
        stripped = combined.strip()
        if not stripped or stripped[0] in {"#", "!"}:
            continue
        match = re.match(r"^([^=:\s]+)\s*[=:]\s*(.*)$", stripped)
        if not match:
            match = re.match(r"^(\S+)\s+(.*)$", stripped)
        if not match:
            continue
        key = match.group(1).strip()
        value = _strip_quotes(match.group(2).strip())
        if key:
            entries.append(ConfigEntry(path, key, value, start_line, "properties"))
    return entries


def _parse_sectioned(path: str, text: str, *, toml: bool) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []
    section = ""
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", ";", "//")):
            continue
        heading = re.match(r"^\[\[?([^\]]+)\]\]?$", stripped)
        if heading:
            section = heading.group(1).strip()
            continue
        match = re.match(r"^([\w.\-*]+)\s*[=:]\s*(.*)$", stripped)
        if not match:
            continue
        key = match.group(1).strip()
        value = _strip_quotes(_strip_inline_comment(match.group(2).strip()))
        dotted = f"{section}.{key}" if section and not key.startswith(section + ".") else key
        entries.append(ConfigEntry(path, dotted, value, number, "toml" if toml else "ini"))
    return entries


def _parse_env(path: str, text: str) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", stripped)
        if not match:
            continue
        entries.append(
            ConfigEntry(path, match.group(1), _strip_quotes(match.group(2).strip()), number, "env")
        )
    return entries


def _parse_json(path: str, text: str) -> list[ConfigEntry]:
    entries: list[ConfigEntry] = []
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return entries
    lines = _json_key_lines(text)
    _flatten_json(document, "", lines, path, entries)
    return entries


def _json_key_lines(text: str) -> dict[str, int]:
    """Best-effort last-segment line index for JSON keys (duplicates: first)."""
    lines: dict[str, int] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        for match in re.finditer(r'"((?:[^"\\]|\\.)*)"\s*:', raw):
            lines.setdefault(match.group(1), number)
    return lines


def _flatten_json(
    value: Any, prefix: str, lines: dict[str, int], path: str, out: list[ConfigEntry]
) -> None:
    if isinstance(value, dict):
        for name, child in value.items():
            _flatten_json(child, f"{prefix}.{name}" if prefix else str(name), lines, path, out)
        return
    if isinstance(value, list):
        for child in value:
            _flatten_json(child, prefix, lines, path, out)
        return
    if not prefix:
        return
    leaf = prefix.rsplit(".", 1)[-1]
    out.append(
        ConfigEntry(path, prefix, str(value), lines.get(leaf, 0), "json")
    )


# --------------------------------------------------------------------------
# build manifests
# --------------------------------------------------------------------------


def parse_manifest(path: str, text: str) -> list[ManifestDependency]:
    name = path.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if name == "pom.xml":
        return _parse_pom(path, text)
    if name in {"build.gradle", "build.gradle.kts"}:
        return _parse_gradle(path, text)
    if name in {"package.json", "composer.json"}:
        return _parse_json_manifest(path, text)
    if name in {"requirements.txt"}:
        return _parse_requirements(path, text)
    if name in {"go.mod"}:
        return _parse_go_mod(path, text)
    if name in {"pyproject.toml", "cargo.toml"}:
        return _parse_toml_manifest(path, text)
    return []


def _parse_pom(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    group, artifact, version = "", "", ""
    artifact_line = 0
    in_dependency = False
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("<dependency") and not stripped.startswith("<dependencies"):
            in_dependency = True
            group, artifact, version = "", "", ""
            artifact_line = number
            continue
        if stripped.startswith("</dependency>"):
            if in_dependency and artifact:
                coordinate = f"{group}:{artifact}" if group else artifact
                dependencies.append(
                    ManifestDependency(
                        path, coordinate, version, "compile", artifact_line or number, "maven"
                    )
                )
            in_dependency = False
            continue
        if not in_dependency:
            continue
        for tag, setter in (("groupId", "group"), ("artifactId", "artifact"), ("version", "version")):
            match = re.match(rf"^<{tag}>([^<]+)</{tag}>", stripped)
            if not match:
                continue
            if setter == "group":
                group = match.group(1).strip()
            elif setter == "artifact":
                artifact = match.group(1).strip()
                artifact_line = number
            else:
                version = match.group(1).strip()
    return dependencies


_GRADLE_DEPENDENCY = re.compile(
    r"^\s*([A-Za-z_][\w.]*)\s*\(?\s*['\"]([\w.\-]+):([\w.\-]+)(?::([^'\"]+))?['\"]"
)


def _parse_gradle(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    for number, raw in enumerate(text.splitlines(), 1):
        match = _GRADLE_DEPENDENCY.match(raw)
        if not match:
            continue
        scope = match.group(1)
        if scope in {"mavenBom", "platform", "id", "version", "apply"}:
            continue
        coordinate = f"{match.group(2)}:{match.group(3)}"
        dependencies.append(
            ManifestDependency(path, coordinate, match.group(4) or "", scope, number, "gradle")
        )
    return dependencies


def _parse_json_manifest(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    try:
        document = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return dependencies
    if not isinstance(document, dict):
        return dependencies
    lines = _json_key_lines(text)
    blocks = (
        ("dependencies", "runtime"),
        ("devDependencies", "dev"),
        ("peerDependencies", "peer"),
        ("optionalDependencies", "optional"),
        ("require", "runtime"),
        ("require-dev", "dev"),
    )
    for block, scope in blocks:
        values = document.get(block)
        if not isinstance(values, dict):
            continue
        ecosystem = "npm" if path.endswith("package.json") else "composer"
        for name, version in values.items():
            dependencies.append(
                ManifestDependency(
                    path,
                    str(name),
                    str(version),
                    scope,
                    lines.get(str(name), 0),
                    ecosystem,
                )
            )
    return dependencies


def _parse_requirements(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "-", "git+", "http:", "https:")):
            continue
        match = re.match(r"^([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]*\])?\s*([=<>!~]=[^;#]*)?", stripped)
        if not match:
            continue
        dependencies.append(
            ManifestDependency(
                path,
                match.group(1),
                (match.group(2) or "").strip(),
                "runtime",
                number,
                "pip",
            )
        )
    return dependencies


def _parse_go_mod(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    in_block = False
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if stripped.startswith("require ("):
            in_block = True
            continue
        if in_block and stripped == ")":
            in_block = False
            continue
        match = None
        if in_block:
            match = re.match(r"^([\w.\-/]+)\s+(v[\w.\-+]+)", stripped)
        elif stripped.startswith("require "):
            match = re.match(r"^require\s+([\w.\-/]+)\s+(v[\w.\-+]+)", stripped)
        if match:
            dependencies.append(
                ManifestDependency(path, match.group(1), match.group(2), "runtime", number, "go")
            )
    return dependencies


def _parse_toml_manifest(path: str, text: str) -> list[ManifestDependency]:
    dependencies: list[ManifestDependency] = []
    section = ""
    for number, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        heading = re.match(r"^\[([^\]]+)\]$", stripped)
        if heading:
            section = heading.group(1).strip().lower()
            continue
        if not section or not any(
            token in section for token in ("dependencies", "optional-dependencies", "dev-dependencies")
        ):
            continue
        match = re.match(r'^["\']?([\w.\-]+)["\']?\s*=\s*(.+)$', stripped)
        if not match:
            continue
        name = match.group(1)
        version = match.group(2).strip()
        version_match = re.search(r'["\']([^"\']+)["\']', version)
        dependencies.append(
            ManifestDependency(
                path,
                name,
                version_match.group(1) if version_match else version[:40],
                "dev" if "dev" in section else "runtime",
                number,
                "cargo" if path.endswith("Cargo.toml") else "pip",
            )
        )
    return dependencies


# --------------------------------------------------------------------------
# redaction
# --------------------------------------------------------------------------


def redact_value(key: str, value: str) -> str:
    """Make a config value safe to publish in a knowledge report."""
    if not value:
        return ""
    lowered = key.lower()
    if any(token in lowered for token in _SECRET_KEY_TOKENS):
        return "***"
    return redact_url(value)


def redact_url(value: str) -> str:
    """Drop credentials from URLs and mask password-like query parameters."""
    text = value.strip()
    text = re.sub(r"(?i)(password|passwd|pwd|secret|token|accesskey|access-key)=([^&;\s]+)", r"\1=***", text)
    text = re.sub(r"(?i)(\w+://)[^/@\s]+@", r"\1", text)
    if len(text) > 160:
        text = text[:157] + "..."
    return text
