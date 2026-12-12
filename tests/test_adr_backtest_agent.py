"""API integration coverage for agent-driven ADR backtests.

A deterministic fake agent (a small Python script) stands in for the real CLI
agent: it reads the run workspace, writes result.json and exits.  The tests
exercise the durable run, validation, ADR section sync, report file and export
provenance, plus the failure path for fabricated evidence.
"""

import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from codeevolution.adr.backtest import BacktestScheduler, BacktestService
from codeevolution.adr.service import AdrService
from codeevolution.adr.store import AdrStore
from codeevolution.api import create_app

DRAFT_MARKDOWN = """---
status: proposed
date: 2026-11-30
---

# 引入支付网关适配器

## Context and Problem Statement

支付渠道需要独立演进。

## Decision Outcome

Chosen option: "适配器"
"""


class SyncScheduler:
    def __init__(self, service):
        self.service = service

    def start(self):
        pass

    def close(self):
        pass

    def submit(self, generation_id):
        self.service.run(generation_id)


def _git(repo, *args):
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=dev", *args],
        check=True,
        capture_output=True,
    )


def _fake_agent(path: Path, result: dict, *, exit_code: int = 0) -> str:
    path.write_text(
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "workspace = Path(os.environ['CODE_EVOLUTION_WORKSPACE'])\n"
        f"payload = json.loads({json.dumps(json.dumps(result, ensure_ascii=False))})\n"
        "(workspace / 'result.json').write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')\n"
        f"print('fake agent done')\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return path.as_posix()


def _setup(tmp_path, result: dict, completer=None, scheduler=None):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "payments.py").write_text(
        "def pay():\n    return 'ok'\n", encoding="utf-8"
    )
    _git(repo, "init", "-q")
    _git(repo, "add", "app/payments.py")
    _git(repo, "commit", "-qm", "feat: payments")

    store = AdrStore(tmp_path / "data" / "adr.db")
    member = SimpleNamespace(
        id="member-1", display_name="shop", registered_path=str(repo)
    )
    service = AdrService(store, lambda mid: member if mid == member.id else None, completer)
    generation = store.create_generation(
        member_id="member-1",
        source_kind="text",
        source_ref="决策",
        source_payload={"text": {"text": "决策"}},
        source_digest="sha256:x",
        status="succeeded",
    )
    draft = store.create_draft(
        generation_id=generation["id"],
        member_id="member-1",
        source_kind="text",
        source_ref="决策",
        title="引入支付网关适配器",
        slug="add-payment-gateway-adapter",
        markdown=DRAFT_MARKDOWN,
        status="proposed",
        confidence=0.8,
    )
    snapshot_store = SimpleNamespace(
        get_snapshot=lambda snapshot_id: SimpleNamespace(member_id="member-1")
    )
    runtime = SimpleNamespace(store=snapshot_store, start=lambda: None, close=lambda: None)
    dependencies = {
        "adr_store": store,
        "adr_service": service,
        "adr_scheduler": SyncScheduler(service),
        "snapshot_runtime": runtime,
    }
    if scheduler is not None:
        dependencies["backtest_scheduler"] = scheduler
    app = create_app(dependencies)
    agent_script = _fake_agent(tmp_path / "fake_agent.py", result)
    return repo, store, service, draft, agent_script, TestClient(app)


VALID_RESULT = {
    "schema_version": 2,
    "verdict": "consistent",
    "confidence": 0.92,
    "summary": "支付适配器已经在代码中实现。",
    "claims": [{"claim": "存在支付适配入口", "status": "supported", "evidence": [0]}],
    "reasons": ["app/payments.py 提供了 pay() 入口"],
    "evidence": [{"path": "app/payments.py", "line": 1, "note": "适配器入口"}],
    "recommendation": "无需调整。",
    "checked": ["读取 app/payments.py"],
    "limitations": [],
}


