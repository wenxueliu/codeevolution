"""Minimal ACP v1 client for stdio agent adapters.

The transport is dependency-free on purpose: both ``claude-agent-acp`` and
``codex-acp`` (and ``opencode acp``) speak newline-delimited JSON-RPC 2.0 on
stdin/stdout, so one initialize/session/prompt lifecycle drives them all.

Ported from ``harness_framework/acp_client.py``; the orchestration control
plane stays there, this module only needs the session transport.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from ..platform import start_process, terminate_process

ACP_PROTOCOL_VERSION = 1


class ACPError(RuntimeError):
    """Base error raised by the ACP transport."""

    def __init__(self, message: str, *, code: int | None = None):
        super().__init__(message)
        self.code = code


class ACPTimeoutError(ACPError):
    """An ACP request did not finish before its deadline."""


@dataclass
class ACPResult:
    session_id: str
    stop_reason: str
    response: dict[str, Any]
    updates: list[dict[str, Any]] = field(default_factory=list)
    stderr: str = ""


class ACPClient:
    """Synchronous ACP client around one stdio agent subprocess."""

    #: Per-stage grace before escalating: stdin close → terminate → kill.
    CLOSE_TIMEOUT_SECONDS = 3.0

    def __init__(
        self,
        command: list[str],
        *,
        cwd: str,
        env: Optional[dict[str, str]] = None,
        permission_policy: str = "allow_once",
        update_handler: Optional[Callable[[dict[str, Any]], None]] = None,
    ):
        if not command or not all(isinstance(item, str) and item for item in command):
            raise ValueError("ACP command must be a non-empty argv list")
        if permission_policy not in {"allow_once", "deny", "deny_edit"}:
            raise ValueError(
                "ACP permission policy must be allow_once, deny or deny_edit"
            )
        self.command = list(command)
        self.cwd = os.path.abspath(cwd)
        self.env = dict(env or {})
        self.permission_policy = permission_policy
        self.update_handler = update_handler
        self.process: subprocess.Popen[str] | None = None
        self.session_id = ""
        self.updates: list[dict[str, Any]] = []
        self._next_id = 1
        self._messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._stderr_lines: list[str] = []
        self._write_lock = threading.Lock()
        self._close_lock = threading.Lock()
        self._closed = False
        self._cancelled = False
        self._initialize_result: dict[str, Any] = {}

    def start(self) -> None:
        if self._closed:
            raise ACPError("ACP client has been closed")
        if self.process is not None:
            return
        child_env = os.environ.copy()
        child_env.update(self.env)
        try:
            # ACP JSON-RPC is UTF-8 by spec; pinning the encoding avoids the
            # Windows ANSI code page (GBK on a Chinese Windows) mojibaking
            # adapter text, and the platform helper isolates the process tree
            # on both POSIX and Windows.
            self.process = start_process(
                self.command,
                cwd=self.cwd,
                env=child_env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise ACPError(f"cannot start ACP agent {self.command[0]}: {exc}") from exc
        threading.Thread(target=self._read_stdout, daemon=True).start()
        threading.Thread(target=self._read_stderr, daemon=True).start()

    def initialize(self, timeout: float = 120) -> dict[str, Any]:
        result = self.request(
            "initialize",
            {
                "protocolVersion": ACP_PROTOCOL_VERSION,
                "clientCapabilities": {
                    "fs": {"readTextFile": False, "writeTextFile": False},
                    "terminal": False,
                },
                "clientInfo": {"name": "codeevolution", "version": "1.0"},
            },
            timeout=timeout,
        )
        self._initialize_result = result
        return result

    def supports_session_close(self) -> bool:
        """Whether the agent advertised ``sessionCapabilities.close``.

        ACP only permits ``session/close`` when the initialize response
        declares it.  ``{}`` (an empty object) means supported, so truthiness
        alone is not enough.
        """
        capabilities = self._initialize_result.get("agentCapabilities")
        if not isinstance(capabilities, dict):
            return False
        session_capabilities = capabilities.get("sessionCapabilities")
        if not isinstance(session_capabilities, dict):
            return False
        close = session_capabilities.get("close")
        return isinstance(close, dict) or close is True

    def close_session(self, session_id: str | None = None, timeout: float = 30) -> bool:
        """Release one active session when the agent supports ``session/close``.

        Closing is idempotent and an unknown session (``-32002``) counts as
        already closed.  Session history on disk is deliberately not removed;
        use ``session/delete`` only when the user asks for that.
        """
        target = session_id or self.session_id
        if not target or not self.supports_session_close():
            return False
        try:
            self.request("session/close", {"sessionId": target}, timeout=timeout)
        except ACPError as error:
            if getattr(error, "code", None) != -32002:
                raise
        if self.session_id == target:
            self.session_id = ""
        return True

    def new_session(self, timeout: float = 60) -> str:
        response = self.request(
            "session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=timeout
        )
        session_id = response.get("sessionId", "")
        if not session_id:
            raise ACPError("ACP session/new response has no sessionId")
        self.session_id = session_id
        return session_id

    def prompt(
        self,
        text: str,
        *,
        timeout: float,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> ACPResult:
        if not self.session_id:
            raise ACPError("ACP session has not been created")
        # Cancellation applies to one turn; a caller that reuses the session
        # must be able to send a later prompt after an interrupt.
        self._cancelled = False
        update_offset = len(self.updates)
        response = self.request(
            "session/prompt",
            {"sessionId": self.session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=timeout,
            should_cancel=should_cancel,
        )
        return ACPResult(
            session_id=self.session_id,
            stop_reason=str(response.get("stopReason", "") or ""),
            response=response,
            updates=list(self.updates[update_offset:]),
            stderr="".join(self._stderr_lines)[-8000:],
        )

    def request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> dict[str, Any]:
        if self.process is None:
            self.start()
        request_id = self._next_id
        self._next_id += 1
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        cancel_sent = False
        while True:
            if should_cancel and should_cancel() and not cancel_sent:
                self.cancel()
                cancel_sent = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if method == "session/prompt":
                    self.cancel()
                raise ACPTimeoutError(f"ACP {method} timed out after {timeout:g}s")
            try:
                message = self._messages.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if message is None:
                code = self.process.poll() if self.process else None
                detail = "".join(self._stderr_lines)[-2000:].strip()
                raise ACPError(
                    f"ACP agent exited (code={code})"
                    + (f": {detail}" if detail else "")
                )
            if "method" in message:
                self._handle_incoming_call(message)
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"]
                raise ACPError(
                    _error_message(method, error, self._stderr_lines),
                    code=error.get("code"),
                )
            result = message.get("result", {})
            if not isinstance(result, dict):
                raise ACPError(f"ACP {method} returned a non-object result")
            return result

    def cancel(self) -> None:
        if self.session_id and not self._cancelled:
            self._cancelled = True
            self._send(
                {
                    "jsonrpc": "2.0",
                    "method": "session/cancel",
                    "params": {"sessionId": self.session_id},
                }
            )

    def close(self) -> None:
        """Stop the agent, escalating stdin-close → terminate → kill.

        Safe to call more than once: the lock and the ``process = None``
        hand-off make a concurrent second call a no-op.
        """
        with self._close_lock:
            self._closed = True
            process = self.process
            if process is None:
                return
            self.process = None
            try:
                if process.stdin:
                    process.stdin.close()
                process.wait(timeout=self.CLOSE_TIMEOUT_SECONDS)
            except (OSError, subprocess.TimeoutExpired):
                # POSIX: SIGTERM → SIGKILL for the process group; Windows:
                # `taskkill /T`, since os.killpg is unavailable there.
                terminate_process(
                    process, tree=True, grace_seconds=self.CLOSE_TIMEOUT_SECONDS
                )
                try:
                    process.wait(timeout=self.CLOSE_TIMEOUT_SECONDS)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        process.kill()
                    except OSError:
                        pass

    def _send(self, message: dict[str, Any]) -> None:
        process = self.process
        if process is None or process.stdin is None:
            raise ACPError("ACP process is not running")
        encoded = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        try:
            with self._write_lock:
                process.stdin.write(encoded)
                process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise ACPError("ACP agent pipe is closed") from exc

    def _read_stdout(self) -> None:
        process = self.process
        if process is None or process.stdout is None:
            return
        for line in process.stdout:
            try:
                message = json.loads(line)
                if isinstance(message, dict):
                    self._messages.put(message)
            except json.JSONDecodeError:
                self._stderr_lines.append(f"invalid ACP stdout: {line}")
        self._messages.put(None)

    def _read_stderr(self) -> None:
        process = self.process
        if process is None or process.stderr is None:
            return
        for line in process.stderr:
            self._stderr_lines.append(line)

    def _handle_incoming_call(self, message: dict[str, Any]) -> None:
        method = message.get("method", "")
        params = message.get("params", {})
        if method == "session/update":
            self.updates.append(params)
            if self.update_handler:
                self.update_handler(params)
            return
        if "id" not in message:
            return
        if method == "session/request_permission":
            result = self._permission_response(params)
            self._send({"jsonrpc": "2.0", "id": message["id"], "result": result})
            return
        self._send(
            {
                "jsonrpc": "2.0",
                "id": message["id"],
                "error": {
                    "code": -32601,
                    "message": f"unsupported client method: {method}",
                },
            }
        )

    def _permission_response(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._cancelled or self.permission_policy == "deny":
            return {"outcome": {"outcome": "cancelled"}}
        if self.permission_policy == "deny_edit" and _is_write_tool_call(params):
            # Read-only callers may read files and run commands, but must not
            # change the workspace.
            return {"outcome": {"outcome": "cancelled"}}
        options = params.get("options", [])
        if not isinstance(options, list):
            options = []
        option = next(
            (item for item in options if item.get("kind") == "allow_once"),
            options[0] if options else None,
        )
        if not option:
            return {"outcome": {"outcome": "cancelled"}}
        return {
            "outcome": {"outcome": "selected", "optionId": option.get("optionId", "")}
        }

    def __enter__(self) -> "ACPClient":
        self.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()


_WRITE_TOOL_KINDS = {"edit", "delete", "move", "create"}


def _is_write_tool_call(params: dict[str, Any]) -> bool:
    """Whether a permission request is about changing files."""
    tool_call = params.get("toolCall") if isinstance(params, dict) else None
    if not isinstance(tool_call, dict):
        return False
    kind = str(tool_call.get("kind") or "").strip().lower()
    if kind in _WRITE_TOOL_KINDS:
        return True
    title = str(tool_call.get("title") or "").lower()
    return any(word in title for word in ("edit", "write", "delete", "patch"))


def agent_text(updates: list[dict[str, Any]]) -> str:
    """Concatenate the assistant-visible text of one ACP turn.

    ``agent_message_chunk`` is the answer; ``agent_thought_chunk`` is reasoning
    and must not leak into a JSON response.  When an adapter only sends plain
    content updates, fall back to any text so the turn is not silently empty.
    """
    answers: list[str] = []
    fallback: list[str] = []
    for params in updates:
        update = params.get("update") if isinstance(params, dict) else None
        if not isinstance(update, dict):
            continue
        content = update.get("content")
        for text in _text_items(content):
            if update.get("sessionUpdate") == "agent_message_chunk":
                answers.append(text)
            else:
                fallback.append(text)
    return "".join(answers or fallback)


def _text_items(content: Any) -> list[str]:
    if isinstance(content, dict):
        return [str(content.get("text", ""))] if content.get("type") == "text" else []
    if isinstance(content, list):
        return [
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
    return []


def _error_message(
    method: str, error: dict[str, Any], stderr_lines: list[str]
) -> str:
    """ACP error plus the adapter's own explanation when it sent one.

    ``session/new`` failures carry the useful cause in ``error.data.details``
    (e.g. a broken bundled Claude binary); losing it turns every diagnosis into
    "Internal error".  Adapter stderr is the fallback when there is no data.
    """
    code = error.get("code")
    message = error.get("message")
    detail = error.get("data")
    if isinstance(detail, dict):
        detail = detail.get("details") or detail.get("message") or detail
    if detail is not None and not isinstance(detail, str):
        try:
            detail = json.dumps(detail, ensure_ascii=False)
        except (TypeError, ValueError):
            detail = str(detail)
    detail = str(detail or "").strip()
    if not detail:
        detail = "".join(stderr_lines)[-1500:].strip()
    suffix = f" — {detail[:2000]}" if detail else ""
    return f"ACP {method} failed ({code}): {message}{suffix}"


__all__ = [
    "ACP_PROTOCOL_VERSION",
    "ACPClient",
    "ACPError",
    "ACPResult",
    "ACPTimeoutError",
    "agent_text",
]
