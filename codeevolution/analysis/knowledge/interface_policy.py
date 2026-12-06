"""Repository-owned exclusion policy for the public interface surface.

The public surface is a judgement call, and every judgement here used to be a
hardcoded table: which path segments are noise, which languages treat bean
accessors as boilerplate, which ``Object`` methods never count.  Those defaults
are reasonable for most repositories and wrong for some — a repo whose DTOs are
hand-written, a Java tree that deliberately publishes a builder, a Python package
whose ``@property`` getters are the contract.

So the policy becomes repository data, the same way architecture layers did:

* ``.codeevolution/interface.json`` holds the declaration;
* the built-in defaults below are exactly what the hardcoded rules did, so an
  undeclared repository keeps producing the same surface;
* every entry is editable through ``GET/PUT /api/repository-snapshots/{id}/interface-policy``
  and the knowledge page's 公开接口 section, and the console shows the *effect*
  of a draft before it is saved.

The policy never decides whether a symbol is a root — that stays the call-graph
rule.  It only decides what counts as noise.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

POLICY_VERSION = "interface-policy/v1"
CONFIG_RELPATH = ".codeevolution/interface.json"

# Path segments that never carry importable surface code.  This is the exact
# table the extractor hardcoded before the policy became configurable.
DEFAULT_EXCLUDED_SEGMENTS: tuple[str, ...] = (
    "tests", "test", "internal", "private", "_private", "examples",
    "example", "fixtures", "docs", "benchmark", "benchmarks",
    "samples", "build", "dist", "node_modules", "scripts",
)

# Languages where a bean accessor is compiler/Lombok output rather than a
# declared surface.
DEFAULT_ACCESSOR_LANGUAGES: tuple[str, ...] = ("java", "kotlin", "scala")

# ``java.lang.Object`` protocol methods that no POJO contract needs to list.
DEFAULT_OBJECT_METHODS: tuple[str, ...] = (
    "toString", "hashCode", "equals", "clone", "finalize", "getClass",
    "notify", "notifyAll", "wait",
)

# Prefixes treated as accessor shapes (``getFoo`` / ``setFoo`` / ``isFoo`` ...).
DEFAULT_ACCESSOR_PREFIXES: tuple[str, ...] = ("get", "set", "is", "has", "with")

# Path segments a JVM source tree still excludes inside ``src/main/java``.
JVM_SOURCE_ROOTS: tuple[str, ...] = ("java", "kotlin", "scala", "groovy")


def _unique(values: Any) -> tuple[str, ...]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values or ():
        text = str(value).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return tuple(out)


def _string_tuple(value: Any, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return _unique([value])
    if not isinstance(value, list):
        raise ValueError(f"policy field '{key}' must be a list of strings")
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"policy field '{key}' must contain only strings")
    return _unique(value)


class InterfacePolicy:
    """Which symbols are noise for one repository's public surface.

    Every field has a built-in default equal to the previous hardcoded rule, so
    the declaration is purely additive: a repository only writes what it wants
    to change.
    """

    def __init__(
        self,
        excluded_segments: Any = None,
        accessor_languages: Any = None,
        object_methods: Any = None,
        accessor_prefixes: Any = None,
        jvm_languages: Any = None,
        python_source_evidence: bool = True,
        origin: str = "builtin",
    ):
        self.excluded_segments = _string_tuple(excluded_segments, "excluded_segments") \
            if excluded_segments is not None else DEFAULT_EXCLUDED_SEGMENTS
        self.accessor_languages = _string_tuple(accessor_languages, "accessor_languages") \
            if accessor_languages is not None else DEFAULT_ACCESSOR_LANGUAGES
        self.object_methods = _string_tuple(object_methods, "object_methods") \
            if object_methods is not None else DEFAULT_OBJECT_METHODS
        self.accessor_prefixes = _string_tuple(accessor_prefixes, "accessor_prefixes") \
            if accessor_prefixes is not None else DEFAULT_ACCESSOR_PREFIXES
        self.jvm_languages = _string_tuple(jvm_languages, "jvm_languages") \
            if jvm_languages is not None else DEFAULT_ACCESSOR_LANGUAGES
        # Turning this off keeps every Python accessor on the surface, which is
        # the safe direction: it can only add entries, never remove them.
        self.python_source_evidence = bool(python_source_evidence)
        self.origin = origin

    # ---- serialization ---------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": POLICY_VERSION,
            "excluded_segments": list(self.excluded_segments),
            "accessor_languages": list(self.accessor_languages),
            "object_methods": list(self.object_methods),
            "accessor_prefixes": list(self.accessor_prefixes),
            "jvm_languages": list(self.jvm_languages),
            "python_source_evidence": self.python_source_evidence,
        }

    @classmethod
    def from_dict(cls, data: Any, origin: str | None = None) -> "InterfacePolicy":
        if isinstance(data, InterfacePolicy):
            return data
        if not isinstance(data, dict):
            raise ValueError("interface policy must be a JSON object")
        version = str(data.get("version") or POLICY_VERSION)
        if version != POLICY_VERSION:
            raise ValueError(f"unsupported interface policy version: {version}")
        evidence = data.get("python_source_evidence", True)
        if not isinstance(evidence, bool):
            raise ValueError("policy field 'python_source_evidence' must be a boolean")
        return cls(
            excluded_segments=data.get("excluded_segments"),
            accessor_languages=data.get("accessor_languages"),
            object_methods=data.get("object_methods"),
            accessor_prefixes=data.get("accessor_prefixes"),
            jvm_languages=data.get("jvm_languages"),
            python_source_evidence=evidence,
            origin=origin or "file",
        )

    # ---- decisions -------------------------------------------------------

    def path_is_public(self, file_path: str, language: str = "") -> bool:
        """Whether the file's path can carry public surface code."""
        segments = package_segments(file_path)
        excluded = set(self.excluded_segments)
        if is_jvm_source_path(file_path) and (language or "").lower() in self.jvm_languages:
            # ``com.example`` is the Spring Initializr base package, not a
            # samples directory; inside a JVM source tree those names are
            # package naming.
            excluded -= {"example", "examples", "samples"}
        return not {part.lower() for part in segments} & excluded

    def uses_source_evidence(self, language: str) -> bool:
        return (language or "").lower() == "python" and self.python_source_evidence

    def is_accessor_language(self, language: str) -> bool:
        return (language or "").lower() in self.accessor_languages

    def object_method_set(self) -> frozenset[str]:
        return frozenset(self.object_methods)

    def prefix_regex(self) -> re.Pattern[str] | None:
        """Compiled ``getX``-style matcher for the configured prefixes."""
        prefixes = [re.escape(item) for item in self.accessor_prefixes if item]
        if not prefixes:
            return None
        return re.compile(r"^(?:" + "|".join(prefixes) + r")(?=[A-Z_])(\w*)$")


def package_segments(file_path: str) -> list[str]:
    """Path segments carrying package naming, without a JVM build layout."""
    parts = [part for part in str(file_path or "").replace("\\", "/").split("/") if part]
    return parts


def is_jvm_source_path(file_path: str) -> bool:
    lowered = {part.lower() for part in package_segments(file_path)}
    return bool(lowered & set(JVM_SOURCE_ROOTS))


def builtin_policy() -> InterfacePolicy:
    """The defaults, equal to the previously hardcoded rules."""
    return InterfacePolicy(origin="builtin")


def config_path_for(repo_path: str | Path) -> Path:
    return Path(repo_path).expanduser() / CONFIG_RELPATH


def load_policy(path: str | Path) -> InterfacePolicy:
    """Read a declaration; a missing file yields the built-in defaults.

    A malformed declaration raises instead of silently falling back: a repository
    that declared its policy must not be analysed under different rules without
    anyone noticing.
    """
    target = Path(path).expanduser()
    if not target.is_file():
        return builtin_policy()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"interface policy is not readable JSON: {error}") from error
    return InterfacePolicy.from_dict(data, origin=str(target))


def write_policy(path: str | Path, policy: InterfacePolicy) -> None:
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(policy.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
