"""Agent process execution for ADR backtests.

A runner is a command line that receives a short prompt on stdin and is told to
read the real task file.  The process runs in the per-run workspace with its own
process group so a timeout or a user cancellation can terminate the whole tree.
Only stdout/stderr are captured here; the structured result is the agent's own
``result.json``, validated elsewhere.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..acp_providers import (
    DEFAULT_ACP_COMMANDS,
    normalize_provider,
    supported_providers_text,
)
from ..platform import (
    split_command,
    start_process,
    terminate_process,
)
from ..semantic.acp_client import ACPClient, ACPError, ACPTimeoutError

MAX_LOG_BYTES = 2_000_000
KILL_GRACE_SECONDS = 5.0
RUNNERS = ("acp", "dsh", "claude", "codex", "custom")
PRESET_COMMANDS: dict[str, list[str]] = {
    # DSH headless reads the task from stdin and emits newline-delimited events.
    "dsh": [
        "dsh",
        "headless",
        "--permission-mode",
        "workspace-write",
        "--approval-policy",
        "never",
        "--add-dir",
        "{repo}",
        "--json",
        "-",
    ],
    # Claude Code in print mode; stdin is the prompt.
    "claude": [
        "claude",
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--add-dir",
        "{repo}",
        "--allowedTools",
        "Bash,Read,Grep,Glob,Write",
    ],
    # Codex exec reads the prompt from stdin when ``-`` is used.
    "codex": [
        "codex",
        "exec",
        "--json",
        "--sandbox",
        "workspace-write",
        "--skip-git-repo-check",
        "--cd",
        "{workspace}",
    ],
}


class AgentRunnerError(RuntimeError):
    """The configured runner cannot be started."""


@dataclass
class AgentOutcome:
    exit_code: int | None
    cancelled: bool
    timed_out: bool
    idle_timed_out: bool
    duration_ms: int
    log_truncated: bool = False
    argv: list[str] | None = None


def acp_agent_command(settings: dict[str, Any] | None = None) -> list[str]:
    """Adapter argv for the ACP runner.

    ``command`` is shared with the custom runner: when set it wins, otherwise
    the provider preset (claude / codex / opencode) is used.
    """
    settings = settings or {}
    raw = settings.get("command") or ""
    if str(raw).strip():
        try:
            argv = split_command(raw)
        except ValueError as error:
            raise AgentRunnerError(f"ACP Agent 命令无法解析：{error}") from error
        if not argv:
            raise AgentRunnerError("ACP Agent 命令为空")
        return argv
    provider = normalize_provider(settings.get("acp_provider") or "claude")
    preset = DEFAULT_ACP_COMMANDS.get(provider)
    if not preset:
        raise AgentRunnerError(
            f"不支持的 ACP Agent: {provider or '<empty>'}（可选: {supported_providers_text()}）"
        )
    return list(preset)


def runner_available(runner: str, settings: dict[str, Any] | None = None) -> bool:
    if runner == "custom":
        return True
    if runner == "acp":
        try:
            argv = acp_agent_command(settings)
        except AgentRunnerError:
            return False
        return shutil.which(argv[0]) is not None
    preset = PRESET_COMMANDS.get(runner)
    if not preset:
        return False
    return shutil.which(preset[0]) is not None


def available_runners(settings: dict[str, Any] | None = None) -> dict[str, bool]:
    return {name: runner_available(name, settings) for name in RUNNERS}


def build_agent_argv(
    settings: dict[str, Any],
    *,
    repo_root: Path,
    workspace: Path,
    task_path: Path,
    workspace_cli: str,
) -> tuple[list[str], str]:
    """Resolve the command line for the configured runner."""
    runner = str(settings.get("runner") or "dsh").strip()
    if runner not in RUNNERS:
        raise AgentRunnerError(f"不支持的回测 Agent: {runner}")
    if runner == "custom":
        raw = settings.get("command") or ""
        if not str(raw).strip():
            raise AgentRunnerError("自定义 Agent 需要配置 command")
        try:
            argv = split_command(raw)
        except ValueError as error:
            raise AgentRunnerError(f"自定义 Agent 命令无法解析：{error}") from error
    else:
        argv = list(PRESET_COMMANDS[runner])
    if not argv:
        raise AgentRunnerError("Agent 命令为空")
    replacements = {
        "{repo}": str(repo_root),
        "{workspace}": str(workspace),
        "{task_file}": str(task_path),
        "{cli}": workspace_cli,
    }
    resolved: list[str] = []
    for item in argv:
        for token, value in replacements.items():
            item = item.replace(token, value)
        resolved.append(item)
    return resolved, runner


def runner_prompt(task_path: Path, workspace: Path, run_id: str, cli: str) -> str:
    return (
        "你是 CodeEvolution 的 ADR 回测 Agent。\n"
        f"请先完整阅读任务书：{task_path}\n"
        f"工作目录：{workspace}\n"
        f"运行 ID：{run_id}\n"
        f"结果提交必须使用：{cli} adr agent ...（任务书里给出了完整命令）。\n"
        "仓库读取按任务书要求：优先使用你自带的读取/搜索工具，或按任务书使用 adr agent 命令。\n"
        "硬性要求：\n"
        "1. 必须实际用工具检查代码与 git 历史，不得只根据 ADR 文本推断；\n"
        "2. 不得修改仓库文件、不得直接写数据库；\n"
        "3. 结束前必须调用 adr agent write 提交 result.json；无法完成则调用 adr agent fail；\n"
        "4. 只输出必要的过程信息，不要把 result.json 内容打印到 stdout。\n"
    )


class AgentProcess:
    """One monitored agent subprocess with cancellation and appended log."""

    def __init__(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        prompt: str,
        log_path: Path,
        timeout_seconds: int,
        idle_timeout_seconds: int,
    ):
        self.argv = argv
        self.cwd = cwd
        self.env = env
        self.prompt = prompt
        self.log_path = log_path
        self.timeout_seconds = max(30, int(timeout_seconds))
        self.idle_timeout_seconds = max(15, int(idle_timeout_seconds))
        self._process: subprocess.Popen[str] | None = None
        self._reader: threading.Thread | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._log_bytes = 0
        self._log_truncated = False
        self._last_output = time.monotonic()
        self._started = time.monotonic()

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    def cancel(self) -> None:
        self._cancel.set()
        self._terminate()

    def _terminate(self) -> None:
        process = self._process
        if process is None or process.poll() is not None:
            return
        # platform.terminate_process uses SIGTERM→SIGKILL on POSIX and
        # `taskkill /T` on Windows, where os.killpg does not exist.
        terminate_process(process, tree=True, grace_seconds=KILL_GRACE_SECONDS)

    def _append(self, chunk: str) -> None:
        if self._log_truncated:
            return
        data = chunk.encode("utf-8", errors="replace")
        if self._log_bytes + len(data) > MAX_LOG_BYTES:
            remaining = max(0, MAX_LOG_BYTES - self._log_bytes)
            if remaining:
                with self.log_path.open("ab") as handle:
                    handle.write(data[:remaining])
                self._log_bytes += remaining
            with self.log_path.open("ab") as handle:
                handle.write(b"\n[log truncated]\n")
            self._log_truncated = True
            return
        with self.log_path.open("ab") as handle:
            handle.write(data)
        self._log_bytes += len(data)

    def _read(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        while True:
            chunk = process.stdout.readline()
            if not chunk:
                break
            self._last_output = time.monotonic()
            self._append(chunk)

    def wait(self) -> AgentOutcome:
        if self._process is None:
            raise AgentRunnerError("Agent 进程未启动")
        self._reader = threading.Thread(target=self._read, name="adr-agent-log", daemon=True)
        self._reader.start()
        timed_out = False
        idle_timed_out = False
        while True:
            code = self._process.poll()
            if code is not None:
                break
            if self._cancel.is_set():
                self._terminate()
                break
            now = time.monotonic()
            if now - self._started > self.timeout_seconds:
                timed_out = True
                self._terminate()
                break
            if now - self._last_output > self.idle_timeout_seconds:
                idle_timed_out = True
                self._terminate()
                break
            time.sleep(0.2)
        try:
            code = self._process.wait(timeout=KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            code = self._process.poll()
        if self._reader is not None:
            self._reader.join(timeout=2.0)
        duration_ms = int((time.monotonic() - self._started) * 1000)
        return AgentOutcome(
            exit_code=code,
            cancelled=self._cancel.is_set(),
            timed_out=timed_out,
            idle_timed_out=idle_timed_out,
            duration_ms=duration_ms,
            log_truncated=self._log_truncated,
            argv=list(self.argv),
        )

    def run(self) -> AgentOutcome:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("", encoding="utf-8")
        try:
            self._process = start_process(
                self.argv,
                cwd=self.cwd,
                env=self.env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except FileNotFoundError as error:
            raise AgentRunnerError(
                f"找不到 Agent 可执行文件: {self.argv[0]}；请安装或在设置中切换 runner"
            ) from error
        except OSError as error:
            raise AgentRunnerError(f"无法启动 Agent: {error}") from error
        assert self._process.stdin is not None
        try:
            self._process.stdin.write(self.prompt)
            self._process.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        return self.wait()


class ACPProcess:
    """One ACP adapter driven as the ADR backtest agent.

    The adapter owns the tools, so there is no argv placeholder or stdin
    contract: the prompt is the same task hand-off used by the shell runners and
    the agent reads the task file itself.  ``result.json`` is still submitted
    with ``adr agent write`` because the structured backtest validation and the
    audit trail live in this service.
    """

    def __init__(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        prompt: str,
        log_path: Path,
        timeout_seconds: int,
        idle_timeout_seconds: int,
        permission_policy: str = "allow_once",
    ):
        self.argv = list(command)
        self.cwd = cwd
        self.env = env
        self.prompt = prompt
        self.log_path = log_path
        self.timeout_seconds = max(30, int(timeout_seconds))
        self.idle_timeout_seconds = max(15, int(idle_timeout_seconds))
        self.permission_policy = (
            permission_policy
            if permission_policy in {"allow_once", "deny", "deny_edit"}
            else "allow_once"
        )
        self._client: ACPClient | None = None
        self._cancel = threading.Event()
        self._log_bytes = 0
        self._log_truncated = False
        self._last_output = time.monotonic()
        self._lock = threading.Lock()

    @property
    def pid(self) -> int | None:
        client = self._client
        process = client.process if client else None
        return process.pid if process else None

    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            client = self._client
        if client is not None:
            try:
                client.cancel()
            except ACPError:
                pass

    def _append(self, chunk: str) -> None:
        if not chunk or self._log_truncated:
            return
        data = chunk.encode("utf-8", errors="replace")
        if self._log_bytes + len(data) > MAX_LOG_BYTES:
            remaining = max(0, MAX_LOG_BYTES - self._log_bytes)
            if remaining:
                with self.log_path.open("ab") as handle:
                    handle.write(data[:remaining])
                self._log_bytes += remaining
            with self.log_path.open("ab") as handle:
                handle.write(b"\n[log truncated]\n")
            self._log_truncated = True
            return
        with self.log_path.open("ab") as handle:
            handle.write(data)
        self._log_bytes += len(data)

    def _on_update(self, params: dict[str, Any]) -> None:
        self._last_output = time.monotonic()
        self._append(_render_update(params))

    def _should_stop(self, started: float) -> tuple[bool, bool, bool]:
        if self._cancel.is_set():
            return True, False, False
        now = time.monotonic()
        if now - started > self.timeout_seconds:
            return True, True, False
        if now - self._last_output > self.idle_timeout_seconds:
            return True, False, True
        return False, False, False

    def run(self) -> AgentOutcome:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_path.write_text("", encoding="utf-8")
        started = time.monotonic()
        timed_out = False
        idle_timed_out = False
        result = None
        failure: BaseException | str | None = None
        client = ACPClient(
            self.argv,
            cwd=str(self.cwd),
            env=self.env,
            permission_policy=self.permission_policy,
            update_handler=self._on_update,
        )
        with self._lock:
            self._client = client
        try:
            client.start()
            # A cold `npx` install can take minutes; use the run timeout so an
            # interrupted download does not leave a truncated adapter binary.
            client.initialize(timeout=min(300.0, self.timeout_seconds))
            client.new_session(timeout=min(120.0, self.timeout_seconds))
            collected: dict[str, Any] = {}

            def turn() -> None:
                try:
                    collected["result"] = client.prompt(
                        self.prompt, timeout=float(self.timeout_seconds)
                    )
                except BaseException as error:  # surfaced after the monitor loop
                    collected["error"] = error

            worker = threading.Thread(
                target=turn, name="adr-acp-turn", daemon=True
            )
            worker.start()
            while worker.is_alive():
                worker.join(0.2)
                stop, hit_timeout, hit_idle = self._should_stop(started)
                if not stop:
                    continue
                timed_out = hit_timeout
                idle_timed_out = hit_idle
                client.cancel()
                # A cooperative adapter answers the cancel; a stuck one is
                # closed below, which unblocks the prompt thread.
                worker.join(5.0)
                break
            if worker.is_alive():
                client.close()
                worker.join(2.0)
            result = collected.get("result")
            failure = collected.get("error")
        except ACPTimeoutError as error:
            timed_out = True
            failure = error
        except (ACPError, OSError) as error:
            failure = error
        finally:
            client.close()
            with self._lock:
                self._client = None

        cancelled = self._cancel.is_set()
        if cancelled:
            failure = None
            timed_out = False
            idle_timed_out = False
        elif timed_out or idle_timed_out:
            failure = None
        if failure is not None and not cancelled:
            self._append(f"\n[acp error] {failure}\n")

        stop_reason = str(getattr(result, "stop_reason", "") or "")
        exit_code: int | None
        if cancelled or timed_out or idle_timed_out:
            exit_code = None
        elif result is None:
            exit_code = 1
        else:
            exit_code = 0 if stop_reason == "end_turn" else 1
        duration_ms = int((time.monotonic() - started) * 1000)
        return AgentOutcome(
            exit_code=exit_code,
            cancelled=cancelled,
            timed_out=timed_out,
            idle_timed_out=idle_timed_out,
            duration_ms=duration_ms,
            log_truncated=self._log_truncated,
            argv=list(self.argv),
        )


def _render_update(params: dict[str, Any]) -> str:
    """Human-readable log line for one ACP session update."""
    update = params.get("update") if isinstance(params, dict) else None
    if not isinstance(update, dict):
        return ""
    content = update.get("content")
    text = ""
    if isinstance(content, dict) and content.get("type") == "text":
        text = str(content.get("text", ""))
    elif isinstance(content, list):
        text = "".join(
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    if text:
        return text
    tool_call = update.get("toolCall")
    title = (
        str(tool_call.get("title") or tool_call.get("kind") or "")
        if isinstance(tool_call, dict)
        else ""
    )
    if not title:
        title = str(update.get("title") or "")
    return f"\n[tool] {title}\n" if title else ""


def run_acp_agent(
    settings: dict[str, Any],
    *,
    repo_root: Path,
    workspace: Path,
    task_path: Path,
    log_path: Path,
    env: dict[str, str],
    workspace_cli: str,
    run_id: str,
    on_process: Any = None,
) -> AgentOutcome:
    """Start one ACP adapter for an ADR backtest run."""
    command = acp_agent_command(settings)
    prompt = runner_prompt(task_path, workspace, run_id, workspace_cli)
    process = ACPProcess(
        command,
        cwd=workspace,
        env=env,
        prompt=prompt,
        log_path=log_path,
        timeout_seconds=int(settings.get("timeout_seconds") or 600),
        idle_timeout_seconds=int(settings.get("idle_timeout_seconds") or 180),
        permission_policy=str(settings.get("acp_permission_policy") or "allow_once"),
    )
    if on_process is not None:
        on_process(process)
    return process.run()


def run_agent(
    settings: dict[str, Any],
    *,
    repo_root: Path,
    workspace: Path,
    task_path: Path,
    log_path: Path,
    env: dict[str, str],
    workspace_cli: str,
    run_id: str,
    on_process: Any = None,
) -> AgentOutcome:
    """Build, start and await one agent process (sync; called in a worker thread)."""
    if str(settings.get("runner") or "dsh").strip() == "acp":
        return run_acp_agent(
            settings,
            repo_root=repo_root,
            workspace=workspace,
            task_path=task_path,
            log_path=log_path,
            env=env,
            workspace_cli=workspace_cli,
            run_id=run_id,
            on_process=on_process,
        )
    argv, _runner = build_agent_argv(
        settings,
        repo_root=repo_root,
        workspace=workspace,
        task_path=task_path,
        workspace_cli=workspace_cli,
    )
    prompt = runner_prompt(task_path, workspace, run_id, workspace_cli)
    process = AgentProcess(
        argv,
        cwd=workspace,
        env=env,
        prompt=prompt,
        log_path=log_path,
        timeout_seconds=int(settings.get("timeout_seconds") or 600),
        idle_timeout_seconds=int(settings.get("idle_timeout_seconds") or 180),
    )
    if on_process is not None:
        on_process(process)
    return process.run()


__all__ = [
    "ACPProcess",
    "AgentOutcome",
    "AgentProcess",
    "AgentRunnerError",
    "PRESET_COMMANDS",
    "RUNNERS",
    "acp_agent_command",
    "available_runners",
    "build_agent_argv",
    "run_acp_agent",
    "run_agent",
    "runner_available",
    "runner_prompt",
]
