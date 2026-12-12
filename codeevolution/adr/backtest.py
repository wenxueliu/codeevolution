"""Agent-driven ADR backtests: durable runs, execution and result intake.

The web UI and CLI only see an ``adr_backtest_runs`` row.  A run owns a
workspace under ``<data dir>/adr-backtest-runs/<run id>/`` containing the task
brief, the agent log and the agent's ``result.json``.  ``adr_backtests`` keeps
the canonical result used by the UI and lifecycle.

A run can finish in two ways:

* the agent calls ``adr agent write`` itself (the normal path), or
* the worker validates ``result.json`` after the process exits (fallback for
  agents that only write the file).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shlex
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import agent_tools
from .agent_runner import (
    AgentProcess,
    AgentRunnerError,
    available_runners,
    build_agent_argv,
    runner_available,
    run_agent,
)
from .backtest_docs import (
    promote_report,
    report_directory,
    section_for_result,
    sync_draft_section,
    write_report,
)
from .backtest_result import (
    BacktestResultError,
    confidence_percent,
    render_adr_section,
    validate_backtest_result,
    verdict_label,
)

logger = logging.getLogger(__name__)

RUN_ACTIVE = ("queued", "running", "validating")
RUN_TERMINAL = ("succeeded", "failed", "cancelled")
AGENT_MODES = ("agent", "prompt")
MAX_TASK_CHARS = 60_000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _elapsed_ms(run: dict[str, Any]) -> int:
    started = str(run.get("started_at") or run.get("created_at") or "")
    if not started:
        return 0
    try:
        start = datetime.fromisoformat(started)
    except ValueError:
        return 0
    return max(0, int((datetime.now(timezone.utc) - start).total_seconds() * 1000))


def _tail(path: Path, lines: int = 200) -> str:
    if not path.is_file():
        return ""
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            block = min(size, 200_000)
            handle.seek(max(0, size - block))
            data = handle.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    return "\n".join(text.splitlines()[-max(1, int(lines)):])


class BacktestError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class BacktestService:
    def __init__(self, adr_service: Any):
        self.adr = adr_service
        self.store = adr_service.store
        self.runs_dir = self.store.path.parent / "adr-backtest-runs"
        self._lock = threading.RLock()
        self._processes: dict[str, AgentProcess] = {}
        self._cancelled: set[str] = set()

    # ── settings / environment ───────────────────────────────────────

    def settings(self) -> dict[str, Any]:
        settings = self.store.agent_settings()
        settings["available_runners"] = available_runners(settings)
        settings["cli"] = self._cli()
        return settings

    def save_settings(self, **fields: Any) -> dict[str, Any]:
        saved = self.store.save_agent_settings(**fields)
        saved["available_runners"] = available_runners(saved)
        saved["cli"] = self._cli()
        return saved

    @staticmethod
    def _cli() -> str:
        configured = os.environ.get("CODEEVOLUTION_CLI", "").strip()
        if configured:
            return configured
        sibling = Path(sys.executable).with_name("codeevolution")
        if sibling.exists():
            return str(sibling)
        return f"{sys.executable} -m codeevolution.cli"

    def runner_ready(self, settings: dict[str, Any], runner: str = "") -> bool:
        name = runner or settings.get("runner", "dsh")
        if name == "custom":
            return bool(str(settings.get("command") or "").strip())
        if name == "acp":
            # The preset (or the configured adapter command) must exist on PATH;
            # a missing adapter is reported instead of silently queueing.
            return runner_available("acp", settings)
        return runner_available(name)

    # ── run creation / lookup ────────────────────────────────────────

    def start_run(
        self,
        draft_id: str,
        *,
        runner: str = "",
        mode: str = "agent",
        batch_id: str = "",
    ) -> dict[str, Any]:
        draft = self.store.get_draft(draft_id)
        if draft is None:
            raise BacktestError("draft not found", 404)
        if draft.get("exported_path"):
            raise BacktestError("已导出的 ADR 不能再回测；如需重新验证请删除草稿后重新生成", 409)
        active = self.store.active_backtest_run(draft_id)
        if active is not None:
            return active
        member = self.adr.member(draft["member_id"])
        repo_root = self.adr._repo_root(member)
        settings = self.store.agent_settings()
        try:
            record = self.store.create_backtest_run(
                {
                    "draft_id": draft_id,
                    "member_id": draft["member_id"],
                    "status": "queued",
                    "mode": mode if mode in AGENT_MODES else "agent",
                    "runner": runner or settings["runner"],
                    "repo_root": str(repo_root),
                    "workspace": "",
                    "task_path": "",
                    "result_path": "",
                    "log_path": "",
                    "batch_id": batch_id,
                    "created_at": _now(),
                }
            )
        except Exception:
            active = self.store.active_backtest_run(draft_id)
            if active is not None:
                return active
            raise
        run_id = record["id"]
        workspace = self.runs_dir / run_id
        workspace.mkdir(parents=True, exist_ok=True)
        task_path = workspace / "task.md"
        result_path = workspace / "result.json"
        log_path = workspace / "agent.log"
        record = self.store.update_backtest_run(
            run_id,
            workspace=str(workspace),
            task_path=str(task_path),
            result_path=str(result_path),
            log_path=str(log_path),
        ) or record
        return record

    def start_many(
        self,
        draft_ids: list[str],
        *,
        runner: str = "",
        mode: str = "agent",
    ) -> dict[str, Any]:
        """Queue one run per draft under a shared batch id.

        A draft that already has an active run is reported as skipped instead of
        being silently re-batched, so the batch progress stays exact while the
        older run keeps running and shows up in the draft/commit tables.
        """
        batch_id = str(uuid.uuid4())
        runs: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in draft_ids:
            draft_id = str(raw or "").strip()
            if not draft_id or draft_id in seen:
                continue
            seen.add(draft_id)
            active = self.store.active_backtest_run(draft_id)
            if active is not None:
                skipped.append(
                    {
                        "draft_id": draft_id,
                        "reason": f"已有回测在进行中（{active['id']}）",
                    }
                )
                continue
            try:
                runs.append(
                    self.start_run(draft_id, runner=runner, mode=mode, batch_id=batch_id)
                )
            except BacktestError as error:
                skipped.append({"draft_id": draft_id, "reason": str(error)})
        return {"batch_id": batch_id, "runs": runs, "skipped": skipped}

    def batch_progress(self, batch_id: str) -> dict[str, Any]:
        """Per-status progress plus the per-draft rows the workbench renders."""
        counts = self.store.count_backtest_runs(batch_id)
        runs = self.store.list_backtest_runs(batch_id=batch_id, limit=200)
        backtests = self.store.backtests_for([run["draft_id"] for run in runs])
        total = sum(counts.values())
        succeeded = counts.get("succeeded", 0)
        failed = counts.get("failed", 0)
        cancelled = counts.get("cancelled", 0)
        finished = succeeded + failed + cancelled
        items = []
        for run in runs:
            record = backtests.get(run["draft_id"]) or {}
            # A failed run may leave yesterday's backtest row behind; only show
            # the verdict this run actually produced.
            if record.get("run_id") and record.get("run_id") != run["id"]:
                record = {}
            items.append(
                {
                    "run_id": run["id"],
                    "draft_id": run["draft_id"],
                    "draft_title": run.get("draft_title") or "",
                    "status": run["status"],
                    "error_message": run.get("error_message", "") or "",
                    "verdict": record.get("verdict", "") or "",
                    "confidence": record.get("confidence"),
                    "backtest_status": record.get("status", "") or "",
                }
            )
        return {
            "batch_id": batch_id,
            "counts": counts,
            "progress": {
                "total": total,
                "completed": succeeded,
                "finished": finished,
                "failed": failed,
                "cancelled": cancelled,
                "running": counts.get("running", 0) + counts.get("validating", 0),
                "queued": counts.get("queued", 0),
                "percent": round(finished * 100 / total) if total else 100,
            },
            "items": items,
        }

    def get_run(self, run_id: str) -> dict[str, Any]:
        run = self.store.get_backtest_run(run_id)
        if run is None:
            raise BacktestError("backtest run not found", 404)
        return run

    def list_runs(
        self,
        *,
        draft_id: str = "",
        status: str = "",
        limit: int = 50,
        offset: int = 0,
        member_id: str = "",
        batch_id: str = "",
    ) -> dict[str, Any]:
        return {
            "items": self.store.list_backtest_runs(
                draft_id, status, limit, offset, member_id, batch_id
            ),
            "limit": limit,
            "offset": offset,
        }

    def logs(self, run_id: str, tail: int = 200) -> dict[str, Any]:
        run = self.get_run(run_id)
        path = Path(run.get("log_path") or "")
        return {"run_id": run_id, "log": _tail(path, tail), "path": str(path)}

    def run_context(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        draft = self.store.get_draft(run["draft_id"])
        if draft is None:
            raise BacktestError("draft not found", 404)
        repo_root = Path(run.get("repo_root") or "")
        settings = self.store.agent_settings()
        generation = self.store.get_generation(draft.get("generation_id", "")) or {}
        return {
            "schema_version": 2,
            "run": run,
            "draft": draft,
            "repo_root": str(repo_root),
            "head": agent_tools.git_query(repo_root, "log", limit=1)["commits"][:1],
            "generation_evidence": (generation.get("parsed") or {}).get("evidence", []),
            "previous_backtest": self.store.get_backtest(draft["id"]),
            "result_path": run.get("result_path", ""),
            "write_command": f"{self._cli()} adr agent write --run-id {run_id} --file result.json --json",
            "fail_command": f"{self._cli()} adr agent fail --run-id {run_id} --message \"...\" --json",
            "settings": {
                key: settings.get(key)
                for key in (
                    "runner",
                    "acp_provider",
                    "timeout_seconds",
                    "idle_timeout_seconds",
                    "write_report",
                    "fallback_to_prompt",
                )
            },
            "limits": {
                "max_evidence": 50,
                "max_search_matches": agent_tools.MAX_SEARCH_MATCHES,
                "max_read_lines": 2000,
            },
        }

    # ── worker ───────────────────────────────────────────────────────

    def run(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] != "queued":
            return run
        if run.get("cancel_requested"):
            return self._finish(run_id, "cancelled", error_message="已取消")
        draft = self.store.get_draft(run["draft_id"])
        if draft is None:
            return self._finish(run_id, "failed", error_message="draft not found")
        settings = self.store.agent_settings()
        if run.get("mode") == "prompt":
            return self._prompt_fallback(run, draft, "使用单次提示词回测")
        runner = run.get("runner") or settings.get("runner", "dsh")
        repo_root = Path(run.get("repo_root") or "")
        workspace = Path(run.get("workspace") or "")
        workspace.mkdir(parents=True, exist_ok=True)
        task_path = Path(run.get("task_path") or workspace / "task.md")
        result_path = Path(run.get("result_path") or workspace / "result.json")
        log_path = Path(run.get("log_path") or workspace / "agent.log")

        if not self.runner_ready(settings, runner):
            if runner == "custom":
                reason = "自定义 Agent 未配置 command"
            elif runner == "acp":
                reason = "ACP Agent 不可用：请检查适配器命令或 ACP Provider"
            else:
                reason = f"Agent runner 不可用: {runner}"
            if settings.get("fallback_to_prompt"):
                return self._prompt_fallback(run, draft, reason)
            return self._finish(run_id, "failed", error_message=reason)

        try:
            task = self._task_markdown(draft, run, settings, repo_root)
            task_path.write_text(task, encoding="utf-8")
        except OSError as error:
            return self._finish(run_id, "failed", error_message=f"无法写入任务书：{error}")
        env = self._agent_env(run, repo_root, workspace)
        self.store.update_backtest_run(
            run_id,
            status="running",
            started_at=_now(),
            runner=runner,
            mode="agent",
        )
        if self._is_cancelled(run_id):
            return self._finish(run_id, "cancelled", error_message="已取消")

        def on_process(process: AgentProcess) -> None:
            with self._lock:
                self._processes[run_id] = process

        stop_watch = threading.Event()

        def watch_cancel() -> None:
            # The cancel may come from another process (CLI) that cannot reach
            # this process object, so poll the durable flag as well.
            while not stop_watch.wait(2.0):
                row = self.store.get_backtest_run(run_id)
                if row is None or not row.get("cancel_requested"):
                    continue
                with self._lock:
                    process = self._processes.get(run_id)
                if process is not None:
                    process.cancel()
                return

        watcher = threading.Thread(
            target=watch_cancel, name=f"adr-backtest-cancel-{run_id[:8]}", daemon=True
        )
        watcher.start()
        try:
            outcome = run_agent(
                settings,
                repo_root=repo_root,
                workspace=workspace,
                task_path=task_path,
                log_path=log_path,
                env=env,
                workspace_cli=self._cli(),
                run_id=run_id,
                on_process=on_process,
            )
        except AgentRunnerError as error:
            with self._lock:
                self._processes.pop(run_id, None)
            if settings.get("fallback_to_prompt"):
                return self._prompt_fallback(run, draft, str(error))
            return self._finish(run_id, "failed", error_message=str(error))
        except Exception as error:  # never leave a run stuck in "running"
            logger.exception("agent backtest crashed for run %s", run_id)
            return self._finish(run_id, "failed", error_message=f"Agent 执行异常：{error}")
        finally:
            stop_watch.set()
            with self._lock:
                self._processes.pop(run_id, None)

        if outcome.argv:
            self.store.update_backtest_run(
                run_id,
                command=" ".join(shlex.quote(item) for item in outcome.argv),
                exit_code=outcome.exit_code,
                duration_ms=max(outcome.duration_ms, _elapsed_ms(run)),
            )
        current = self.store.get_backtest_run(run_id) or run
        if current["status"] in RUN_TERMINAL:
            return current
        if outcome.cancelled or self._is_cancelled(run_id) or current.get("cancel_requested"):
            return self._finish(run_id, "cancelled", error_message="已取消")
        if outcome.timed_out:
            return self._finish(
                run_id, "failed", error_message=f"Agent 超时（>{settings['timeout_seconds']}s）"
            )
        if outcome.idle_timed_out:
            return self._finish(
                run_id,
                "failed",
                error_message=f"Agent 长时间无输出（>{settings['idle_timeout_seconds']}s）",
            )
        if outcome.exit_code not in (0, None):
            tail = _tail(log_path, 20)
            return self._finish(
                run_id,
                "failed",
                error_message=f"Agent 退出码 {outcome.exit_code}" + (f"：{tail[-500:]}" if tail else ""),
                exit_code=outcome.exit_code,
                duration_ms=outcome.duration_ms,
            )
        if not result_path.is_file():
            return self._finish(
                run_id,
                "failed",
                error_message="Agent 未提交 result.json（应调用 adr agent write）",
                exit_code=outcome.exit_code,
                duration_ms=outcome.duration_ms,
            )
        try:
            payload = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            return self._finish(
                run_id,
                "failed",
                error_message=f"result.json 不是合法 JSON: {error}",
                exit_code=outcome.exit_code,
                duration_ms=outcome.duration_ms,
            )
        try:
            return self.write_result(run_id, payload, origin="worker")
        except BacktestResultError as error:
            return self._finish(
                run_id,
                "failed",
                error_message=str(error),
                exit_code=outcome.exit_code,
                duration_ms=outcome.duration_ms,
            )
        except Exception as error:
            logger.exception("backtest result intake failed for run %s", run_id)
            return self._finish(
                run_id,
                "failed",
                error_message=f"结果写入失败：{error}",
                exit_code=outcome.exit_code,
                duration_ms=outcome.duration_ms,
            )

    def cancel(self, run_id: str) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] in RUN_TERMINAL:
            return run
        with self._lock:
            self._cancelled.add(run_id)
            process = self._processes.get(run_id)
        self.store.update_backtest_run(run_id, cancel_requested=1)
        if process is not None:
            process.cancel()
        return self.get_run(run_id)

    def _is_cancelled(self, run_id: str) -> bool:
        with self._lock:
            if run_id in self._cancelled:
                return True
        run = self.store.get_backtest_run(run_id)
        return bool(run and run.get("cancel_requested"))

    # ── result intake ────────────────────────────────────────────────

    def write_result(
        self,
        run_id: str,
        payload: Any,
        *,
        origin: str = "cli",
        raw_text: str = "",
    ) -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] == "succeeded":
            return {"run": run, "backtest": self.store.get_backtest(run["draft_id"])}
        if run["status"] in ("failed", "cancelled"):
            raise BacktestError(f"该运行已结束（{run['status']}），不能再写入结果", 409)
        draft = self.store.get_draft(run["draft_id"])
        if draft is None:
            raise BacktestError("draft not found", 404)
        repo_root = Path(run.get("repo_root") or "")
        self.store.update_backtest_run(run_id, status="validating")
        try:
            result = validate_backtest_result(payload, repo_root)
        except BacktestResultError as error:
            self._finish(run_id, "failed", error_message=str(error))
            raise
        raw = raw_text or json.dumps(payload, ensure_ascii=False)
        created_at = _now()
        model = str(result.get("agent", {}).get("model") or "")
        duration_ms = max(
            int(result.get("agent", {}).get("duration_ms") or 0), _elapsed_ms(run)
        )
        previous = self.store.get_backtest(draft["id"]) or {}
        record = self.store.upsert_backtest(
            {
                "draft_id": draft["id"],
                "status": "ready",
                "verdict": result["verdict"],
                "confidence": result["confidence"],
                "reasons": result["reasons"],
                "evidence": result["evidence"],
                "recommendation": result["recommendation"],
                "model": model or f"agent:{run.get('runner', '')}",
                "prompt_text": "",
                "prompt_rendered": self._read_task(run),
                "raw_response": raw[:200_000],
                "error_message": "",
                "duration_ms": duration_ms,
                "created_at": created_at,
                "completed_at": created_at,
                "mode": "agent",
                "run_id": run_id,
                "claims": result["claims"],
                "contradictions": result["contradictions"],
                "checked": result["checked"],
                "limitations": result["limitations"],
            }
        )
        document_error = ""
        report_path = ""
        try:
            updated_draft, report_path = self._sync_documents(
                draft,
                result,
                run,
                record,
                created_at=created_at,
                previous_report=str(previous.get("report_path") or ""),
            )
        except Exception as error:  # documents must not destroy a valid result
            document_error = f"回测结果已保存，但 ADR/报告同步失败：{error}"
            logger.exception("backtest document sync failed for draft %s", draft["id"])
            updated_draft = draft
        if report_path:
            self.store.update_backtest_report(draft["id"], report_path)
            record = self.store.get_backtest(draft["id"]) or record
        finished = _now()
        self.store.update_backtest_run(
            run_id,
            status="succeeded",
            finished_at=finished,
            result_digest="sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest(),
            backtest_id=record.get("id", ""),
            report_path=report_path,
            duration_ms=duration_ms,
            result_path=str(Path(run.get("workspace") or "") / "result.json"),
            error_message=document_error,
        )
        return {
            "run": self.get_run(run_id),
            "backtest": record,
            "draft": updated_draft,
            "report_path": report_path,
            "document_error": document_error,
            "origin": origin,
        }

    def fail(self, run_id: str, message: str, *, raw: str = "") -> dict[str, Any]:
        run = self.get_run(run_id)
        if run["status"] in RUN_TERMINAL:
            return run
        if raw:
            log_path = Path(run.get("log_path") or "")
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with log_path.open("a", encoding="utf-8") as handle:
                handle.write(f"\n[agent fail] {raw[:20_000]}\n")
        return self._finish(run_id, "failed", error_message=str(message or "Agent 报告失败")[:2000])

    def _sync_documents(
        self,
        draft: dict[str, Any],
        result: dict[str, Any],
        run: dict[str, Any],
        record: dict[str, Any],
        *,
        created_at: str,
        previous_report: str = "",
    ) -> tuple[dict[str, Any], str]:
        repo_root = Path(run.get("repo_root") or "")
        adr_directory = self._adr_directory(repo_root)
        section = section_for_result(
            result,
            run_id=run["id"],
            mode="agent",
            runner=run.get("runner", ""),
            created_at=created_at,
        )
        updated_draft = sync_draft_section(self.store, draft, section)
        settings = self.store.agent_settings()
        report_path = ""
        if settings.get("write_report", True):
            report_path = write_report(
                repo_root,
                adr_directory,
                updated_draft,
                result,
                run=run,
                report_path=previous_report,
            )
        return updated_draft, report_path

    def _prompt_fallback(
        self, run: dict[str, Any], draft: dict[str, Any], reason: str
    ) -> dict[str, Any]:
        """Use the legacy single-prompt backtest when no agent can run."""
        run_id = run["id"]
        self.store.update_backtest_run(
            run_id, status="running", started_at=_now(), mode="prompt", error_message=reason[:2000]
        )
        started = time.monotonic()
        try:
            record = self.adr.backtest(draft["id"], force=True)
        except Exception as error:
            return self._finish(run_id, "failed", error_message=f"提示词回测失败：{error}")
        duration = int((time.monotonic() - started) * 1000)
        if record.get("status") == "failed":
            self.store.update_backtest_run(
                run_id,
                backtest_id=record.get("id", ""),
                duration_ms=duration,
                finished_at=_now(),
            )
            return self._finish(
                run_id,
                "failed",
                error_message=record.get("error_message") or "提示词回测失败",
                duration_ms=duration,
            )
        self.store.update_backtest_run(
            run_id,
            status="succeeded",
            backtest_id=record.get("id", ""),
            finished_at=_now(),
            duration_ms=duration,
            report_path=str(record.get("report_path") or ""),
        )
        return {
            "run": self.get_run(run_id),
            "backtest": record,
            "fallback_reason": reason,
        }

    # ── helpers ──────────────────────────────────────────────────────

    def _finish(
        self,
        run_id: str,
        status: str,
        *,
        error_message: str = "",
        exit_code: int | None = None,
        duration_ms: int = 0,
    ) -> dict[str, Any]:
        with self._lock:
            self._cancelled.discard(run_id)
        return self.store.update_backtest_run(
            run_id,
            status=status,
            finished_at=_now(),
            error_message=error_message[:4000],
            exit_code=exit_code,
            duration_ms=duration_ms,
        ) or self.get_run(run_id)

    @staticmethod
    def _adr_directory(repo_root: Path) -> Path:
        from .service import EXPORT_DIR_CANDIDATES

        return next(
            (
                repo_root / candidate
                for candidate in EXPORT_DIR_CANDIDATES
                if (repo_root / candidate).is_dir()
            ),
            repo_root / "docs" / "adr",
        )

    def _read_task(self, run: dict[str, Any]) -> str:
        task_path = Path(run.get("task_path") or "")
        if not task_path.is_file():
            return ""
        try:
            return task_path.read_text(encoding="utf-8")[:MAX_TASK_CHARS]
        except OSError:
            return ""

    def _agent_env(self, run: dict[str, Any], repo_root: Path, workspace: Path) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "CODE_EVOLUTION_RUN_ID": run["id"],
                "CODE_EVOLUTION_DRAFT_ID": run["draft_id"],
                "CODE_EVOLUTION_CLI": self._cli(),
                "CODE_EVOLUTION_WORKSPACE": str(workspace),
                "CODE_EVOLUTION_REPO": str(repo_root),
            }
        )
        return env

    def _task_markdown(
        self,
        draft: dict[str, Any],
        run: dict[str, Any],
        settings: dict[str, Any],
        repo_root: Path,
    ) -> str:
        cli = self._cli()
        run_id = run["id"]
        draft_id = draft["id"]
        previous = self.store.get_backtest(draft_id)
        previous_text = ""
        if previous:
            previous_text = (
                f"\n## 上一次回测（仅供参考，不要照抄）\n\n"
                f"- 结论：{previous.get('verdict')} · 置信度 "
                f"{confidence_percent(previous.get('confidence'))}%\n"
                f"- 时间：{previous.get('created_at')}\n"
            )
        schema = json.dumps(
            {
                "schema_version": 2,
                "verdict": "consistent | partial | contradicted | unverifiable",
                "confidence": 0.0,
                "summary": "一句话结论，<=200 字",
                "claims": [
                    {
                        "claim": "ADR 的关键声明",
                        "status": "supported | contradicted | unverified",
                        "evidence": [0, 1],
                    }
                ],
                "reasons": ["逐条说明，引用文件/行"],
                "evidence": [
                    {
                        "path": "src/example.py",
                        "line": 42,
                        "end_line": 60,
                        "note": "该行如何证明或反驳声明",
                        "excerpt": "关键代码片段（可选，<=200 字）",
                    }
                ],
                "contradictions": [
                    {"path": "src/legacy.py", "line": 8, "note": "与 ADR 矛盾的实现"}
                ],
                "recommendation": "<=120 字",
                "checked": ["实际检查过的文件/符号/提交"],
                "limitations": ["未能核验的部分"],
            },
            ensure_ascii=False,
            indent=2,
        )
        adr_markdown = draft.get("markdown") or ""
        native_tools = bool(settings.get("native_tools", True))
        if native_tools:
            read_rule = (
                "3. 使用你自带的代码读取/搜索工具检查仓库（Claude 的 Read/Grep/Glob、"
                "DSH 的读取/搜索工具，或 Bash 的 sed/grep）；不要一次读取整个大文件，"
                "先用搜索定位再按行读取。"
            )
            read_note = (
                "读取仓库优先使用你的原生工具；代码图与调用关系必须使用下面的 "
                "`adr agent graph`；结果提交必须使用 `write`/`fail`。"
            )
            query_commands = f"""{cli} adr agent context --run-id {run_id} --json
{cli} adr agent graph   --run-id {run_id} --action symbol|callers|callees|file --value <name-or-path> --json"""
            workflow_extra = (
                "3. 用原生 Grep/Read（或 Bash 的 sed/grep）定位实现与反向证据；"
                "调用关系、符号定义用 `adr agent graph`；"
                "需要看提交时用原生 Bash 执行 `git log/show/blame`，输出大时加 "
                "`--stat` 或限制条数。"
            )
        else:
            read_rule = (
                "3. 只能通过下面的 CLI 读取仓库；所有结论必须能对应到 `path:line` 证据。"
            )
            read_note = "所有仓库读取都要走下面的 CLI；结果提交使用 `write`/`fail`。"
            query_commands = f"""{cli} adr agent context --run-id {run_id} --json
{cli} adr agent read    --run-id {run_id} --path <repo-relative-path> [--start 1 --end 120] --json
{cli} adr agent search  --run-id {run_id} --query "<text>" [--glob '*.py'] [--regex] [--max 50] --json
{cli} adr agent git     --run-id {run_id} --action log|show|diff|blame [--ref HEAD] [--path <path>] --json
{cli} adr agent graph   --run-id {run_id} --action symbol|callers|callees|file --value <name-or-path> --json"""
            workflow_extra = (
                "3. 用 `search` 定位、`read` 查看实现、`git` 查看引入/回退提交、"
                "`graph` 查符号与调用关系。"
            )
        return f"""# ADR 回测任务（run {run_id}）

