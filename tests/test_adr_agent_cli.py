"""Integration coverage for the agent-facing ADR CLI (subprocess, real SQLite)."""

import json
import subprocess
import sys
from pathlib import Path

from codeevolution.adr.store import AdrStore


def _cli(data_dir: Path) -> list[str]:
    return [str(Path(sys.executable).with_name("codeevolution"))]


def _run(data_dir: Path, *args: str, check: bool = True):
    env = {"CODEEVOLUTION_DATA_DIR": str(data_dir), "PATH": "/usr/bin:/bin"}
    result = subprocess.run(
        [*_cli(data_dir), *args],
        capture_output=True,
        text=True,
        env=env,
    )
    if check and result.returncode != 0:
        raise AssertionError(
            f"cli failed ({result.returncode}): {result.stderr}\n{result.stdout}"
        )
    return result


def _fixture(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "payments.py").write_text("def pay():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=t", "add", "."],
        check=True,
    )
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "init"],
        check=True,
    )
    data = tmp_path / "data"
    data.mkdir()
    store = AdrStore(data / "adr.db")
    generation = store.create_generation(
        member_id="member-1",
        source_kind="text",
        source_ref="x",
        source_payload={},
        source_digest="s",
        status="succeeded",
    )
    draft = store.create_draft(
        generation_id=generation["id"],
        member_id="member-1",
        source_kind="text",
        source_ref="x",
        title="支付适配器",
        slug="pay-adapter",
        markdown="---\nstatus: proposed\n---\n\n# 支付适配器\n",
        status="proposed",
    )
    run = store.create_backtest_run(
        {
            "draft_id": draft["id"],
            "member_id": "member-1",
            "status": "running",
            "mode": "agent",
            "runner": "custom",
            "repo_root": str(repo),
            "workspace": str(tmp_path / "workspace"),
            "task_path": str(tmp_path / "workspace" / "task.md"),
            "result_path": str(tmp_path / "workspace" / "result.json"),
            "log_path": str(tmp_path / "workspace" / "agent.log"),
        }
    )
    (tmp_path / "workspace").mkdir(exist_ok=True)
    store.close()
    return data, repo, draft, run


def test_agent_cli_reads_repo_and_submits_result(tmp_path):
    data, repo, draft, run = _fixture(tmp_path)

    read = json.loads(
        _run(data, "adr", "agent", "read", "--run-id", run["id"], "--path", "app/payments.py", "--json").stdout
    )
    assert read["path"] == "app/payments.py"
    assert "def pay" in read["content"]

    search = json.loads(
        _run(data, "adr", "agent", "search", "--run-id", run["id"], "--query", "def pay", "--json").stdout
    )
    assert search["matches"][0]["path"] == "app/payments.py"

    git = json.loads(
        _run(data, "adr", "agent", "git", "--run-id", run["id"], "--action", "log", "--json").stdout
    )
    assert git["commits"]

    context = json.loads(
        _run(data, "adr", "agent", "context", "--run-id", run["id"], "--json").stdout
    )
    assert context["draft"]["id"] == draft["id"]
    assert context["write_command"].endswith("--json")

    result_path = tmp_path / "workspace" / "result.json"
    result_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "verdict": "consistent",
                "confidence": 0.9,
                "summary": "实现存在",
                "reasons": ["pay() 仍存在"],
                "evidence": [{"path": "app/payments.py", "line": 1, "note": "入口"}],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    written = json.loads(
        _run(
            data,
            "adr",
            "agent",
            "write",
            "--run-id",
            run["id"],
            "--file",
            str(result_path),
            "--json",
        ).stdout
    )
    assert written["run"]["status"] == "succeeded"
    assert written["backtest"]["verdict"] == "consistent"
    assert written["report_path"].startswith("docs/adr/backtests/")


def test_agent_cli_rejects_path_escape_and_invalid_result(tmp_path):
    data, _repo, _draft, run = _fixture(tmp_path)
    escaped = _run(
        data,
        "adr",
        "agent",
        "read",
        "--run-id",
        run["id"],
        "--path",
        "../etc/passwd",
        "--json",
        check=False,
    )
    assert escaped.returncode == 3

    bad = tmp_path / "workspace" / "result.json"
    bad.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "verdict": "consistent",
                "confidence": 0.9,
                "summary": "x",
                "reasons": ["x"],
                "evidence": [{"path": "app/payments.py", "line": 999, "note": "越界"}],
            }
        ),
        encoding="utf-8",
    )
    written = _run(
        data,
        "adr",
        "agent",
        "write",
        "--run-id",
        run["id"],
        "--file",
        str(bad),
        "--json",
        check=False,
    )
    assert written.returncode == 2
    assert "超出文件范围" in written.stderr


def test_agent_config_cli_round_trip(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    AdrStore(data / "adr.db").close()
    saved = json.loads(
        _run(
            data,
            "adr",
            "agent",
            "config",
            "--runner",
            "claude",
            "--timeout-seconds",
            "90",
            "--no-write-report",
            "--no-native-tools",
            "--json",
        ).stdout
    )
    assert saved["runner"] == "claude"
    assert saved["timeout_seconds"] == 90
    assert saved["write_report"] is False
    assert saved["native_tools"] is False
    shown = json.loads(_run(data, "adr", "agent", "config", "--json").stdout)
    assert shown["runner"] == "claude"
    assert shown["native_tools"] is False
