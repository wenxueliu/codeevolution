"""ACP-backed model client for one-shot completions.

Every CodeEvolution model call (ADR drafts, code/interface explanations,
business rules, taxonomy, assistant chat) goes through ``LLMClient``.  The
OpenAI adapter talks HTTP; this adapter drives an ACP agent over stdio:
``initialize`` → ``session/new`` → ``session/prompt`` → collect the
``agent_message_chunk`` text → ``close``.

The ACP agent's own tools are not used here: the turn is a single prompt (the
instruction already contains the code/prompt) and permissions default to
``deny`` so a coding adapter cannot modify the workspace while answering.
"""

from __future__ import annotations

import json
import logging
import shlex
import time
from pathlib import Path
from typing import Any

from ..paths import data_dir
from .acp_client import ACPClient, ACPError, agent_text

logger = logging.getLogger(__name__)

#: Providers with a published ACP adapter command (see harness_framework).
ACP_PROVIDERS = ("claude", "codex", "opencode")

#: Default adapter argv per provider; ``opencode`` ships its own ACP server.
DEFAULT_ACP_COMMANDS: dict[str, list[str]] = {
    "claude": ["npx", "-y", "@agentclientprotocol/claude-agent-acp"],
    "codex": ["npx", "-y", "@agentclientprotocol/codex-acp"],
    "opencode": ["opencode", "acp"],
}

ACP_PERMISSION_POLICIES = ("deny", "allow_once", "deny_edit")
DEFAULT_PERMISSION_POLICY = "deny"
DEFAULT_TIMEOUT_SECONDS = 300


class ACPConfigError(RuntimeError):
    """The ACP section of the model configuration cannot be resolved."""


def normalize_provider(value: Any) -> str:
    return value.strip().lower() if isinstance(value, str) else ""


def supported_providers_text() -> str:
    return ", ".join(ACP_PROVIDERS)


def resolve_acp_command(config: dict[str, Any]) -> list[str]:
    """Resolve the configured adapter argv.

    ``acp_command`` (page or ``CODEEVOLUTION_ACP_COMMAND``) wins so a wrapper or
    a locally installed adapter can be used; otherwise the provider preset is
    used and an unknown provider is rejected by name.
    """
    raw = str(config.get("acp_command") or "").strip()
    if raw:
        argv = shlex.split(raw)
        if not argv:
            raise ACPConfigError("ACP 命令不能为空")
        return argv
    provider = normalize_provider(config.get("acp_provider") or "claude")
    if provider == "custom":
        raise ACPConfigError("自定义 ACP 适配器需要配置 command")
    preset = DEFAULT_ACP_COMMANDS.get(provider)
    if not preset:
        raise ACPConfigError(
            f"不支持的 ACP Agent: {provider or '<empty>'}（可选: {supported_providers_text()}）"
        )
    return list(preset)


def acp_provider_name(config: dict[str, Any]) -> str:
    """Provider label for status/logging/UI."""
    return normalize_provider(config.get("acp_provider")) or "claude"


def acp_workspace(config: dict[str, Any]) -> Path:
    """Session cwd for a prompt-only turn.

    ACP adapters require a real directory.  The default is a dedicated scratch
    workspace so an adapter can never pick a repository by accident.
    """
    raw = str(config.get("acp_cwd") or "").strip()
    path = Path(raw).expanduser() if raw else data_dir() / "acp-workspace"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _timeout(config: dict[str, Any]) -> float:
    try:
        value = float(config.get("acp_timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        value = DEFAULT_TIMEOUT_SECONDS
    return max(10.0, min(value, 3600.0))


def _permission_policy(config: dict[str, Any]) -> str:
    policy = str(config.get("acp_permission_policy") or DEFAULT_PERMISSION_POLICY).strip()
    return policy if policy in ACP_PERMISSION_POLICIES else DEFAULT_PERMISSION_POLICY


class ACPLLMClient:
    """``LLMClient`` implementation backed by one ACP turn per completion."""

    def __init__(self, config: dict[str, Any]):
        self.config = config

    def complete(
        self,
        prompt: str,
        max_tokens: int = 800,
        temperature: float = 0.2,
        extra: dict | None = None,
    ) -> str | None:
        # max_tokens/temperature/extra are OpenAI request fields; ACP has no
        # equivalent and the prompt already carries the output contract.
        model = str(self.config.get("model") or "")
        started = time.monotonic()
        logger.info(
            "ACP model request started provider=%s prompt_chars=%s",
            acp_provider_name(self.config),
            len(prompt),
        )
        try:
            command = resolve_acp_command(self.config)
            workspace = acp_workspace(self.config)
            client = ACPClient(
                command,
                cwd=str(workspace),
                permission_policy=_permission_policy(self.config),
            )
            try:
                client.start()
                client.initialize(timeout=min(120.0, _timeout(self.config)))
                client.new_session(timeout=min(60.0, _timeout(self.config)))
                result = client.prompt(prompt, timeout=_timeout(self.config))
            finally:
                client.close()
        except (ACPError, ACPConfigError, OSError) as error:
            logger.warning(
                "ACP model request failed provider=%s duration_seconds=%.2f",
                acp_provider_name(self.config),
                time.monotonic() - started,
                exc_info=True,
            )
            return json.dumps({"error": str(error)}, ensure_ascii=False)
        except Exception as error:  # never let transport errors escape as None
            logger.exception(
                "ACP model request crashed provider=%s",
                acp_provider_name(self.config),
            )
            return json.dumps({"error": str(error)}, ensure_ascii=False)

        text = agent_text(result.updates).strip()
        if not text:
            return json.dumps(
                {
                    "error": (
                        "ACP 未返回文本"
                        f"（stop_reason={result.stop_reason or 'unknown'}）"
                    )
                },
                ensure_ascii=False,
            )
        logger.info(
            "ACP model request finished model=%s provider=%s response_chars=%s "
            "stop_reason=%s duration_seconds=%.2f",
            model,
            acp_provider_name(self.config),
            len(text),
            result.stop_reason,
            time.monotonic() - started,
        )
        return text


__all__ = [
    "ACP_PROVIDERS",
    "ACP_PERMISSION_POLICIES",
    "ACPConfigError",
    "ACPLLMClient",
    "DEFAULT_ACP_COMMANDS",
    "DEFAULT_PERMISSION_POLICY",
    "DEFAULT_TIMEOUT_SECONDS",
    "acp_provider_name",
    "acp_workspace",
    "normalize_provider",
    "resolve_acp_command",
    "supported_providers_text",
]
