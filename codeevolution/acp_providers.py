"""ACP agent provider registry: the single source of truth.

A new preset agent is one entry in ``ACP_PROVIDER_SPECS``.  Everything else —
configuration validation, the ``/api/acp-providers`` catalog, the CLI choices,
Pydantic patterns, the ADR runner and the Web dropdowns — is derived from it.

The provider id is the stable identifier stored in configuration; ``label`` is
the product name shown in the UI (proper noun, not translated); ``command`` is
the default adapter argv.  ``opencode`` ships its own ACP server while the other
two use the official Zed adapters through ``npx``.
"""

from __future__ import annotations

import re
from typing import Any

from .platform import join_command

ACP_PROVIDER_SPECS: tuple[dict[str, Any], ...] = (
    {
        "id": "claude",
        "label": "Claude Code",
        "command": [
            "npx",
            "-y",
            "@agentclientprotocol/claude-agent-acp",
        ],
    },
    {
        "id": "codex",
        "label": "Codex",
        "command": [
            "npx",
            "-y",
            "@agentclientprotocol/codex-acp",
        ],
    },
    {
        "id": "opencode",
        "label": "OpenCode",
        "command": ["opencode", "acp"],
    },
)

#: Preset ids in display order.
ACP_PROVIDERS: tuple[str, ...] = tuple(spec["id"] for spec in ACP_PROVIDER_SPECS)

#: Default adapter argv per provider.
DEFAULT_ACP_COMMANDS: dict[str, list[str]] = {
    spec["id"]: list(spec["command"]) for spec in ACP_PROVIDER_SPECS
}

#: Display label per provider.
ACP_PROVIDER_LABELS: dict[str, str] = {
    spec["id"]: str(spec["label"]) for spec in ACP_PROVIDER_SPECS
}


def normalize_provider(value: Any) -> str:
    """Canonical provider id: trimmed, lower-cased; non-strings become ``""``."""
    return value.strip().lower() if isinstance(value, str) else ""


def supported_providers_text() -> str:
    """Comma-separated preset list used inside error messages and help text."""
    return ", ".join(ACP_PROVIDERS)


def acp_provider_pattern(*, include_custom: bool = False) -> str:
    """Regex pattern for Pydantic request models."""
    ids = list(ACP_PROVIDERS) + (["custom"] if include_custom else [])
    return "^(?:" + "|".join(re.escape(item) for item in ids) + ")$"


def provider_catalog() -> list[dict[str, str]]:
    """Public catalog for the Web console (id, label, default command)."""
    return [
        {
            "id": str(spec["id"]),
            "label": str(spec["label"]),
            "command": join_command(spec["command"]),
        }
        for spec in ACP_PROVIDER_SPECS
    ]


__all__ = [
    "ACP_PROVIDERS",
    "ACP_PROVIDER_LABELS",
    "ACP_PROVIDER_SPECS",
    "DEFAULT_ACP_COMMANDS",
    "acp_provider_pattern",
    "normalize_provider",
    "provider_catalog",
    "supported_providers_text",
]
