"""Python property / accessor evidence read from frozen source.

CodeGraph 0.9.x does not persist Python decorators (the ``decorators`` column is
always empty) and Python instance attributes are not graph nodes, so a Python
bean accessor cannot be recognised from the graph alone the way a Java one can.
The snapshot's own source inventory is frozen and readable, so this module
parses it with ``ast`` and answers one narrow question: *is this method a
compiler-grade field accessor?*

Only trivially provable cases count, so real logic is never deleted:

* ``@property`` / ``@cached_property`` whose body is a single ``return self.x``
  is a field read, while ``@property`` that computes something
  (``return self.a + self.b``, ``return self._format == "madr"``) stays;
* ``@x.setter`` / ``@x.getter`` / ``@x.deleter`` whose body is a single
  ``self.x = value`` is a field write;
* ``get_x`` / ``set_x`` / ``is_x`` / ``has_x`` / ``with_x`` methods whose body is
  exactly that read or write of the *matching* attribute.

``get_snapshot(snapshot_id)`` reads a store, not a field, so it is a real API and
survives.  That distinction is why name shape alone is never enough for Python.
"""

from __future__ import annotations

import ast
import re
from typing import Any

PROPERTY = "property"
PROPERTY_MUTATOR = "property_mutator"
FIELD_GETTER = "field_getter"
FIELD_SETTER = "field_setter"
FIELD_PREDICATE = "field_predicate"

BOILERPLATE_KINDS = frozenset({
    PROPERTY, PROPERTY_MUTATOR, FIELD_GETTER, FIELD_SETTER, FIELD_PREDICATE,
})

_PROPERTY_DECORATORS = frozenset({"property", "cached_property", "abstractproperty"})
_MUTATOR_SUFFIXES = (".setter", ".getter", ".deleter")

# ``get_id`` / ``set_id`` / ``is_paid`` / ``has_items`` / ``with_note``.
_ACCESSOR_NAME = re.compile(r"^(get|set|is|has|with)_([a-z][a-z0-9_]*)$")