def _configure(client, agent_script: str):
    response = client.put(
        "/api/adr/agent-settings",
        json={
            "runner": "custom",
            "command": f"{sys.executable} {agent_script}",
            "timeout_seconds": 60,
            "idle_timeout_seconds": 60,
            "write_report": True,
            "fallback_to_prompt": False,
        },
    )
    assert response.status_code == 200, response.text


def _run_backtest(client, draft_id: str):
    created = client.post(
        "/api/adr/backtest-runs", json={"draft_id": draft_id, "mode": "agent"}
    )
    assert created.status_code == 202, created.text
    run_id = created.json()["run"]["id"]
    return client.get(f"/api/adr/backtest-runs/{run_id}").json()


def test_agent_backtest_syncs_adr_section_report_and_export(tmp_path):
    repo, _store, _service, draft, agent_script, client = _setup(tmp_path, VALID_RESULT)
    with client:
        _configure(client, agent_script)
        payload = _run_backtest(client, draft["id"])

        run = payload["run"]
        assert run["status"] == "succeeded", run.get("error_message")
        assert payload["backtest"]["verdict"] == "consistent"
        assert payload["backtest"]["mode"] == "agent"
        assert payload["backtest"]["run_id"] == run["id"]
        assert payload["backtest"]["claims"][0]["status"] == "supported"
        assert payload["backtest"]["report_path"].startswith("docs/adr/backtests/")
        assert (repo / payload["backtest"]["report_path"]).is_file()

        task = Path(payload["run"]["task_path"]).read_text(encoding="utf-8")
        assert "使用你自带的代码读取/搜索工具" in task
        assert "adr agent graph" in task
        assert "adr agent read" not in task
        assert "adr agent search" not in task

        updated = client.get(f"/api/adr/drafts/{draft['id']}").json()["draft"]
        assert "<!-- codeevolution:backtest:start -->" in updated["markdown"]
        assert "支付适配器已经在代码中实现" in updated["markdown"]
        assert updated["review_status"] == "pending"

        # The run/list endpoints expose the audit trail and log.
        client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "reviewer": "alice"},
        )
        exported = client.post(f"/api/adr/drafts/{draft['id']}/export").json()
        content = Path(exported["path"]).read_text(encoding="utf-8")
        assert "  backtest:" in content
        assert 'verdict: "consistent"' in content
        assert 'run_id: "' in content
        assert (repo / exported["report_path"]).is_file()
        assert exported["report_path"].endswith(".backtest.md")
        assert "draft-" not in Path(exported["report_path"]).name

        listing = client.get(
            "/api/adr/backtest-runs", params={"draft_id": draft["id"]}
        ).json()
        assert listing["items"][0]["id"] == run["id"]
        logs = client.get(f"/api/adr/backtest-runs/{run['id']}/logs").json()
        assert "fake agent done" in logs["log"]


def test_agent_backtest_rejects_evidence_outside_repo(tmp_path):
    bad = {
        **VALID_RESULT,
        "evidence": [{"path": "../escape.py", "line": 1, "note": "伪造证据"}],
    }
    _repo, _store, _service, draft, agent_script, client = _setup(tmp_path, bad)
    with client:
        _configure(client, agent_script)
        payload = _run_backtest(client, draft["id"])
        assert payload["run"]["status"] == "failed"
        assert "仓库内" in payload["run"]["error_message"]
        assert payload["backtest"] is None
        unchanged = client.get(f"/api/adr/drafts/{draft['id']}").json()["draft"]
        assert "codeevolution:backtest:start" not in unchanged["markdown"]


