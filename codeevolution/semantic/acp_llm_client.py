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
import threading
import time
from pathlib import Path
from typing import Any

from ..acp_providers import (
    ACP_PROVIDERS,
    DEFAULT_ACP_COMMANDS,
    normalize_provider,
    supported_providers_text,
)
from ..paths import data_dir
from ..platform import split_command
from .acp_client import ACPClient, ACPError, agent_text

logger = logging.getLogger(__name__)

ACP_PERMISSION_POLICIES = ("deny", "allow_once", "deny_edit")
DEFAULT_PERMISSION_POLICY = "deny"
DEFAULT_TIMEOUT_SECONDS = 300
DEFAULT_IDLE_TIMEOUT_SECONDS = 300
# Fallback for agents that do not implement session/close: recycle the whole
# adapter process after this many prompts so abandoned sessions stay bounded.
MAX_SESSIONS_PER_PROCESS = 10
SESSION_CLOSE_TIMEOUT_SECONDS = 30


class ACPConfigError(RuntimeError):
    """The ACP section of the model configuration cannot be resolved."""


def resolve_acp_command(config: dict[str, Any]) -> list[str]:
    """Resolve the configured adapter argv.

    ``acp_command`` (page or ``CODEEVOLUTION_ACP_COMMAND``) wins so a wrapper or
    a locally installed adapter can be used; otherwise the provider preset is
    used and an unknown provider is rejected by name.
    """
    raw = config.get("acp_command") or ""
    if str(raw).strip():
        try:
            argv = split_command(raw)
        except ValueError as error:
            raise ACPConfigError(f"ACP 命令无法解析：{error}") from error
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


def _idle_timeout(config: dict[str, Any]) -> float:
    """Seconds an idle adapter process is kept before it is closed."""
    try:
        value = float(
            config.get("acp_idle_timeout_seconds") or DEFAULT_IDLE_TIMEOUT_SECONDS
        )
    except (TypeError, ValueError):
        value = DEFAULT_IDLE_TIMEOUT_SECONDS
    return max(5.0, min(value, 3600.0))


