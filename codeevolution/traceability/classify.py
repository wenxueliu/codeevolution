"""Classify commits into change types and derive a feature scope."""

from __future__ import annotations

import re

from .model import Commit
from .paths import (
    dominant_scope,
    is_noise_path,
    is_test_path,
    normalize_scope,
    split_conventional,
)

_FIX_WORDS = re.compile(r"(\bfix(es|ed)?\b|\bbug\b|\bhotfix\b|修复|修 bug|修正|回退)", re.IGNORECASE)
_REFACTOR_WORDS = re.compile(r"(\brefactor\b|\brestructur|\brename\b|重构|重命名)", re.IGNORECASE)
_DOC_SUFFIXES = (".md", ".txt", ".rst")

_TYPE_MAP = {
    "feat": "feature",
    "fix": "fix",
    "revert": "fix",
    "perf": "feature",
    "refactor": "refactor",
    "test": "test",
    "doc": "docs",
    "docs": "docs",
    "chore": "chore",
    "build": "chore",
    "ci": "chore",
    "style": "chore",
}


def classify(commit: Commit) -> Commit:
    """Fill ``change_type`` and ``scope`` in place and return the commit."""
    kind, scope, _rest = split_conventional(commit.subject)
    commit.change_type = _change_type(kind, commit)
    commit.scope = scope or dominant_scope([item.path for item in commit.files])
    return commit


def _change_type(kind: str, commit: Commit) -> str:
    if commit.is_merge:
        return "merge"
    if kind in _TYPE_MAP:
        return _TYPE_MAP[kind]

    paths = [item.path for item in commit.files]
    if paths and all(is_test_path(path) for path in paths):
        return "test"
    if paths and all(is_noise_path(path) for path in paths):
        return "docs" if any(path.lower().endswith(_DOC_SUFFIXES) for path in paths) else "chore"

    subject = commit.subject or ""
    if _FIX_WORDS.search(subject):
        return "fix"
    if _REFACTOR_WORDS.search(subject):
        return "refactor"
    return "feature"


def feature_scope(commit: Commit) -> str:
    """Normalised scope used by clustering; never empty."""
    return normalize_scope(commit.scope) if commit.scope else dominant_scope(
        [item.path for item in commit.files]
    )


def is_feature_bearing(commit: Commit) -> bool:
    """True when a commit can stand for a requirement."""
    return commit.change_type == "feature" and any(
        not item.is_noise and not item.is_test for item in commit.files
    )