def test_agent_backtest_falls_back_to_prompt_when_runner_missing(tmp_path):
    prompt_reply = json.dumps(
        {
            "verdict": "partial",
            "confidence": 0.55,
            "reasons": ["fallback prompt ran"],
            "evidence": [{"path": "app/payments.py", "line": 1, "note": "入口"}],
            "recommendation": "补全实现",
        },
        ensure_ascii=False,
    )
    _repo, _store, service, draft, _agent_script, client = _setup(
        tmp_path, VALID_RESULT, completer=lambda prompt: prompt_reply
    )
    with client:
        response = client.put(
            "/api/adr/agent-settings",
            json={
                "runner": "custom",
                "command": "",
                "timeout_seconds": 60,
                "fallback_to_prompt": True,
                "write_report": False,
            },
        )
        assert response.status_code == 200
        payload = _run_backtest(client, draft["id"])
        run = payload["run"]
        assert run["status"] == "succeeded", run.get("error_message")
        assert run["mode"] == "prompt"
        assert "未配置 command" in run["error_message"]
        assert payload["backtest"]["verdict"] == "partial"
        assert payload["backtest"]["mode"] == "prompt"


def test_agent_backtest_cli_tools_mode_lists_read_and_search(tmp_path):
    _repo, _store, _service, draft, agent_script, client = _setup(tmp_path, VALID_RESULT)
    with client:
        response = client.put(
            "/api/adr/agent-settings",
            json={
                "runner": "custom",
                "command": f"{sys.executable} {agent_script}",
                "timeout_seconds": 60,
                "fallback_to_prompt": False,
                "write_report": False,
                "native_tools": False,
            },
        )
        assert response.status_code == 200
        payload = _run_backtest(client, draft["id"])
        task = Path(payload["run"]["task_path"]).read_text(encoding="utf-8")
        assert "只能通过下面的 CLI 读取仓库" in task
        assert "adr agent read" in task
        assert "adr agent search" in task


def test_agent_settings_round_trip(tmp_path):
    _repo, _store, _service, _draft, _agent_script, client = _setup(tmp_path, VALID_RESULT)
    with client:
        response = client.put(
            "/api/adr/agent-settings",
            json={
                "runner": "claude",
                "timeout_seconds": 120,
                "write_report": False,
                "native_tools": False,
            },
        )
        assert response.status_code == 200
        payload = response.json()
        assert payload["runner"] == "claude"
        assert payload["timeout_seconds"] == 120
        assert payload["write_report"] is False
        assert payload["native_tools"] is False
        assert "available_runners" in payload

def test_run_listing_restores_the_live_run_for_a_snapshot(tmp_path):
    """A re-entered workbench finds its in-flight run plus the draft context."""
    _repo, store, _service, draft, _agent_script, client = _setup(tmp_path, VALID_RESULT)
    active = store.create_backtest_run(
        {
            "draft_id": draft["id"],
            "member_id": "member-1",
            "status": "running",
            "mode": "agent",
            "runner": "dsh",
            "created_at": "2026-12-01T00:00:00+00:00",
            "started_at": "2026-12-01T00:00:01+00:00",
        }
    )
    finished = store.create_backtest_run(
        {
            "draft_id": draft["id"],
            "member_id": "member-1",
            "status": "succeeded",
            "mode": "agent",
            "created_at": "2026-11-30T00:00:00+00:00",
        }
    )
    with client:
        response = client.get(
            "/api/adr/backtest-runs",
            params={"snapshot_id": "snapshot-1", "status": "queued,running,validating"},
        )
        assert response.status_code == 200, response.text
        items = response.json()["items"]
        assert [item["id"] for item in items] == [active["id"]]
        # The join gives the banner its draft title/source without a second call.
        assert items[0]["draft_title"] == "引入支付网关适配器"
        assert items[0]["draft_source_kind"] == "text"

        # The old single-status filter and draft scoping still work.
        listed = client.get(
            "/api/adr/backtest-runs",
            params={"draft_id": draft["id"], "status": "succeeded"},
        ).json()
        assert [item["id"] for item in listed["items"]] == [finished["id"]]

        # Runs are scoped to the snapshot's member.
        other = client.get(
            "/api/adr/backtest-runs", params={"member_id": "member-2"}
        ).json()
        assert other["items"] == []


