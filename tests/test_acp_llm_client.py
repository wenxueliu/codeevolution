"""ACP transport integration: model calls, configuration and API wiring.

The adapter is a deterministic stdio script, so the test exercises the real
JSON-RPC lifecycle (initialize / session/new / session/prompt / close) instead
of mocking the transport.
"""

import json
import shlex
import sys

import pytest
from fastapi import HTTPException

from codeevolution.api import (
    LLMConfigRequest,
    _request_dependencies,
    get_llm_settings,
    save_llm_settings,
    test_llm_settings as probe_llm_settings,
)
from codeevolution.infrastructure.llm_config_store import LLMConfigStore
from codeevolution.semantic.acp_client import ACPClient, agent_text
from codeevolution.semantic.acp_llm_client import (
    ACPConfigError,
    ACPLLMClient,
    resolve_acp_command,
)
from codeevolution.semantic.client import (
    build_llm_client,
    close_shared_llm_clients,
)
from codeevolution.semantic.config import get_llm_config


FAKE_ACP_AGENT = r'''
import json, sys

def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": 1, "agentCapabilities": {},
            "agentInfo": {"name": "fake-acp", "version": "1"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "session-1"}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "session-1",
            "update": {"sessionUpdate": "agent_thought_chunk",
                       "content": {"type": "text", "text": "thinking..."}}}})
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "session-1",
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text", "text": "{\"ok\": true}"}}}})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
'''

FAILING_ACP_AGENT = r'''
import json, sys

def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": 1, "agentCapabilities": {}, "agentInfo": {"name": "bad"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "session-1"}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "id": message["id"],
              "error": {"code": -32603, "message": "Internal error",
                        "data": {"details": "bundled claude binary is truncated"}}})
'''


@pytest.fixture(autouse=True)
def no_environment_llm(monkeypatch):
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "CODEEVOLUTION_LLM_PROVIDER",
        "CODEEVOLUTION_ACP_PROVIDER",
        "CODEEVOLUTION_ACP_COMMAND",
        "CODEEVOLUTION_ACP_CWD",
        "CODEEVOLUTION_ACP_PERMISSION_POLICY",
        "CODEEVOLUTION_ACP_TIMEOUT",
        "CODEEVOLUTION_ACP_IDLE_TIMEOUT",
    ):
        monkeypatch.delenv(name, raising=False)
    yield
    close_shared_llm_clients()


def _fake_agent(tmp_path, source: str = FAKE_ACP_AGENT):
    path = tmp_path / "fake_acp.py"
    path.write_text(source, encoding="utf-8")
    return f"{shlex.quote(sys.executable)} {shlex.quote(str(path))}"


def _acp_config(tmp_path, command: str) -> dict:
    return {
        "provider": "acp",
        "model": "acp:claude",
        "api_key": "",
        "api_base": "",
        "acp_provider": "claude",
        "acp_command": command,
        "acp_cwd": str(tmp_path / "workspace"),
        "acp_permission_policy": "deny",
        "acp_timeout_seconds": 30,
    }


def test_acp_completion_returns_only_agent_message_text(tmp_path):
    config = _acp_config(tmp_path, _fake_agent(tmp_path))
    client = ACPLLMClient(config)
    try:
        assert client.complete("classify this") == '{"ok": true}'
    finally:
        client.close()


def test_acp_failure_is_reported_as_json_error(tmp_path):
    config = _acp_config(tmp_path, _fake_agent(tmp_path, FAILING_ACP_AGENT))
    payload = json.loads(ACPLLMClient(config).complete("classify this"))
    assert "Internal error" in payload["error"]
    # error.data.details carries the real cause; dropping it makes the UI
    # report only "Internal error" (the truncated Claude binary incident).
    assert "bundled claude binary is truncated" in payload["error"]


def test_agent_text_ignores_reasoning_chunks():
    updates = [
        {
            "update": {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": "secret"},
            }
        },
        {
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "answer"},
            }
        },
    ]
    assert agent_text(updates) == "answer"


def test_unknown_acp_provider_names_the_allowed_set():
    with pytest.raises(ACPConfigError) as error:
        resolve_acp_command({"acp_provider": "gemini"})
    assert "gemini" in str(error.value)
    assert "claude, codex, opencode" in str(error.value)


def test_factory_selects_acp_transport():
    client = build_llm_client({"provider": "acp", "acp_provider": "codex"})
    assert client.__class__.__name__ == "ACPLLMClient"


