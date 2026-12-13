"""User-managed LLM configuration with private, atomic persistence.

Supports two transports:

* ``openai`` (default, key omitted for backwards-compatible files) — an
  OpenAI-compatible HTTP endpoint, requires ``api_key`` + ``model``;
* ``acp`` — an ACP agent adapter, requires a provider preset or a custom
  command and has no API key.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from ..paths import data_dir
from ..platform import (
    atomic_replace,
    ensure_supported_storage_path,
    fsync_directory,
    fsync_file,
    set_private_permissions,
)

PROVIDERS = ("openai", "acp")
ACP_PROVIDERS = ("claude", "codex", "opencode")
ACP_PERMISSION_POLICIES = ("deny", "allow_once", "deny_edit")
ACP_FIELDS = (
    "acp_provider",
    "acp_command",
    "acp_cwd",
    "acp_permission_policy",
    "acp_timeout_seconds",
    "acp_idle_timeout_seconds",
)


def normalize_provider(value) -> str:
    provider = str(value or "").strip().lower()
    return provider or "openai"


def _optional_int(value) -> int | None:
    """Coerce a config value to a positive int, or None when blank/invalid."""
    if value in (None, ""):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class LLMConfigStore:
    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else data_dir() / "llm-config.json"

    def load(self) -> dict | None:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return None
        provider = normalize_provider(data.get("provider"))
        if provider not in PROVIDERS:
            return None
        api_key = str(data.get("api_key") or "").strip()
        model = str(data.get("model") or "").strip()
        if provider == "acp":
            result = {
                "provider": "acp",
                "model": model,
                "api_key": "",
                "api_base": "",
            }
            for key in ACP_FIELDS:
                if key in data:
                    result[key] = data[key]
            result.setdefault("acp_provider", "claude")
            result.setdefault("acp_command", "")
            result.setdefault("acp_cwd", "")
            result.setdefault("acp_permission_policy", "deny")
            result.setdefault("acp_timeout_seconds", 300)
            result.setdefault("acp_idle_timeout_seconds", 300)
            if result["acp_provider"] == "custom" and not result["acp_command"]:
                return None
            if result["acp_provider"] not in ACP_PROVIDERS + ("custom",):
                return None
            return result
        if not api_key or not model:
            return None
        result = {
            "api_key": api_key,
            "model": model,
            "api_base": str(data.get("api_base") or "").strip(),
        }
        if "disable_thinking" in data:
            result["disable_thinking"] = bool(data["disable_thinking"])
        if "disable_ssl_verification" in data:
            result["disable_ssl_verification"] = bool(data["disable_ssl_verification"])
        if "context_window" in data:
            result["context_window"] = _optional_int(data["context_window"])
        if "max_output_tokens" in data:
            result["max_output_tokens"] = _optional_int(data["max_output_tokens"])
        return result

    def save(self, config: dict) -> dict:
        provider = normalize_provider(config.get("provider"))
        if provider not in PROVIDERS:
            raise ValueError(f"不支持的接入方式：{provider}（可选: openai, acp）")
        api_key = str(config.get("api_key") or "").strip()
        model = str(config.get("model") or "").strip()
        if provider == "acp":
            payload = self._acp_payload(config, model=model)
        else:
            if not api_key:
                raise ValueError("API Key 不能为空")
            if not model:
                raise ValueError("模型名称不能为空")
            payload = {
                "api_key": api_key,
                "model": model,
                "api_base": str(config.get("api_base") or "").strip(),
            }
            for key in (
                "disable_thinking",
                "disable_ssl_verification",
                "context_window",
                "max_output_tokens",
            ):
                if key in config:
                    payload[key] = (
                        bool(config[key])
                        if key in {"disable_thinking", "disable_ssl_verification"}
                        else _optional_int(config[key])
                    )
        ensure_supported_storage_path(self.path.parent)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            prefix=f".{self.path.name}.", dir=self.path.parent
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                fsync_file(handle)
            set_private_permissions(temporary, sensitive=True)
            atomic_replace(temporary, self.path)
            fsync_directory(self.path.parent)
        finally:
            Path(temporary).unlink(missing_ok=True)
        return payload

    @staticmethod
    def _acp_payload(config: dict, *, model: str) -> dict:
        command = str(config.get("acp_command") or "").strip()
        acp_provider = str(config.get("acp_provider") or "").strip().lower() or "claude"
        if acp_provider == "custom":
            if not command:
                raise ValueError("选择自定义 ACP 适配器时必须填写命令")
        elif acp_provider not in ACP_PROVIDERS:
            raise ValueError(
                f"不支持的 ACP Agent：{acp_provider}（可选: {', '.join(ACP_PROVIDERS)}）"
            )
        policy = str(config.get("acp_permission_policy") or "deny").strip()
        if policy not in ACP_PERMISSION_POLICIES:
            policy = "deny"
        timeout = _optional_int(config.get("acp_timeout_seconds")) or 300
        idle_timeout = _optional_int(config.get("acp_idle_timeout_seconds")) or 300
        return {
            "provider": "acp",
            "model": model or f"acp:{acp_provider}",
            "api_key": "",
            "api_base": "",
            "acp_provider": acp_provider,
            "acp_command": command,
            "acp_cwd": str(config.get("acp_cwd") or "").strip(),
            "acp_permission_policy": policy,
            "acp_timeout_seconds": max(10, min(timeout, 3600)),
            "acp_idle_timeout_seconds": max(5, min(idle_timeout, 3600)),
        }

    def delete(self) -> bool:
        existed = self.path.exists()
        self.path.unlink(missing_ok=True)
        return existed