def test_agent_backtest_can_be_cancelled(tmp_path):
    slow_script = tmp_path / "slow_agent.py"
    slow_script.write_text(
        "import time\nprint('slow agent started')\ntime.sleep(60)\n",
        encoding="utf-8",
    )
    repo, store, service, draft, _agent_script, _client = _setup(
        tmp_path, VALID_RESULT
    )
    scheduler = BacktestScheduler(BacktestService(service), workers=1)
    client = TestClient(
        create_app(
            {
                "adr_store": store,
                "adr_service": service,
                "adr_scheduler": SyncScheduler(service),
                "backtest_scheduler": scheduler,
                "snapshot_runtime": SimpleNamespace(
                    store=SimpleNamespace(
                        get_snapshot=lambda snapshot_id: SimpleNamespace(member_id="member-1")
                    ),
                    start=lambda: None,
                    close=lambda: None,
                ),
            }
        )
    )
    with client:
        _configure(client, slow_script.as_posix())
        created = client.post(
            "/api/adr/backtest-runs", json={"draft_id": draft["id"], "mode": "agent"}
        )
        assert created.status_code == 202
        run_id = created.json()["run"]["id"]
        status = "queued"
        for _ in range(50):
            payload = client.get(f"/api/adr/backtest-runs/{run_id}").json()
            status = payload["run"]["status"]
            if status == "running":
                break
            time.sleep(0.1)
        assert status == "running"
        cancelled = client.post(f"/api/adr/backtest-runs/{run_id}/cancel").json()["run"]
        assert cancelled["cancel_requested"] == 1
        for _ in range(80):
            payload = client.get(f"/api/adr/backtest-runs/{run_id}").json()
            if payload["run"]["status"] in ("cancelled", "failed"):
                break
            time.sleep(0.1)
        assert payload["run"]["status"] == "cancelled", payload["run"]
        assert payload["backtest"] is None
        scheduler.close()


def _extra_draft(store, index: int) -> dict:
    generation = store.create_generation(
        member_id="member-1",
        source_kind="text",
        source_ref=f"决策 {index}",
        source_payload={"text": {"text": "决策"}},
        source_digest=f"sha256:extra{index}",
        status="succeeded",
    )
    return store.create_draft(
        generation_id=generation["id"],
        member_id="member-1",
        source_kind="text",
        source_ref=f"决策 {index}",
        title=f"批量草稿 {index}",
        slug=f"batch-draft-{index}",
        markdown=DRAFT_MARKDOWN,
        status="proposed",
        confidence=0.7,
    )


def test_batch_backtest_queues_one_run_per_draft(tmp_path):
    _repo, store, _service, draft, agent_script, client = _setup(tmp_path, VALID_RESULT)
    extras = [_extra_draft(store, index) for index in range(2)]
    draft_ids = [draft["id"], *(item["id"] for item in extras)]
    with client:
        _configure(client, agent_script)
        created = client.post(
            "/api/adr/backtest-runs/batch",
            json={"draft_ids": draft_ids + [draft_ids[0]]},
        )
        assert created.status_code == 202, created.text
        batch = created.json()
        batch_id = batch["batch_id"]
        assert batch_id
        # Duplicate ids collapse; the inline test scheduler already ran them.
        assert len(batch["runs"]) == 3
        assert batch["skipped"] == []
        assert {run["batch_id"] for run in batch["runs"]} == {batch_id}
        # The POST response reflects the queued state; execution is asynchronous.
        assert {run["status"] for run in batch["runs"]} == {"queued"}

        progress = client.get(f"/api/adr/backtest-runs/batches/{batch_id}").json()
        assert progress["progress"]["total"] == 3
        assert progress["progress"]["finished"] == 3
        assert progress["progress"]["failed"] == 0
        assert progress["progress"]["percent"] == 100
        by_draft = {item["draft_id"]: item for item in progress["items"]}
        assert set(by_draft) == set(draft_ids)
        assert all(item["verdict"] == "consistent" for item in by_draft.values())
        assert all(item["confidence"] == 0.92 for item in by_draft.values())

        listing = client.get(
            "/api/adr/backtest-runs", params={"batch_id": batch_id}
        ).json()
        assert len(listing["items"]) == 3

        # Each draft received the canonical backtest and the ADR section.
        for draft_id in draft_ids:
            payload = client.get(f"/api/adr/drafts/{draft_id}").json()
            assert payload["backtest"]["verdict"] == "consistent"