你是 CodeEvolution 的 ADR 回测 Agent。你的任务不是改写 ADR，而是**用真实代码证据**
判断这条架构决策当前是否仍然成立、是否已经在代码中实现，或是否与代码矛盾。

## 目标仓库

- 仓库：`{repo_root}`
- 草稿：`{draft_id}`
- 标题：{draft.get('title', '')}
- 运行：`{run_id}`
- 证据写入：`{run.get('result_path', '')}`

## ADR 内容

````markdown
{adr_markdown}
````
{previous_text}
## 硬性规则

1. 必须实际调用工具检查代码、git 历史或代码图；**不得只根据 ADR 文本推断**。
2. 不得修改仓库文件、不得写数据库、不得执行测试或构建。
{read_rule}
4. 结束时必须调用 `write` 提交；失败则调用 `fail`。不要打印 result.json 全文。
5. 证据路径必须使用仓库相对路径，且文件当前必须存在。

## 可用命令

{read_note}

查询（全部输出 JSON）：

```bash
{query_commands}
```

提交：

```bash
{cli} adr agent write --run-id {run_id} --file result.json --json
{cli} adr agent fail  --run-id {run_id} --message "<原因>" --json
```

## 建议流程

1. `context` 读取草稿、上一次回测和生成时命中的证据文件。
2. 把 ADR 拆成 2-6 条可验证的声明（例如“网关已迁移到 Rust”）。
{workflow_extra}
4. 逐条判定 `supported / contradicted / unverified`，汇总成 verdict 与 confidence：
   - 所有关键声明都有当前代码支撑 → `consistent`（建议 ≥0.8）
   - 部分实现或部分无法验证 → `partial`
   - 有明确代码与 ADR 冲突 → `contradicted`，并至少给一条 contradictions
   - 证据不足 → `unverifiable`