def _field(row: Any, key: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(key, default)
    return getattr(row, key, default)


def _decorator_name(node: ast.expr) -> str:
    try:
        return ast.unparse(node)
    except Exception:  # pragma: no cover - defensive for exotic ASTs
        return ""


def _normalized(attribute: str) -> str:
    """``_full_name`` / ``fullName`` -> ``fullname`` for suffix comparison."""
    return (attribute or "").lstrip("_").replace("_", "").lower()


def _body(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.stmt]:
    """Statements without a leading docstring."""
    body = list(node.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        if isinstance(body[0].value.value, str):
            body = body[1:]
    return body


def _self_attribute(node: ast.expr) -> str | None:
    """``self.x`` -> ``x`` (``self._x`` -> ``_x``)."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        return node.attr
    return None


def _read_attribute(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The field a method trivially reads, if that is all it does."""
    body = _body(node)
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return None
    value = body[0].value
    if value is None:
        return None
    # ``return bool(self.x)`` / ``return self.x is not None`` style predicates.
    if isinstance(value, ast.Call) and len(value.args) == 1:
        name = _decorator_name(value.func)
        if name in {"bool", "int", "str", "len"}:
            return _self_attribute(value.args[0])
    return _self_attribute(value)


def _write_attribute(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
    """The field a method trivially writes from its argument, if that is all."""
    body = _body(node)
    if len(body) != 1 or not isinstance(body[0], ast.Assign):
        return None
    assign = body[0]
    if len(assign.targets) != 1:
        return None
    target = _self_attribute(assign.targets[0])
    if target is None or not isinstance(assign.value, ast.Name):
        return None
    args = {arg.arg for arg in node.args.args + node.args.kwonlyargs}
    args.discard("self")
    args.discard("cls")
    return target if {assign.value.id} <= args else None


def _argument_count(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    args = [arg for arg in node.args.args if arg.arg not in {"self", "cls"}]
    args += [arg for arg in node.args.kwonlyargs]
    if node.args.vararg or node.args.kwarg:
        return -1
    return len(args)


def classify(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """How this Python method accesses a field, or ``""`` when it is real code."""
    decorators = {_decorator_name(item) for item in node.decorator_list}
    if decorators & _PROPERTY_DECORATORS:
        # A property is a field read only when its body proves nothing else.
        return PROPERTY if _read_attribute(node) else ""
    if any(name.endswith(_MUTATOR_SUFFIXES) for name in decorators):
        return PROPERTY_MUTATOR if _write_attribute(node) else ""

    match = _ACCESSOR_NAME.match(node.name or "")
    if not match:
        return ""
    kind, suffix = match.groups()
    argument_count = _argument_count(node)
    if kind in {"get", "with"} and argument_count != 0:
        return ""
    if kind in {"set", "with"} and argument_count != 1:
        return ""
    if kind in {"is", "has"} and argument_count != 0:
        return ""

    attribute = _read_attribute(node) if kind != "set" else _write_attribute(node)
    if attribute is None:
        return ""
    if _normalized(attribute) != _normalized(suffix):
        # ``get_days_until(other)`` reading another object's field is a query.
        return ""
    if kind == "set":
        return FIELD_SETTER
    if kind in {"is", "has"}:
        return FIELD_PREDICATE
    return FIELD_GETTER


class PythonAccessorIndex:
    """Lazily parsed, per-file accessor classification for Python methods."""

    def __init__(self, source_provider: Any = None):
        self.provider = source_provider
        self._provider = source_provider
        self._files: dict[str, dict[str, list[tuple[int, str]]]] = {}
        self._unparsable: set[str] = set()

    def enabled(self) -> bool:
        return self._provider is not None and callable(
            getattr(self._provider, "read_text", None)
        )

    def _entries(self, file_path: str) -> dict[str, list[tuple[int, str]]]:
        if file_path in self._files:
            return self._files[file_path]
        index: dict[str, list[tuple[int, str]]] = {}
        self._files[file_path] = index
        if not self.enabled() or file_path in self._unparsable:
            return index
        try:
            text = self._provider.read_text(file_path)
        except Exception:
            text = None
        if text is None:
            self._unparsable.add(file_path)
            return index
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError):
            self._unparsable.add(file_path)
            return index
        for class_node in ast.walk(tree):
            if not isinstance(class_node, ast.ClassDef):
                continue
            for item in class_node.body:
                if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                # Every method is recorded, including the ones that are real
                # code: a property and its ``@x.setter`` share a name, so the
                # exact line is the only reliable key and a missing entry would
                # let the sibling's classification leak onto it.
                index.setdefault(item.name, []).append((item.lineno, classify(item)))
        return index

    def kind_of(self, file_path: str, name: str, start_line: int) -> str:
        """Classification of the method at ``start_line`` (nearest match fallback).

        Overload-style duplicates (``total`` property and ``total`` setter) share
        a name, so an exact line match wins; the nearest match is only a
        tolerance for graph/source line drift.
        """
        candidates = self._entries(file_path).get(name or "")
        if not candidates:
            return ""
        line = int(start_line or 0)
        for candidate_line, kind in candidates:
            if candidate_line == line:
                return kind
        _, kind = min(candidates, key=lambda item: abs(item[0] - line))
        return kind

    def is_boilerplate(self, row: Any, owner: str | None = None) -> bool:
        """True when a Python method is a provable field accessor."""
        del owner  # accessor evidence is per definition, not per class
        if not self.enabled():
            return False
        if (_field(row, "kind") or "").strip().lower() != "method":
            # A module-level ``get_x`` is an ordinary function, not a property.
            return False
        file_path = _field(row, "file_path") or ""
        name = (_field(row, "name") or "").strip()
        if not file_path or not name:
            return False
        return self.kind_of(file_path, name, _field(row, "start_line") or 0) in BOILERPLATE_KINDS


_CACHE: dict[int, PythonAccessorIndex] = {}


def accessor_index(source_provider: Any) -> PythonAccessorIndex | None:
    """A cached index for ``source_provider``, or ``None`` when unreadable.

    Per-file parses are cached inside the index, so one index per snapshot
    handle turns the parse cost into a one-off per touched file.  The cache is
    keyed by object identity and holds a weak reference, so a closed snapshot
    handle drops its parse results instead of leaking them.
    """
    if source_provider is None:
        return None
    key = id(source_provider)
    cached = _CACHE.get(key)
    if cached is not None and cached.provider is source_provider:
        return cached
    index = PythonAccessorIndex(source_provider)
    if not index.enabled():
        return None
    try:
        import weakref

        _CACHE[key] = index
        weakref.finalize(source_provider, _CACHE.pop, key, None)
    except TypeError:  # pragma: no cover - non-weakrefable providers
        pass
    return index