def test_batch_backtest_reports_skipped_drafts(tmp_path):
    _repo, store, _service, draft, agent_script, client = _setup(tmp_path, VALID_RESULT)
    running = store.create_backtest_run(
        {
            "draft_id": _extra_draft(store, 0)["id"],
            "member_id": "member-1",
            "status": "running",
            "mode": "agent",
        }
    )
    with client:
        _configure(client, agent_script)
        created = client.post(
            "/api/adr/backtest-runs/batch",
            json={"draft_ids": [draft["id"], running["draft_id"], "missing-draft"]},
        )
        assert created.status_code == 202, created.text
        batch = created.json()
        assert len(batch["runs"]) == 1
        reasons = {item["draft_id"]: item["reason"] for item in batch["skipped"]}
        assert "已有回测在进行中" in reasons[running["draft_id"]]
        assert "draft not found" in reasons["missing-draft"]

        progress = client.get(
            f"/api/adr/backtest-runs/batches/{batch['batch_id']}"
        ).json()
        assert progress["progress"]["total"] == 1
        assert progress["progress"]["finished"] == 1
        # The pre-existing run keeps its own batch (empty) and is not re-labelled.
        assert store.get_backtest_run(running["id"])["batch_id"] == ""


ACP_FAKE_AGENT = r'''
import json, sys
from pathlib import Path

payload = json.loads(__PAYLOAD__)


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
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"sessionId": "s-1"}})
    elif method == "session/prompt":
        Path.cwd().joinpath("result.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        send({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": "s-1",
            "update": {"sessionUpdate": "agent_message_chunk",
                       "content": {"type": "text", "text": "acp agent done"}}}})
        send({"jsonrpc": "2.0", "id": message["id"], "result": {"stopReason": "end_turn"}})
'''


def _fake_acp_agent(path: Path, result: dict) -> str:
    source = ACP_FAKE_AGENT.replace(
        "__PAYLOAD__", repr(json.dumps(result, ensure_ascii=False))
    )
    path.write_text(source, encoding="utf-8")
    return path.as_posix()


def test_acp_runner_backtest_completes_and_records_command(tmp_path):
    repo, _store, _service, draft, _agent_script, client = _setup(
        tmp_path, VALID_RESULT
    )
    acp_script = _fake_acp_agent(tmp_path / "fake_acp.py", VALID_RESULT)
    with client:
        response = client.put(
            "/api/adr/agent-settings",
            json={
                "runner": "acp",
                "command": f"{sys.executable} {acp_script}",
                "acp_provider": "claude",
                "timeout_seconds": 60,
                "idle_timeout_seconds": 60,
                "fallback_to_prompt": False,
                "write_report": True,
            },
        )
        assert response.status_code == 200, response.text
        assert response.json()["acp_provider"] == "claude"

        created = client.post(
            "/api/adr/backtest-runs", json={"draft_id": draft["id"], "mode": "agent"}
        )
        assert created.status_code == 202, created.text
        run_id = created.json()["run"]["id"]
        payload = created.json()
        for _ in range(100):
            payload = client.get(f"/api/adr/backtest-runs/{run_id}").json()
            if payload["run"]["status"] in ("succeeded", "failed", "cancelled"):
                break
            time.sleep(0.1)

        run = payload["run"]
        assert run["status"] == "succeeded", run.get("error_message")
        assert run["runner"] == "acp"
        assert "fake_acp.py" in run["command"]
        assert payload["backtest"]["mode"] == "agent"
        assert payload["backtest"]["verdict"] == "consistent"
        logs = client.get(f"/api/adr/backtest-runs/{run_id}/logs").json()
        assert "acp agent done" in logs["log"]