5. 写 `result.json`（见下方 schema），然后执行 `write`。

## result.json schema

```json
{schema}
```

## 预算

- 最多约 40 次工具调用，墙钟上限 {int(settings.get('timeout_seconds') or 600)} 秒。
- 证据最多 50 条；每条必须包含 `path`、`line`、`note`。
- 如果时间不够：优先完成最关键的 2-3 条声明，写入已核验部分，并在 `limitations`
  中说明未完成项；不要虚构证据。
"""


class BacktestScheduler:
    """Bounded worker pool for agent runs; state lives in SQLite."""

    def __init__(self, service: BacktestService, *, workers: int = 2):
        self.service = service
        self.executor = ThreadPoolExecutor(
            max_workers=max(1, workers), thread_name_prefix="adr-backtest"
        )
        self.futures: dict[str, Any] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None

    def start(self) -> None:
        self.service.store.recover_backtest_runs()
        for run in self.service.store.queued_backtest_runs(limit=100):
            self.submit(str(run["id"]))
        if self._poller is None:
            self._poller = threading.Thread(
                target=self._poll_queue, name="adr-backtest-queue", daemon=True
            )
            self._poller.start()

    def _poll_queue(self) -> None:
        # CLI ``--detach`` and recovered runs are durable queue entries; a
        # running web server must pick them up without a restart.
        while not self._stop.wait(3.0):
            try:
                for run in self.service.store.queued_backtest_runs(limit=20):
                    self.submit(str(run["id"]))
            except Exception:
                logger.exception("polling adr backtest queue failed")

    def submit(self, run_id: str):
        with self._lock:
            future = self.futures.get(run_id)
            if future is not None and not future.done():
                return future
            future = self.executor.submit(self.service.run, run_id)
            self.futures[run_id] = future
        return future

    def close(self) -> None:
        self._stop.set()
        if self._poller is not None:
            self._poller.join(timeout=2.0)
            self._poller = None
        self.executor.shutdown(wait=False, cancel_futures=True)


__all__ = [
    "AGENT_MODES",
    "BacktestError",
    "BacktestScheduler",
    "BacktestService",
    "RUN_ACTIVE",
    "RUN_TERMINAL",
    "promote_report",
    "render_adr_section",
    "report_directory",
    "validate_backtest_result",
    "verdict_label",
]