def test_store_round_trip_without_api_key(tmp_path):
    store = LLMConfigStore(tmp_path / "llm-config.json")
    saved = store.save(
        {
            "provider": "acp",
            "api_key": "",
            "acp_provider": "codex",
            "acp_command": "",
            "acp_cwd": "",
            "acp_permission_policy": "deny_edit",
            "acp_timeout_seconds": 120,
        }
    )
    assert saved["provider"] == "acp"
    assert saved["model"] == "acp:codex"
    assert saved["api_key"] == ""
    assert store.load() == saved
    assert store.load()["acp_permission_policy"] == "deny_edit"


def test_api_accepts_acp_config_and_never_returns_key(tmp_path):
    store = LLMConfigStore(tmp_path / "config.json")
    token = _request_dependencies.set({"llm_config_store": store})
    try:
        save_llm_settings(
            LLMConfigRequest(
                provider="acp",
                acp_provider="claude",
                acp_command="npx -y @agentclientprotocol/claude-agent-acp",
                acp_permission_policy="deny",
                acp_timeout_seconds=90,
            )
        )
        response = get_llm_settings()
        assert response["provider"] == "acp"
        assert response["acp_provider"] == "claude"
        assert response["acp_timeout_seconds"] == 90
        assert response["api_key_configured"] is False
        assert "api_key" not in response
        assert response["model"] == "acp:claude"
    finally:
        _request_dependencies.reset(token)