class ACPLLMClient:
    """``LLMClient`` implementation backed by a reusable ACP adapter.

    One adapter process (and its ``initialize`` handshake) is kept alive across
    completions, because spawning ``claude-agent-acp`` / ``npx`` per explanation
    is the dominant cost.  Every completion opens a fresh ``session/new`` so
    answers never inherit the previous prompt's context, and the process is
    closed after ``acp_idle_timeout_seconds`` of inactivity.

    Concurrent completions serialize on one adapter: ACP drives a single prompt
    at a time per process.  Callers share one instance through
    ``build_llm_client`` so a batch of explanations reuses the same process.
    """

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self._lock = threading.RLock()
        self._client: ACPClient | None = None
        self._idle_timer: threading.Timer | None = None
        self._last_used = 0.0
        self._closed = False
        self._sessions = 0
        self._sessions_on_process = 0

    @property
    def connected(self) -> bool:
        return self._client is not None

    @property
    def closed(self) -> bool:
        return self._closed

    def _cancel_idle_timer(self) -> None:
        timer = self._idle_timer
        self._idle_timer = None
        if timer is not None:
            timer.cancel()

    def _ensure_connection(self) -> ACPClient:
        if self._closed:
            raise ACPError("ACP client has been closed")
        if self._client is not None:
            return self._client
        command = resolve_acp_command(self.config)
        workspace = acp_workspace(self.config)
        client = ACPClient(
            command,
            cwd=str(workspace),
            permission_policy=_permission_policy(self.config),
        )
        try:
            client.start()
            # The first `npx` run downloads the adapter; a 120s cap killed the
            # install halfway and left a truncated Claude binary behind.  Give
            # initialize the full prompt timeout (default 300s) instead.
            client.initialize(timeout=_timeout(self.config))
        except Exception:
            client.close()
            raise
        self._client = client
        self._sessions_on_process = 0
        return client

    def _drop_connection(self) -> None:
        client = self._client
        self._client = None
        self._sessions_on_process = 0
        if client is not None:
            client.close()

    def _schedule_idle_close(self) -> None:
        self._cancel_idle_timer()
        timer = threading.Timer(_idle_timeout(self.config), self._close_if_idle)
        timer.daemon = True
        self._idle_timer = timer
        timer.start()

    def _close_if_idle(self) -> None:
        with self._lock:
            if self._closed:
                return
            if self._last_used and (
                time.monotonic() - self._last_used < _idle_timeout(self.config)
            ):
                # A prompt started after the timer was armed; re-arm instead of
                # tearing down a live adapter.
                self._schedule_idle_close()
                return
            client = self._client
            self._client = None
            self._idle_timer = None
        if client is not None:
            client.close()
            logger.info(
                "ACP model client closed after %.0fs idle",
                _idle_timeout(self.config),
            )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._cancel_idle_timer()
            client = self._client
            self._client = None
        if client is not None:
            client.close()

    def _release_session(self, client: ACPClient) -> None:
        """Close the finished session, or recycle the process as a fallback.

        Agents that advertise ``sessionCapabilities.close`` get one
        ``session/close`` per prompt, so the process and its initialize
        handshake stay warm without keeping abandoned sessions alive.  Agents
        without that capability leave sessions until the process exits, so the
        process is recycled after a bounded number of sessions instead.  A
        failed graceful close also drops the process: its state is unknown and
        the next call reconnects fresh.  Session history on disk is untouched.
        """
        if client.supports_session_close():
            try:
                client.close_session(
                    timeout=min(SESSION_CLOSE_TIMEOUT_SECONDS, _timeout(self.config))
                )
            except Exception as error:
                # Cleanup must never turn a completed answer into a failure.
                logger.warning(
                    "ACP session close failed; recycling adapter: %s", error
                )
                self._drop_connection()
            return
        if self._sessions_on_process >= MAX_SESSIONS_PER_PROCESS:
            logger.info(
                "ACP adapter recycled after %s sessions (session/close unsupported)",
                self._sessions_on_process,
            )
            self._drop_connection()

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
        with self._lock:
            self._cancel_idle_timer()
            logger.info(
                "ACP model request started provider=%s prompt_chars=%s",
                acp_provider_name(self.config),
                len(prompt),
            )
            try:
                client = self._ensure_connection()
                # A fresh session per prompt keeps explanations independent;
                # only the process and its initialize handshake are reused.
                client.new_session(timeout=min(120.0, _timeout(self.config)))
                self._sessions += 1
                self._sessions_on_process += 1
                result = client.prompt(prompt, timeout=_timeout(self.config))
            except (ACPError, ACPConfigError, OSError) as error:
                # A dead pipe or a bad turn invalidates the process; the next
                # call reconnects instead of reusing a broken adapter.
                self._drop_connection()
                self._last_used = time.monotonic()
                self._schedule_idle_close()
                logger.warning(
                    "ACP model request failed provider=%s duration_seconds=%.2f",
                    acp_provider_name(self.config),
                    time.monotonic() - started,
                    exc_info=True,
                )
                return json.dumps({"error": str(error)}, ensure_ascii=False)
            except Exception as error:  # never let transport errors escape as None
                self._drop_connection()
                self._last_used = time.monotonic()
                self._schedule_idle_close()
                logger.exception(
                    "ACP model request crashed provider=%s",
                    acp_provider_name(self.config),
                )
                return json.dumps({"error": str(error)}, ensure_ascii=False)
            self._release_session(client)
            self._last_used = time.monotonic()
            self._schedule_idle_close()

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
            "stop_reason=%s sessions=%s duration_seconds=%.2f",
            model,
            acp_provider_name(self.config),
            len(text),
            result.stop_reason,
            self._sessions,
            time.monotonic() - started,
        )
        return text


__all__ = [
    "ACP_PROVIDERS",
    "ACP_PERMISSION_POLICIES",
    "ACPConfigError",
    "ACPLLMClient",
    "DEFAULT_ACP_COMMANDS",
    "DEFAULT_IDLE_TIMEOUT_SECONDS",
    "DEFAULT_PERMISSION_POLICY",
    "DEFAULT_TIMEOUT_SECONDS",
    "acp_provider_name",
    "acp_workspace",
    "normalize_provider",
    "resolve_acp_command",
    "supported_providers_text",
]
