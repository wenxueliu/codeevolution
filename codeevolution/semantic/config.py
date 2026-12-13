"""Environment-backed semantic service configuration.

Two transports are supported:

* ``provider`` omitted / ``openai`` — OpenAI-compatible HTTP (default, legacy
  config shape preserved);
* ``provider: acp`` — an ACP agent adapter over stdio (claude / codex /
  opencode or a custom command).
"""

import os

from ..infrastructure.llm_config_store import LLMConfigStore
from ..paths import environment_value

OPENAI_PROVIDER = "openai"
ACP_PROVIDER = "acp"
PROVIDERS = (OPENAI_PROVIDER, ACP_PROVIDER)


def _environment_bool(name: str, default: bool = False) -> bool:
    value = environment_value(name)
    if not value:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _environment_int(name: str, default: int) -> int:
    value = environment_value(name)
    try:
        return int(value) if value else default
    except (TypeError, ValueError):
        return default


def get_environment_acp_config() -> dict | None:
    """ACP configuration from the environment, or None when not selected."""
    provider = (environment_value("CODEEVOLUTION_LLM_PROVIDER", "") or "").strip().lower()
    if provider != ACP_PROVIDER:
        return None
    acp_provider = (
        environment_value("CODEEVOLUTION_ACP_PROVIDER", "claude") or "claude"
    ).strip().lower()
    command = (environment_value("CODEEVOLUTION_ACP_COMMAND", "") or "").strip()
    return {
        "provider": ACP_PROVIDER,
        "model": environment_value("CODEEVOLUTION_LLM_MODEL", f"acp:{acp_provider}"),
        "api_key": "",
        "api_base": "",
        "acp_provider": acp_provider,
        "acp_command": command,
        "acp_cwd": (environment_value("CODEEVOLUTION_ACP_CWD", "") or "").strip(),
        "acp_permission_policy": (
            environment_value("CODEEVOLUTION_ACP_PERMISSION_POLICY", "deny") or "deny"
        ).strip(),
        "acp_timeout_seconds": _environment_int("CODEEVOLUTION_ACP_TIMEOUT", 300),
        "acp_idle_timeout_seconds": _environment_int(
            "CODEEVOLUTION_ACP_IDLE_TIMEOUT", 300
        ),
        "disable_ssl_verification": False,
    }


def get_environment_llm_config() -> dict | None:
    acp = get_environment_acp_config()
    if acp is not None:
        return acp
    api_key = os.environ.get("OPENAI_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        return None
    model = environment_value("CODEEVOLUTION_LLM_MODEL", "gpt-4o-mini")
    if "claude" in model.lower():
        api_key = os.environ.get("ANTHROPIC_API_KEY", api_key)
    return {
        "api_key": api_key,
        "model": model,
        "api_base": environment_value("CODEEVOLUTION_LLM_BASE"),
        "disable_ssl_verification": _environment_bool(
            "CODEEVOLUTION_LLM_DISABLE_SSL"
        ),
    }


def get_llm_provider(config: dict | None) -> str:
    """Transport name of a resolved config; legacy configs are OpenAI HTTP."""
    provider = str((config or {}).get("provider") or "").strip().lower()
    return provider if provider in PROVIDERS else OPENAI_PROVIDER


def get_llm_config() -> dict | None:
    """Resolve environment configuration first, then the page-managed config."""
    return get_environment_llm_config() or LLMConfigStore().load()


def get_llm_config_status() -> dict:
    environment = get_environment_llm_config()
    stored = LLMConfigStore().load()
    effective = environment or stored
    provider = get_llm_provider(effective)
    status = {
        "available": effective is not None,
        "source": "environment" if environment else ("page" if stored else "none"),
        "provider": provider,
        "model": effective.get("model", "") if effective else "",
        "api_base": effective.get("api_base", "") if effective else "",
        "disable_ssl_verification": bool(
            effective and effective.get("disable_ssl_verification", False)
        ),
        "api_key_configured": bool(effective and effective.get("api_key")),
        "stored_configured": stored is not None,
        "environment_override": environment is not None,
    }
    if provider == ACP_PROVIDER and effective:
        status.update(
            {
                "acp_provider": effective.get("acp_provider", ""),
                "acp_command": effective.get("acp_command", ""),
                "acp_cwd": effective.get("acp_cwd", ""),
                "acp_permission_policy": effective.get(
                    "acp_permission_policy", "deny"
                ),
                "acp_timeout_seconds": effective.get("acp_timeout_seconds", 300),
                "acp_idle_timeout_seconds": effective.get(
                    "acp_idle_timeout_seconds", 300
                ),
            }
        )
    return status
