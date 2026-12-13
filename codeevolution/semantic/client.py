"""LLM transport port and OpenAI adapter."""

import json
import logging
import threading
import time
from typing import Protocol

# Which (api_base, model) endpoints accept the `thinking` request param.
# None = unknown, True = supported, False = rejected (fall back to plain calls).
_THINKING_SUPPORT: dict[tuple[str | None, str], bool] = {}
logger = logging.getLogger(__name__)


class LLMClient(Protocol):
    def complete(
        self,
        prompt: str,
        max_tokens: int = 800,
        temperature: float = 0.2,
        extra: dict | None = None,
    ) -> str | None: ...


_ACP_CLIENT_KEYS = (
    "acp_provider",
    "acp_command",
    "acp_cwd",
    "acp_permission_policy",
    "acp_timeout_seconds",
    "acp_idle_timeout_seconds",
)
_ACP_CLIENTS: dict[tuple, "LLMClient"] = {}
_ACP_CLIENTS_LOCK = threading.Lock()


def _acp_client_key(config: dict) -> tuple:
    return tuple(str(config.get(field) or "") for field in _ACP_CLIENT_KEYS)


def build_llm_client(config: dict) -> LLMClient:
    """Select the transport declared by the configuration.

    ``provider="acp"`` drives an ACP agent over stdio (see
    ``semantic/acp_llm_client.py``); anything else keeps the OpenAI-compatible
    HTTP adapter.  Every call site must go through this factory so the switch
    applies to ADR, explanations and knowledge extraction alike.

    ACP clients are shared per configuration: spawning an adapter process for
    every explanation is the dominant cost, so the process is reused across
    calls (each completion still opens a fresh ACP session).  The pooled client
    closes itself after ``acp_idle_timeout_seconds``; call
    :func:`close_shared_llm_clients` on shutdown or after a configuration
    change.
    """
    provider = str(config.get("provider") or "openai").strip().lower()
    if provider == "acp":
        from .acp_llm_client import ACPLLMClient

        key = _acp_client_key(config)
        with _ACP_CLIENTS_LOCK:
            client = _ACP_CLIENTS.get(key)
            if client is None or getattr(client, "closed", False):
                client = ACPLLMClient(config)
                _ACP_CLIENTS[key] = client
            return client
    return OpenAILLMClient(config)


def close_shared_llm_clients() -> None:
    """Close every pooled ACP adapter process (shutdown/config change)."""
    with _ACP_CLIENTS_LOCK:
        clients = list(_ACP_CLIENTS.values())
        _ACP_CLIENTS.clear()
    for client in clients:
        close = getattr(client, "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # shutdown must not fail on one adapter
                logger.debug("failed to close pooled LLM client", exc_info=True)


def _int_or_none(value) -> int | None:
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class OpenAILLMClient:
    def __init__(self, config: dict):
        self.config = config

    def complete(
        self,
        prompt: str,
        max_tokens: int = 800,
        temperature: float = 0.2,
        extra: dict | None = None,
    ) -> str | None:
        started = time.monotonic()
        model = self.config.get("model", "")
        api_base = self.config.get("api_base", "")
        logger.info(
            "LLM request started model=%s api_base=%s prompt_chars=%s max_tokens=%s",
            model, api_base, len(prompt), max_tokens,
        )
        try:
            from openai import OpenAI
        except ImportError:
            # Not "no content": surface the real cause so callers don't
            # misreport it as a silent empty reply.
            return json.dumps(
                {"error": "openai 包未安装：请先执行 pip install 'openai>=1.0,<3'"}
            )
        http_client = None
        try:
            # max_output_tokens（可选）：设置了就作为本次输出预算，覆盖各调用点的小默认值。
            # 未设置则用调用点自己的 max_tokens。
            configured_output = _int_or_none(self.config.get("max_output_tokens"))
            budget = configured_output if configured_output is not None else max_tokens

            # context_window（可选）：发送前粗略估算提示词 token 数，提前拦截可能溢出的请求。
            # 无 tokenizer，按"约 2 字符 ≈ 1 token"保守估算（中文 ~1 字符/token、英文 ~3-4 字符/token）。
            context_window = _int_or_none(self.config.get("context_window"))
            if context_window and (len(prompt) + 1) // 2 + budget > context_window:
                logger.warning(
                    "LLM request rejected before transport model=%s reason=context_window prompt_chars=%s budget=%s context_window=%s",
                    model, len(prompt), budget, context_window,
                )
                return json.dumps(
                    {
                        "error": (
                            f"提示词可能超出上下文窗口（估算输入约 {(len(prompt) + 1) // 2} token "
                            f"+ 输出 {budget} token > {context_window}）。"
                            "请在 LLM 设置中调大 context_window 或调小单次输出上限。"
                        )
                    }
                )

            client_options = {
                "api_key": self.config["api_key"],
                "base_url": self.config["api_base"] or None,
            }
            if self.config.get("disable_ssl_verification", False):
                # The OpenAI SDK delegates HTTP(S) transport to httpx. Use a
                # dedicated client only when explicitly requested so normal
                # HTTPS keeps certificate verification enabled by default.
                import httpx

                http_client = httpx.Client(verify=False)
                client_options["http_client"] = http_client
            client = OpenAI(**client_options)
            kwargs = {
                "model": self.config["model"],
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
                "max_tokens": budget,
            }
            if extra:
                # e.g. {"response_format": {"type": "json_object"}} for
                # structured-output tasks such as the business taxonomy.
                kwargs.update(extra)
            if self.config.get("disable_thinking", True):
                endpoint = (self.config.get("api_base") or None, self.config["model"])
                if _THINKING_SUPPORT.get(endpoint) is not False:
                    try:
                        response = client.chat.completions.create(
                            **kwargs, extra_body={"thinking": {"type": "disabled"}}
                        )
                        _THINKING_SUPPORT[endpoint] = True
                        return response.choices[0].message.content
                    except Exception:
                        # Endpoint rejected the param (or failed with it); retry plain.
                        logger.warning(
                            "LLM request with thinking flag failed; retrying plain request model=%s api_base=%s",
                            model, api_base, exc_info=True,
                        )
                        _THINKING_SUPPORT[endpoint] = False
            response = client.chat.completions.create(**kwargs)
            content = response.choices[0].message.content
            logger.info(
                "LLM request finished model=%s api_base=%s response_chars=%s duration_seconds=%.2f",
                model, api_base, len(content or ""), time.monotonic() - started,
            )
            return content
        except Exception as error:
            logger.exception(
                "LLM request failed model=%s api_base=%s duration_seconds=%.2f",
                model, api_base, time.monotonic() - started,
            )
            return json.dumps({"error": str(error)})
        finally:
            if http_client is not None:
                http_client.close()