def test_environment_can_select_acp(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEEVOLUTION_LLM_PROVIDER", "acp")
    monkeypatch.setenv("CODEEVOLUTION_ACP_PROVIDER", "opencode")
    config = get_llm_config()
    assert config["provider"] == "acp"
    assert config["acp_provider"] == "opencode"
    assert config["model"] == "acp:opencode"


def test_connection_probe_uses_the_acp_adapter(tmp_path, monkeypatch):
    command = _fake_agent(tmp_path)
    config = _acp_config(tmp_path, command)
    monkeypatch.setattr(
        "codeevolution.semantic.config.get_llm_config", lambda: config
    )
    result = probe_llm_settings()
    assert result["ok"] is True
    assert result["provider"] == "acp"



SESSION_CLOSE_AGENT = r'''
import json, os, sys

marker = os.environ.get("ACP_TEST_MARKER", "")
close_mode = os.environ.get("ACP_TEST_CLOSE_MODE", "ok")


def note(line):
    if marker:
        with open(marker, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        note("initialize")
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": 1,
            "agentCapabilities": {"sessionCapabilities": {"close": {}}},
            "agentInfo": {"name": "close-acp", "version": "1"}}})
    elif method == "session/new":
        note("session")
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s-1"}})
    elif method == "session/prompt":
        note("prompt")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s-1",
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text", "text": "ok"}}}})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
    elif method == "session/close":
        note("close")
        if close_mode == "unknown":
            send({"jsonrpc": "2.0", "id": message["id"],
                  "error": {"code": -32002, "message": "Session not found"}})
        else:
            send({"jsonrpc": "2.0", "id": message["id"], "result": {}})
'''


MARKER_AGENT = r'''
import json, os, sys

marker = os.environ.get("ACP_TEST_MARKER", "")


def note(line):
    if marker:
        with open(marker, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()


for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        note("initialize")
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": 1, "agentCapabilities": {},
            "agentInfo": {"name": "marker-acp", "version": "1"}}})
    elif method == "session/new":
        note("session")
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s-1"}})
    elif method == "session/prompt":
        note("prompt")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s-1",
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text", "text": "ok"}}}})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
'''


def test_adapter_process_is_reused_with_a_fresh_session_per_call(tmp_path, monkeypatch):
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("ACP_TEST_MARKER", str(marker))
    config = _acp_config(tmp_path, _fake_agent(tmp_path, MARKER_AGENT))
    client = ACPLLMClient(config)
    try:
        assert client.complete("first") == "ok"
        first_pid = client._client.process.pid
        assert client.complete("second") == "ok"
        second_pid = client._client.process.pid
    finally:
        client.close()

    lines = marker.read_text(encoding="utf-8").splitlines()
    assert first_pid == second_pid
    assert lines.count("initialize") == 1
    assert lines.count("session") == 2
    assert lines.count("prompt") == 2


def test_session_close_capability_closes_each_session_and_keeps_process(
    tmp_path, monkeypatch
):
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("ACP_TEST_MARKER", str(marker))
    config = _acp_config(tmp_path, _fake_agent(tmp_path, SESSION_CLOSE_AGENT))
    client = ACPLLMClient(config)
    try:
        assert client.complete("first") == "ok"
        pid = client._client.process.pid
        for index in range(10):
            assert client.complete(f"next-{index}") == "ok"
        assert client._client is not None
        assert client._client.process.pid == pid
    finally:
        client.close()

    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines.count("initialize") == 1
    assert lines.count("session") == 11
    assert lines.count("prompt") == 11
    # Every prompt releases its own session; the process is not recycled even
    # past the fallback threshold because nothing is accumulating.
    assert lines.count("close") == 11


def test_unknown_session_on_close_counts_as_closed(tmp_path, monkeypatch):
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("ACP_TEST_MARKER", str(marker))
    monkeypatch.setenv("ACP_TEST_CLOSE_MODE", "unknown")
    config = _acp_config(tmp_path, _fake_agent(tmp_path, SESSION_CLOSE_AGENT))
    client = ACPLLMClient(config)
    try:
        assert client.complete("one") == "ok"
        assert client.complete("two") == "ok"
        assert client._client is not None
    finally:
        client.close()

    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines.count("initialize") == 1
    assert lines.count("close") == 2


def test_adapter_without_session_close_is_recycled_every_ten_sessions(
    tmp_path, monkeypatch
):
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("ACP_TEST_MARKER", str(marker))
    config = _acp_config(tmp_path, _fake_agent(tmp_path, MARKER_AGENT))
    client = ACPLLMClient(config)
    try:
        for index in range(10):
            assert client.complete(f"call-{index}") == "ok"
        assert client._client is None
        assert client.complete("after-recycle") == "ok"
        assert client._client is not None
    finally:
        client.close()

    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines.count("initialize") == 2
    assert lines.count("session") == 11
    assert lines.count("prompt") == 11
    assert "close" not in lines


def test_factory_shares_one_adapter_per_configuration(tmp_path, monkeypatch):
    marker = tmp_path / "marker.txt"
    monkeypatch.setenv("ACP_TEST_MARKER", str(marker))
    config = _acp_config(tmp_path, _fake_agent(tmp_path, MARKER_AGENT))

    first = build_llm_client(config)
    second = build_llm_client(dict(config))
    assert first is second
    assert first.complete("one") == "ok"
    assert second.complete("two") == "ok"

    lines = marker.read_text(encoding="utf-8").splitlines()
    assert lines.count("initialize") == 1
    assert lines.count("session") == 2


AUTH_FAILING_ACP_AGENT = r'''
import json, sys

def send(value):
    sys.stdout.write(json.dumps(value) + "\n")
    sys.stdout.flush()

for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {
            "protocolVersion": 1, "agentCapabilities": {},
            "agentInfo": {"name": "auth-failing", "version": "1"}}})
    elif method == "session/new":
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s-1"}})
    elif method == "session/prompt":
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s-1",
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text",
                                   "text": "Missing environment variable: `CMD_API_KEY`."}}}})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
'''


def test_connection_probe_rejects_acp_auth_error_text(tmp_path, monkeypatch):
    """A non-empty adapter reply is not proof of a working agent."""
    config = _acp_config(tmp_path, _fake_agent(tmp_path, AUTH_FAILING_ACP_AGENT))
    monkeypatch.setattr(
        "codeevolution.semantic.config.get_llm_config", lambda: config
    )
    with pytest.raises(HTTPException) as error:
        probe_llm_settings()
    assert error.value.status_code == 502
    assert "CMD_API_KEY" in error.value.detail


def test_acp_stdio_is_always_utf8(tmp_path, monkeypatch):
    captured = {}

    class FakeProcess:
        stdin = stdout = stderr = None
        pid = 1

        def poll(self):
            return 0

    def fake_start(argv, **kwargs):
        captured["argv"] = argv
        captured.update(kwargs)
        return FakeProcess()

    monkeypatch.setattr(
        "codeevolution.semantic.acp_client.start_process", fake_start
    )
    ACPClient(["agent", "acp"], cwd=str(tmp_path)).start()

    assert captured["argv"] == ["agent", "acp"]
    assert captured["text"] is True
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"


def test_acp_command_accepts_gbk_bytes():
    argv = resolve_acp_command({"acp_command": "工具 适配器".encode("gb18030")})
    assert argv == ["工具", "适配器"]
