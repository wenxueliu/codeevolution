"""API integration coverage for LLM-backed ADR generation.

The model is the only decision source, so the tests inject a deterministic
completer and assert the whole chain: source input -> rendered prompt ->
stored trace -> MADR draft -> export into the repository.
"""

import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from codeevolution.adr.service import AdrService
from codeevolution.adr.store import AdrStore
from codeevolution.api import create_app
from codeevolution.infrastructure.analysis_snapshot_sqlite import AnalysisSnapshotSQLiteStore

DECISION = {
    "is_decision": True,
    "reason": "引入新的外部契约",
    "title": "引入支付网关适配器",
    "slug": "add-payment-gateway-adapter",
    "context": "支付渠道需要独立演进。",
    "drivers": ["可扩展", "隔离故障"],
    "options": [{"name": "适配器", "pros": ["解耦"], "cons": ["多一层抽象"]}],
    "chosen_option": "适配器",
    "outcome": "渠道差异被隔离在适配器内",
    "consequences": {"good": ["新增渠道成本低"], "bad": ["调试链路变长"]},
    "confirmation": "集成测试覆盖适配器契约",
    "confidence": 0.82,
    "evidence": [{"path": "app/payments.py", "line": 1, "note": "网关入口"}],
}


class SyncScheduler:
    """Run queued generations inline so the HTTP response is deterministic."""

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


def _setup(tmp_path, decision=None):
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "payments.py").write_text("def pay():\n    pass\n", encoding="utf-8")
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "add", "app/payments.py", "README.md")
    _git(repo, "commit", "-m", "feat: add payment gateway")
    (repo / "README.md").write_text("hello world\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "docs: update readme")
    return _wire(tmp_path, repo, decision)


def _history_repo(repo):
    """Five commits: three architecture candidates plus two rule-filtered ones."""
    _git(repo, "init")
    for message, path, content in (
        ("feat: add payment gateway", "app/payments.py", "def pay():\n    pass\n"),
        ("docs: update readme", "README.md", "hello\n"),
        ("feat: add refund flow", "app/refunds.py", "def refund():\n    pass\n"),
        ("chore: bump lockfile", "package-lock.json", "{}\n"),
        ("feat: add settlement", "app/settlement.py", "def settle():\n    pass\n"),
    ):
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _git(repo, "add", path)
        _git(repo, "commit", "-m", message)


def _wire(tmp_path, repo, decision=None):
    prompts: list[str] = []

    def completer(prompt: str) -> str:
        prompts.append(prompt)
        if "代码仓变更分诊器" in prompt:
            shas = re.findall(r'"sha":\s*"([0-9a-f]+)"', prompt)
            return json.dumps(
                [
                    {
                        "sha": sha,
                        "candidate": True,
                        "reason": "涉及支付网关契约",
                        "change_type": "architecture",
                    }
                    for sha in shas
                ],
                ensure_ascii=False,
            )
        if "ADR 回测器" in prompt:
            return json.dumps(
                {
                    "verdict": "partial",
                    "confidence": 0.66,
                    "reasons": ["适配器接口仍存在", "但缺少部分渠道实现"],
                    "evidence": [{"path": "app/payments.py", "line": 1, "note": "入口仍在"}],
                    "recommendation": "补全渠道实现后重新回测",
                },
                ensure_ascii=False,
            )
        return json.dumps(decision or DECISION, ensure_ascii=False)

    store = AdrStore(tmp_path / "data" / "adr.db")
    member = SimpleNamespace(
        id="member-1", display_name="shop", registered_path=str(repo)
    )
    service = AdrService(store, lambda mid: member if mid == member.id else None, completer)

    snapshot_store = SimpleNamespace(
        get_snapshot=lambda snapshot_id: SimpleNamespace(member_id="member-1")
    )
    runtime = SimpleNamespace(store=snapshot_store, start=lambda: None, close=lambda: None)
    app = create_app(
        {
            "adr_store": store,
            "adr_service": service,
            "adr_scheduler": SyncScheduler(service),
            "snapshot_runtime": runtime,
        }
    )
    return repo, store, service, prompts, TestClient(app)


def _generate(client, source):
    response = client.post(
        "/api/adr/generations", json={"member_id": "member-1", "source": source}
    )
    assert response.status_code == 202, response.text
    generation_id = response.json()["generation"]["id"]
    return client.get(f"/api/adr/generations/{generation_id}").json()


def test_text_generation_persists_draft_and_debug_trace(tmp_path):
    _repo, _store, _service, prompts, client = _setup(tmp_path)

    with client:
        detail = _generate(
            client, {"kind": "text", "text": "我们决定用适配器隔离支付渠道"}
        )

    trace = detail["generation"]
    assert trace["status"] == "succeeded"
    assert trace["source_kind"] == "text"
    assert trace["source_payload"]["text"]["text"] == "我们决定用适配器隔离支付渠道"
    assert trace["prompt_digest"].startswith("sha256:")
    assert trace["prompt_text"]
    assert "我们决定用适配器隔离支付渠道" in trace["prompt_rendered"]
    assert "shop" in trace["prompt_rendered"]
    assert trace["raw_response"]
    assert trace["parsed"]["title"] == DECISION["title"]
    assert trace["duration_ms"] >= 0
    assert len(prompts) == 1
    assert "我们决定用适配器隔离支付渠道" in prompts[0]

    draft = detail["draft"]
    assert draft["status"] == "proposed"
    assert draft["markdown"].startswith("---\nstatus: proposed")
    assert "# 引入支付网关适配器" in draft["markdown"]
    assert "source: text:" in draft["markdown"]


def test_commit_generation_feeds_diff_and_skips_noise(tmp_path):
    _repo, _store, _service, prompts, client = _setup(tmp_path)

    with client:
        significant = _generate(client, {"kind": "commit", "ref": "HEAD~1"})["generation"]
        assert significant["status"] == "succeeded"
        assert "app/payments.py" in prompts[0]
        assert "feat: add payment gateway" in prompts[0]
        assert "shop" in prompts[0]

        noisy = _generate(client, {"kind": "commit", "ref": "HEAD"})["generation"]
        assert noisy["status"] == "skipped"
        assert "docs/tests/lockfiles" in noisy["skip_reason"]
        assert len(prompts) == 1  # the noise commit never reaches the model

        forced = client.post(
            "/api/adr/generations",
            json={
                "member_id": "member-1",
                "source": {"kind": "commit", "ref": "HEAD"},
                "force": True,
            },
        ).json()["generation"]
        assert forced["status"] == "queued"
        forced_detail = client.get(f"/api/adr/generations/{forced['id']}").json()
        assert forced_detail["generation"]["status"] == "succeeded"


def _merge_repo(tmp_path):
    """Two feature commits plus one ``--no-ff`` merge commit."""
    repo = tmp_path / "merge-repo"
    (repo / "app").mkdir(parents=True)
    (repo / "app" / "payments.py").write_text("def pay():\n    pass\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "add", "app/payments.py")
    _git(repo, "commit", "-m", "feat: add payment gateway")
    base = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    _git(repo, "checkout", "-b", "feature")
    (repo / "app" / "refunds.py").write_text("def refund():\n    pass\n", encoding="utf-8")
    _git(repo, "add", "app/refunds.py")
    _git(repo, "commit", "-m", "feat: add refund flow")
    _git(repo, "checkout", base)
    _git(repo, "merge", "--no-ff", "feature", "-m", "Merge branch 'feature'")
    total = int(subprocess.run(
        ["git", "-C", str(repo), "rev-list", "--count", "HEAD"],
        check=True, capture_output=True, text=True,
    ).stdout.strip())
    return repo, total


def test_commit_table_lists_merges_as_skipped_without_triage(tmp_path):
    repo, total = _merge_repo(tmp_path)
    _repo, _store, _service, prompts, client = _wire(tmp_path, repo)
    assert total == 3  # 2 feature commits + 1 merge

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert listing["total_all"] == total
        assert sum(listing["counts"].values()) == total
        merges = [item for item in listing["items"] if item["is_merge"]]
        assert len(merges) == 1
        merge = merges[0]
        assert merge["stage"] == "skipped"
        assert merge["candidate"] is False
        assert merge["rule_candidate"] is False
        assert merge["scanned"] is False
        assert merge["skip_reason"] == "合并提交，不生成 ADR"
        # The merge is counted as processed, so the progress bar still reaches
        # the full history instead of stalling on a row nobody can generate.
        assert listing["progress"]["total"] == total
        assert listing["progress"]["processed"] == 1
        # Selecting every pending commit must never include a merge commit.
        assert merge["sha"] not in listing["pending_shas"]
        assert listing["pending_total"] == len(listing["pending_shas"])

        scanned = client.post(
            "/api/adr/commits/scan", json={"member_id": "member-1"}
        ).json()
        assert scanned["failures"] == 0
        assert all(merge["sha"] not in prompt for prompt in prompts)
        after = next(item for item in scanned["items"] if item["sha"] == merge["sha"])
        assert after["stage"] == "skipped"

        hidden = client.get(
            "/api/adr/commits",
            params={"member_id": "member-1", "include_merges": "false"},
        ).json()
        assert hidden["total_all"] == total - 1
        assert not any(item["is_merge"] for item in hidden["items"])


def test_prompts_are_versioned_per_service_and_source_kind(tmp_path):
    _repo, _store, _service, prompts, client = _setup(tmp_path)

    with client:
        custom = "CUSTOM {{service}} PROMPT\n{{text}}\n{{schema}}"
        saved = client.put(
            "/api/adr/prompts",
            json={"member_id": "member-1", "source_kind": "text", "prompt_text": custom},
        )
        assert saved.status_code == 200
        assert saved.json()["prompt"]["version"] == 1

        detail = _generate(client, {"kind": "text", "text": "决策内容"})
        assert detail["generation"]["prompt_version"] == 1
        assert "CUSTOM shop PROMPT" in prompts[-1]
        assert "决策内容" in prompts[-1]

        listing = client.get("/api/adr/prompts", params={"member_id": "member-1"}).json()
        by_kind = {item["source_kind"]: item for item in listing["kinds"]}
        assert by_kind["text"]["prompt"]["version"] == 1
        assert by_kind["commit"]["prompt"] is None  # untouched kinds keep defaults
        assert by_kind["text"]["prompt"]["prompt_text"] == custom

        reset = client.delete(
            "/api/adr/prompts",
            params={"member_id": "member-1", "source_kind": "text"},
        )
        assert reset.status_code == 200
        assert reset.json()["kinds"][2]["prompt"] is None


def test_file_generation_supports_repo_path_and_uploaded_content(tmp_path):
    _repo, _store, _service, prompts, client = _setup(tmp_path)

    with client:
        from_repo = _generate(client, {"kind": "file", "path": "app/payments.py"})["generation"]
        assert from_repo["status"] == "succeeded"
        assert "def pay():" in prompts[-1]
        assert "app/payments.py" in prompts[-1]

        uploaded = _generate(
            client,
            {"kind": "file", "filename": "design.md", "content": "# 设计\n使用事件总线。"},
        )["generation"]
        assert uploaded["status"] == "succeeded"
        assert "使用事件总线。" in prompts[-1]


def test_history_batch_groups_commits_and_reports_progress(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        response = client.post(
            "/api/adr/history",
            json={"member_id": "member-1", "limit": 10},
        )
        assert response.status_code == 202
        batch = response.json()
        assert batch["batch_id"]
        progress = client.get(f"/api/adr/batches/{batch['batch_id']}").json()
        assert progress["counts"].get("succeeded", 0) >= 1
        assert progress["counts"].get("skipped", 0) >= 1
        assert all(item["batch_id"] == batch["batch_id"] for item in progress["generations"])
        # Batch listings are lightweight summaries; full traces stay on the
        # per-generation endpoint so polling a large batch is not a diff dump.
        assert all("source_payload" not in item for item in progress["generations"])
        assert all("prompt_rendered" not in item for item in progress["generations"])


def test_export_writes_madr_file_and_refreshes_index(tmp_path):
    repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        draft = _generate(client, {"kind": "text", "text": "导出测试"})["draft"]
        denied = client.post(f"/api/adr/drafts/{draft['id']}/export")
        assert denied.status_code == 409
        client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "rating": 4, "comment": "ok"},
        )
        exported = client.post(f"/api/adr/drafts/{draft['id']}/export").json()

        target = Path(exported["path"])
        assert target.is_file()
        assert target.parent == repo / "docs" / "adr"
        assert target.name == "0001-add-payment-gateway-adapter.md"
        content = target.read_text(encoding="utf-8")
        assert "status: accepted" in content
        index = Path(exported["index_path"]).read_text(encoding="utf-8")
        assert "* [ADR-0001](0001-add-payment-gateway-adapter.md)" in index

        again = client.post(f"/api/adr/drafts/{draft['id']}/export").json()
        assert Path(again["path"]).name == "0001-add-payment-gateway-adapter.md"
        assert client.get(f"/api/adr/drafts/{draft['id']}").json()["draft"][
            "exported_path"
        ].endswith("0001-add-payment-gateway-adapter.md")


def test_triage_and_backtest_prompts_are_editable(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        for kind, text in (
            ("triage", "TRIAGE {{commits}}"),
            ("backtest", "BACKTEST {{adr}} {{code}}"),
        ):
            saved = client.put(
                "/api/adr/prompts",
                json={"member_id": "member-1", "source_kind": kind, "prompt_text": text},
            )
            assert saved.status_code == 200, saved.text
            assert saved.json()["prompt"]["source_kind"] == kind

        listing = client.get("/api/adr/prompts", params={"member_id": "member-1"}).json()
        by_kind = {item["source_kind"]: item for item in listing["kinds"]}
        assert set(by_kind) == {"commit", "file", "text", "triage", "backtest"}
        assert by_kind["triage"]["prompt"]["prompt_text"] == "TRIAGE {{commits}}"
        assert by_kind["backtest"]["prompt"]["version"] == 1

        reset = client.delete(
            "/api/adr/prompts",
            params={"member_id": "member-1", "source_kind": "backtest"},
        )
        assert reset.status_code == 200
        assert reset.json()["kinds"][4]["prompt"] is None


def test_source_mapping_links_sources_prompts_and_latest_draft(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        _generate(client, {"kind": "text", "text": "映射测试"})
        mapping = client.get("/api/adr/mapping", params={"member_id": "member-1"}).json()

    rows = {row["source_kind"]: row for row in mapping["sources"]}
    assert set(rows) == {"commit", "file", "text"}
    assert rows["text"]["generation_count"] == 1
    assert rows["text"]["latest_draft"]["title"] == DECISION["title"]
    assert rows["text"]["prompt_origin"] == "default"
    assert rows["commit"]["latest_generation"] is None


def test_snapshot_id_resolves_the_service_for_prompt_edits(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        response = client.get(
            "/api/adr/prompts", params={"snapshot_id": "snapshot-1"}
        )
    assert response.status_code == 200
    assert response.json()["member_id"] == "member-1"


def test_commit_table_triages_noise_and_caches_results(tmp_path):
    _repo, _store, _service, prompts, client = _setup(tmp_path)

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert listing["total"] == 2
        by_subject = {item["subject"]: item for item in listing["items"]}
        docs = by_subject["docs: update readme"]
        feature = by_subject["feat: add payment gateway"]
        assert docs["candidate"] is False and docs["scanned"] is False
        assert feature["rule_candidate"] is True
        assert docs["stage"] == "skipped"
        assert feature["stage"] == "pending"
        assert listing["counts"]["pending"] == 1
        assert listing["counts"]["skipped"] == 1
        assert listing["progress"]["total"] == 2
        assert listing["progress"]["processed"] == 1
        assert listing["progress"]["percent"] == 50

        pending_only = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "stage": "pending"}
        ).json()
        assert [item["subject"] for item in pending_only["items"]] == ["feat: add payment gateway"]
        assert pending_only["counts"]["skipped"] == 1  # counts stay global

        scanned = client.post("/api/adr/commits/scan", json={"member_id": "member-1"}).json()
        assert scanned["scanned"] == 2
        by_subject = {item["subject"]: item for item in scanned["items"]}
        assert by_subject["feat: add payment gateway"]["candidate"] is True
        assert by_subject["feat: add payment gateway"]["change_type"] == "architecture"
        assert by_subject["docs: update readme"]["candidate"] is False

        calls = len(prompts)
        again = client.post("/api/adr/commits/scan", json={"member_id": "member-1"}).json()
        assert again["scanned"] == 2
        assert len(prompts) == calls  # cached triage is not re-sent to the model


def test_commit_table_pages_through_full_history(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _history_repo(repo)
    _repo, _store, _service, prompts, client = _wire(tmp_path, repo)

    def page(**params):
        return client.get(
            "/api/adr/commits", params={"member_id": "member-1", **params}
        ).json()

    with client:
        first = page(offset=0, limit=2)
        assert first["total_all"] == 5 and first["total"] == 5
        assert first["offset"] == 0 and first["limit"] == 2 and first["returned"] == 2
        assert [item["subject"] for item in first["items"]] == [
            "feat: add settlement",
            "chore: bump lockfile",
        ]
        assert first["counts"]["skipped"] == 2
        assert first["counts"]["pending"] == 3
        assert first["progress"] == {
            "total": 5,
            "processed": 2,
            "active": 0,
            "percent": 40,
        }
        assert first["has_more"] is True

        second = page(offset=2, limit=2)
        assert [item["subject"] for item in second["items"]] == [
            "feat: add refund flow",
            "docs: update readme",
        ]
        assert second["has_more"] is True
        assert {item["sha"] for item in second["items"]}.isdisjoint(
            {item["sha"] for item in first["items"]}
        )

        last = page(offset=4, limit=2)
        assert [item["subject"] for item in last["items"]] == ["feat: add payment gateway"]
        assert last["has_more"] is False

        # A stage filter narrows the page count but never the global progress.
        skipped = page(offset=0, limit=1, stage="skipped")
        assert skipped["total"] == 2 and skipped["total_all"] == 5
        assert skipped["counts"]["skipped"] == 2
        assert skipped["progress"]["total"] == 5
        assert skipped["items"][0]["skip_reason"] == "仅修改文档、测试或 lockfile"

        # AI triage only touches the requested page.
        scanned = client.post(
            "/api/adr/commits/scan",
            json={"member_id": "member-1", "offset": 2, "limit": 2, "stage": ""},
        ).json()
        assert {item["subject"] for item in scanned["items"]} == {
            "feat: add refund flow",
            "docs: update readme",
        }
        assert len(prompts) == 1  # only the rule candidate went to the model
        assert scanned["scanned"] == 2

        flags = {
            item["subject"]: item["triaged"] for item in page(offset=0, limit=5)["items"]
        }
        assert flags["feat: add refund flow"] is True
        assert flags["docs: update readme"] is True  # rule verdict persisted by scan
        assert flags["feat: add settlement"] is False
        assert flags["feat: add payment gateway"] is False


def test_commit_stage_progress_follows_generation_and_review(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    def stage_of(sha):
        result = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        return next(item for item in result["items"] if item["sha"] == sha)

    with client:
        scanned = client.post("/api/adr/commits/scan", json={"member_id": "member-1"}).json()
        feature_sha = next(
            item["sha"] for item in scanned["items"] if item["subject"] == "feat: add payment gateway"
        )

        detail = _generate(client, {"kind": "commit", "ref": feature_sha})
        item = stage_of(feature_sha)
        assert item["stage"] == "generated"
        assert item["generation_status"] == "succeeded"
        # A commit with a draft already left the pending queue, so extraction
        # progress counts it as processed even before review/export.
        progress = client.get(
            "/api/adr/commits", params={"member_id": "member-1"}
        ).json()["progress"]
        assert progress == {"total": 2, "processed": 2, "active": 0, "percent": 100}

        client.post(f"/api/adr/drafts/{detail['draft']['id']}/backtest")
        assert stage_of(feature_sha)["stage"] == "backtested"

        client.post(
            f"/api/adr/drafts/{detail['draft']['id']}/review",
            json={"action": "approve"},
        )
        assert stage_of(feature_sha)["stage"] == "approved"

        client.post(f"/api/adr/drafts/{detail['draft']['id']}/export")
        assert stage_of(feature_sha)["stage"] == "exported"

        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert listing["counts"]["exported"] == 1
        assert listing["counts"]["skipped"] == 1
        assert listing["progress"]["processed"] == 2
        assert listing["progress"]["percent"] == 100
        assert listing["progress"]["active"] == 0


def test_skipped_generation_exposes_its_reason_on_the_commit_row(tmp_path):
    reason = "单纯的功能扩展，未涉及架构层面的改变"
    _repo, _store, _service, _prompts, client = _setup(
        tmp_path, decision={"is_decision": False, "reason": reason}
    )

    with client:
        scanned = client.post("/api/adr/commits/scan", json={"member_id": "member-1"}).json()
        sha = next(
            item["sha"]
            for item in scanned["items"]
            if item["subject"] == "feat: add payment gateway"
        )
        detail = _generate(client, {"kind": "commit", "ref": sha})
        assert detail["generation"]["status"] == "skipped"
        assert detail["generation"]["stage"] == "not_a_decision"

        item = next(
            item
            for item in client.get(
                "/api/adr/commits", params={"member_id": "member-1"}
            ).json()["items"]
            if item["sha"] == sha
        )
        assert item["candidate"] is True
        assert item["scanned"] is True
        assert item["stage"] == "skipped"
        assert item["generation_status"] == "skipped"
        assert item["generation_skip_reason"] == reason


def test_batch_generation_from_selected_commits(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        scanned = client.post("/api/adr/commits/scan", json={"member_id": "member-1"}).json()
        shas = {item["subject"]: item["sha"] for item in scanned["items"]}
        response = client.post(
            "/api/adr/generations/batch",
            json={
                "member_id": "member-1",
                "commits": [shas["feat: add payment gateway"], shas["docs: update readme"]],
            },
        )
        assert response.status_code == 202
        batch = response.json()
        assert batch["total"] == 2
        assert batch["progress"]["total"] == 2
        assert batch["progress"]["skipped"] == 1
        assert batch["progress"]["queued"] == 1
        assert batch["progress"]["percent"] == 50

        progress = client.get(f"/api/adr/batches/{batch['batch_id']}").json()
        statuses = {item["source_ref"]: item["status"] for item in progress["generations"]}
        assert statuses[shas["feat: add payment gateway"]] == "succeeded"
        assert statuses[shas["docs: update readme"]] == "skipped"
        # Progress tracks how many of the selected commits finished executing.
        assert progress["progress"] == {
            "total": 2,
            "completed": 1,
            "finished": 2,
            "failed": 0,
            "skipped": 1,
            "running": 0,
            "queued": 0,
            "percent": 100,
        }


def test_output_template_is_customizable_per_service(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        default = client.get("/api/adr/template", params={"member_id": "member-1"}).json()
        assert "{{title}}" in default["default_template"]
        assert default["template"] is None

        custom = "# {{title}}\n\nSERVICE={{service}}\n\n{{context}}\n"
        saved = client.put(
            "/api/adr/template",
            json={"member_id": "member-1", "template_text": custom},
        )
        assert saved.status_code == 200
        assert saved.json()["template"]["version"] == 1

        detail = _generate(client, {"kind": "text", "text": "模板测试"})
        markdown = detail["draft"]["markdown"]
        assert markdown.startswith("# 引入支付网关适配器")
        assert "SERVICE=shop" in markdown

        reset = client.delete("/api/adr/template", params={"member_id": "member-1"})
        assert reset.status_code == 200
        assert reset.json()["reset"] is True
        assert reset.json()["default_template"] == default["default_template"]

        invalid = client.put(
            "/api/adr/template",
            json={"member_id": "member-1", "template_text": "no title placeholder"},
        )
        assert invalid.status_code == 400


def test_backtest_reports_confidence_and_reasons(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        draft = _generate(client, {"kind": "text", "text": "回测测试"})["draft"]
        result = client.post(f"/api/adr/drafts/{draft['id']}/backtest").json()["backtest"]
        assert result["status"] == "ready"
        assert result["verdict"] == "partial"
        assert result["confidence"] == 0.66
        assert result["reasons"]
        assert result["prompt_rendered"]

        detail = client.get(f"/api/adr/drafts/{draft['id']}").json()
        assert detail["backtest"]["verdict"] == "partial"
        listing = client.get("/api/adr/drafts", params={"member_id": "member-1"}).json()
        assert listing["drafts"][0]["backtest"]["confidence"] == 0.66


def test_review_records_rating_and_gates_export(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        draft = _generate(client, {"kind": "text", "text": "审批测试"})["draft"]
        blocked = client.post(f"/api/adr/drafts/{draft['id']}/export")
        assert blocked.status_code == 409

        reviewed = client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "rating": 4, "comment": "同意"},
        ).json()
        updated = reviewed["draft"]
        assert updated["status"] == "accepted"
        assert updated["review_status"] == "approved"
        assert updated["rating"] == 4
        assert "status: accepted" in updated["markdown"]

        exported = client.post(f"/api/adr/drafts/{draft['id']}/export")
        assert exported.status_code == 200

        rejected_draft = _generate(client, {"kind": "text", "text": "拒绝测试"})["draft"]
        rejected = client.post(
            f"/api/adr/drafts/{rejected_draft['id']}/review",
            json={"action": "reject", "comment": "证据不足"},
        ).json()["draft"]
        assert rejected["status"] == "rejected"
        assert rejected["review_status"] == "rejected"


def test_cli_lists_prompts_and_exports_a_draft(tmp_path):
    data_root = tmp_path / "data"
    store = AnalysisSnapshotSQLiteStore(data_root / "analysis-snapshots.db")
    scope = store.create_scope("shop")
    member = store.create_member(scope.id, "shop", str(tmp_path), str(tmp_path), member_id="member-1")
    # AnalysisSnapshotSQLiteStore opens short-lived connections.

    adr_store = AdrStore(data_root / "adr.db")
    draft = adr_store.create_draft(
        generation_id="gen-1",
        member_id=member.id,
        source_kind="text",
        source_ref="cli",
        title="CLI 导出决策",
        slug="cli-export-decision",
        markdown="# CLI 导出决策\n\n## Context and Problem Statement\n\nx\n",
        status="proposed",
        confidence=0.5,
    )
    adr_store.update_draft(
        draft["id"],
        status="accepted",
        review_status="approved",
        markdown="---\nstatus: accepted\n---\n\n# CLI 导出决策\n",
    )
    draft_id = adr_store.list_drafts(member.id)[0]["id"]
    adr_store.close()

    env = {**os.environ, "CODEEVOLUTION_DATA_DIR": str(data_root)}
    prompts = subprocess.run(
        ["python", "-m", "codeevolution.cli", "adr", "prompts", "list", "--member-id", "member-1"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )
    assert prompts.returncode == 0, prompts.stderr
    assert "commit" in prompts.stdout and "default" in prompts.stdout

    listing = subprocess.run(
        ["python", "-m", "codeevolution.cli", "adr", "list", "--member-id", "member-1"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )
    assert listing.returncode == 0, listing.stderr
    assert "CLI 导出决策" in listing.stdout

    exported = subprocess.run(
        ["python", "-m", "codeevolution.cli", "adr", "export", draft_id, "--json"],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
    )
    assert exported.returncode == 0, exported.stderr
    payload = json.loads(exported.stdout)
    assert Path(payload["path"]).is_file()
    assert Path(payload["path"]).parent == tmp_path / "docs" / "adr"


def test_edit_draft_creates_revision_and_resets_review(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        draft = _generate(client, {"kind": "text", "text": "精修测试"})["draft"]
        client.post(f"/api/adr/drafts/{draft['id']}/backtest")
        client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "rating": 5, "comment": "初版可用", "reviewer": "alice"},
        )
        detail = client.get(f"/api/adr/drafts/{draft['id']}").json()
        assert detail["draft"]["review_status"] == "approved"
        assert detail["backtest"]["status"] == "ready"

        edited_text = detail["draft"]["markdown"].replace(
            "# 引入支付网关适配器", "# 引入支付网关适配器（精修）"
        )
        response = client.put(
            f"/api/adr/drafts/{draft['id']}",
            json={"markdown": edited_text, "editor": "bob", "note": "精简措辞"},
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        updated = payload["draft"]
        assert updated["revision"] == 2
        assert updated["status"] == "proposed"
        assert updated["review_status"] == "pending"
        assert updated["rating"] is None
        assert updated["editor"] == "bob"
        assert updated["reviewer"] == ""
        assert "# 引入支付网关适配器（精修）" in updated["markdown"]
        assert "status: proposed" in updated["markdown"]
        assert payload["backtest"] is None
        assert [item["revision"] for item in payload["revisions"]] == [2, 1]
        assert "# 引入支付网关适配器（精修）" in payload["revisions"][0]["markdown"]
        assert "# 引入支付网关适配器" in payload["revisions"][1]["markdown"]

        after = client.get(f"/api/adr/drafts/{draft['id']}").json()
        assert after["backtest"] is None
        assert len(after["revisions"]) == 2

        reviewed = client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "rating": 4, "reviewer": "carol"},
        ).json()["draft"]
        exported = client.post(f"/api/adr/drafts/{draft['id']}/export").json()
        content = Path(exported["path"]).read_text(encoding="utf-8")
        assert 'reviewer: "carol"' in content
        assert "revision: 2" in content

        blocked_edit = client.put(
            f"/api/adr/drafts/{draft['id']}", json={"markdown": "# 再改一次\n"}
        )
        assert blocked_edit.status_code == 409
        blocked_review = client.post(
            f"/api/adr/drafts/{draft['id']}/review", json={"action": "reject"}
        )
        assert blocked_review.status_code == 409


def test_export_records_provenance_and_replaces_it_idempotently(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        draft = _generate(client, {"kind": "text", "text": "溯源测试"})["draft"]
        client.post(
            f"/api/adr/drafts/{draft['id']}/review",
            json={"action": "approve", "reviewer": "alice", "comment": "同意"},
        )
        exported = client.post(f"/api/adr/drafts/{draft['id']}/export").json()
        target = Path(exported["path"])
        assert target.read_bytes().startswith(b"\xef\xbb\xbf")  # Windows-friendly BOM
        content = target.read_text(encoding="utf-8-sig")
        assert content.startswith("---\n")
        assert "provenance:" in content
        assert 'draft_id: "' + draft["id"] + '"' in content
        assert 'reviewer: "alice"' in content
        assert 'source: "text:' in content
        assert 'prompt_digest: "sha256:' in content
        assert "app/payments.py" in content
        assert "status: accepted" in content
        assert content.count("provenance:") == 1

        client.post(f"/api/adr/drafts/{draft['id']}/export")
        assert target.read_bytes().count(b"\xef\xbb\xbf") == 1
        again = target.read_text(encoding="utf-8-sig")
        assert again.count("provenance:") == 1
        assert again.count("status: accepted") == 1
        assert again.count("exported_at:") == 1
        assert "app/payments.py" in again


def test_generation_listing_and_mapping_are_not_capped_at_200(tmp_path):
    """A member with more than 200 generations pages through all of them.

    The store used to clip every listing to the newest 200 rows, so both the
    list endpoint and the source mapping under-reported older generations.
    """
    _repo, store, _service, _prompts, client = _setup(tmp_path)
    for index in range(230):
        store.create_generation(
            member_id="member-1",
            source_kind="text",
            source_ref=f"decision-{index:03d}",
            source_payload={"text": {"text": f"decision {index}"}},
            source_digest=f"sha256:{index:064x}",
            model="stub",
            status="succeeded",
        )

    with client:
        first = client.get(
            "/api/adr/generations", params={"member_id": "member-1", "limit": 500}
        ).json()
        assert len(first["generations"]) == 230

        tail = client.get(
            "/api/adr/generations",
            params={"member_id": "member-1", "limit": 50, "offset": 200},
        ).json()
        assert len(tail["generations"]) == 30
        assert not {item["id"] for item in tail["generations"]} & {
            item["id"] for item in first["generations"][:200]
        }

        mapping = client.get(
            "/api/adr/mapping", params={"member_id": "member-1"}
        ).json()
        text_row = next(row for row in mapping["sources"] if row["source_kind"] == "text")
        assert text_row["generation_count"] == 230
        assert text_row["latest_generation"] is not None


def test_list_limit_defaults_to_5000_and_is_configurable(monkeypatch, tmp_path):
    from codeevolution.adr.store import DEFAULT_MAX_LIST_LIMIT, max_list_limit

    for name in ("CODEEVOLUTION_ADR_LIST_LIMIT", "CODEHISTORY_ADR_LIST_LIMIT"):
        monkeypatch.delenv(name, raising=False)
    assert DEFAULT_MAX_LIST_LIMIT == 5000
    assert max_list_limit() == 5000

    monkeypatch.setenv("CODEEVOLUTION_ADR_LIST_LIMIT", "not-a-number")
    assert max_list_limit() == 5000

    monkeypatch.setenv("CODEEVOLUTION_ADR_LIST_LIMIT", "3")
    assert max_list_limit() == 3

    # The legacy env name keeps working after the project rename.
    monkeypatch.delenv("CODEEVOLUTION_ADR_LIST_LIMIT")
    monkeypatch.setenv("CODEHISTORY_ADR_LIST_LIMIT", "2")
    assert max_list_limit() == 2

    store = AdrStore(tmp_path / "limit.db")
    for index in range(4):
        store.create_generation(
            member_id="member-limit",
            source_kind="text",
            source_ref=f"source-{index}",
            source_payload={"text": {"text": str(index)}},
            source_digest=f"sha256:{index:064x}",
            status="succeeded",
        )
    assert len(store.list_generations(member_id="member-limit", limit=10)) == 2
    monkeypatch.delenv("CODEHISTORY_ADR_LIST_LIMIT")
    assert len(store.list_generations(member_id="member-limit", limit=10)) == 4


def test_pending_selection_excludes_generated_and_batch_progress_counts_skipped(tmp_path):
    """Pending shas drive "select all"; batch progress counts skipped as finished."""
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert listing["pending_total"] == 1
        assert len(listing["pending_shas"]) == 1
        feature_sha = listing["pending_shas"][0]

        _generate(client, {"kind": "commit", "ref": feature_sha})
        after = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert after["pending_total"] == 0
        assert after["pending_shas"] == []
        assert feature_sha not in after["pending_shas"]

        docs_sha = next(
            item["sha"] for item in after["items"] if item["subject"].startswith("docs:")
        )
        batch = client.post(
            "/api/adr/generations/batch",
            json={"member_id": "member-1", "commits": [docs_sha]},
        ).json()
        progress = client.get(f"/api/adr/batches/{batch['batch_id']}").json()["progress"]
        assert progress["total"] == 1
        assert progress["completed"] == 0
        assert progress["skipped"] == 1
        # "finished" is every terminal row and matches the percentage.
        assert progress["finished"] == 1
        assert progress["percent"] == 100


def test_select_all_pending_returns_the_complete_list(tmp_path, monkeypatch):
    """Select-all must not be capped at one batch (it used to stop at 500).

    The listing hands the UI ``pending_shas`` for the whole filtered history;
    the commit table already refuses ranges above MAX_INDEXED_COMMITS, so the
    list only needs the same ceiling, not a smaller per-batch one.
    """
    from codeevolution.adr import service as adr_service

    repo, _store, service, _prompts, _client = _setup(tmp_path)
    commits = [
        {
            "sha": f"{index:040x}",
            "subject": f"feat: change {index}",
            "author": "dev",
            "committed_at": "2026-01-01T00:00:00+00:00",
            "files": ["app/payments.py"],
            "significant": True,
            "is_merge": False,
        }
        for index in range(600)
    ]
    monkeypatch.setattr(adr_service.git_source, "count_commits", lambda *a, **k: len(commits))
    monkeypatch.setattr(adr_service.git_source, "list_commits", lambda *a, **k: list(commits))
    monkeypatch.setattr(adr_service.git_source, "head_commit", lambda *a, **k: "head-600")
    member = SimpleNamespace(id="member-1", display_name="shop", registered_path=str(repo))

    listing = service.list_commits(member)
    assert listing["total_all"] == 600
    assert listing["pending_total"] == 600
    assert len(listing["pending_shas"]) == 600
    assert listing["pending_truncated"] is False


def test_batch_generation_queues_every_selected_commit(tmp_path, monkeypatch):
    """The batch endpoint accepts more than one page and de-duplicates shas."""
    _repo, _store, service, _prompts, client = _setup(tmp_path)
    created = []

    def fake_create(member, source, *, force=False, batch_id=""):
        created.append(source["ref"])
        return {
            "id": f"generation-{len(created)}",
            "batch_id": batch_id,
            "source_kind": "commit",
            "source_ref": source["ref"],
            "status": "queued",
            "model": "stub",
            "prompt_version": 0,
        }

    monkeypatch.setattr(service, "create_generation", fake_create)
    commits = [f"{index:040x}" for index in range(600)]
    with client:
        response = client.post(
            "/api/adr/generations/batch",
            json={"member_id": "member-1", "commits": commits + [commits[0]]},
        )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["total"] == 600
    assert len(body["generations"]) == 600
    assert len(created) == 600
    assert body["generations"][0]["batch_id"] == body["batch_id"]
    # Batch payloads are summaries: the commit diff and prompt are not repeated
    # for every row of a full-history batch.
    assert "source_payload" not in body["generations"][0]
    assert "prompt_rendered" not in body["generations"][0]


def test_commit_table_filters_and_date_order(tmp_path):
    """Candidate / skip-reason filters and asc/desc ordering are server-side."""
    repo, total = _merge_repo(tmp_path)
    _repo, _store, _service, _prompts, client = _wire(tmp_path, repo)

    with client:
        desc = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        asc = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "order": "asc"}
        ).json()
        assert [item["sha"] for item in asc["items"]] == list(
            reversed([item["sha"] for item in desc["items"]])
        )
        # The merge is the newest commit, so it flips ends with the order.
        assert desc["items"][0]["is_merge"]
        assert asc["items"][-1]["is_merge"]
        assert not asc["items"][0]["is_merge"]

        merges = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "reason": "merge"}
        ).json()
        assert merges["total"] == 1
        assert merges["items"][0]["is_merge"]
        assert merges["total_all"] == total

        rules = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "candidate": "rule"}
        ).json()
        assert rules["total"] == 2
        assert all(item["candidate"] and not item["scanned"] for item in rules["items"])

        skipped = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "candidate": "skipped"}
        ).json()
        assert skipped["total"] == 1
        assert skipped["items"][0]["skip_category"] == "merge"

        # Ordering applies to the whole filtered list, not just one page.
        tail = client.get(
            "/api/adr/commits",
            params={"member_id": "member-1", "order": "asc", "limit": 1, "offset": 2},
        ).json()
        assert tail["total"] == total
        assert tail["items"][0]["is_merge"]

        invalid = client.get(
            "/api/adr/commits", params={"member_id": "member-1", "reason": "nope"}
        )
        assert invalid.status_code == 400


def test_model_error_payload_fails_instead_of_skipping(tmp_path):
    """A provider error returned as JSON must be a retryable failure, not a skip."""
    _repo, _store, _service, _prompts, client = _setup(
        tmp_path,
        decision={"error": {"message": "429 rate limited", "type": "rate_limit_error"}},
    )

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        sha = next(
            item["sha"]
            for item in listing["items"]
            if item["subject"] == "feat: add payment gateway"
        )
        detail = _generate(client, {"kind": "commit", "ref": sha})["generation"]
        assert detail["status"] == "failed"
        assert detail["stage"] == "invalid_response"
        assert "429 rate limited" in detail["error_message"]

        after = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        row = next(item for item in after["items"] if item["sha"] == sha)
        assert row["stage"] == "failed"
        assert row["generation_status"] == "failed"
        assert row["candidate"] is True
        # Failed work stays retryable instead of disappearing from the queue.
        assert sha in after["pending_shas"]
        assert after["counts"]["failed"] == 1
        assert after["counts"]["skipped"] == 1  # only the docs-only commit

        retry = client.post(
            "/api/adr/generations",
            json={"member_id": "member-1", "source": {"kind": "commit", "ref": sha}},
        )
        assert retry.status_code == 202


def test_rejected_rule_skip_becomes_candidate_and_generates(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(tmp_path)

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        docs = next(
            item for item in listing["items"] if item["subject"].startswith("docs:")
        )
        assert docs["stage"] == "skipped"
        assert docs["candidate"] is False

        rejected = client.post(
            f"/api/adr/commits/{docs['sha']}/override",
            json={"member_id": "member-1", "reason": "文档里包含契约说明"},
        ).json()["item"]
        assert rejected["candidate"] is True
        assert rejected["overridden"] is True
        assert rejected["stage"] == "pending"
        assert "人工驳回跳过" in rejected["skip_reason"]

        after = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert docs["sha"] in after["pending_shas"]
        # The override also forces generation past the docs/tests/lockfile rule.
        detail = _generate(client, {"kind": "commit", "ref": docs["sha"]})["generation"]
        assert detail["status"] == "succeeded"

        restored = client.post(
            f"/api/adr/commits/{docs['sha']}/override",
            json={"member_id": "member-1", "action": "skip"},
        ).json()["item"]
        assert restored["overridden"] is False
        assert restored["stage"] == "generated"


def test_rejected_model_skip_returns_to_pending(tmp_path):
    _repo, _store, _service, _prompts, client = _setup(
        tmp_path, decision={"is_decision": False, "reason": "只是内部重构"}
    )

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        sha = next(
            item["sha"]
            for item in listing["items"]
            if item["subject"] == "feat: add payment gateway"
        )
        detail = _generate(client, {"kind": "commit", "ref": sha})["generation"]
        assert detail["status"] == "skipped"

        row = next(
            item
            for item in client.get(
                "/api/adr/commits", params={"member_id": "member-1"}
            ).json()["items"]
            if item["sha"] == sha
        )
        assert row["stage"] == "skipped"

        rejected = client.post(
            f"/api/adr/commits/{sha}/override", json={"member_id": "member-1"}
        ).json()["item"]
        assert rejected["overridden"] is True
        assert rejected["stage"] == "pending"
        after = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        assert sha in after["pending_shas"]


def test_merge_commit_cannot_be_rejected(tmp_path):
    repo, _total = _merge_repo(tmp_path)
    _repo, _store, _service, _prompts, client = _wire(tmp_path, repo)

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        merge = next(item for item in listing["items"] if item["is_merge"])
        response = client.post(
            f"/api/adr/commits/{merge['sha']}/override",
            json={"member_id": "member-1"},
        )
        assert response.status_code == 400


def test_rejected_model_skip_does_not_fall_back_to_skipped(tmp_path):
    """After a human rejects the skip, a model refusal must stay retryable."""
    _repo, _store, _service, prompts, client = _setup(
        tmp_path, decision={"is_decision": False, "reason": "只是内部重构"}
    )

    with client:
        listing = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        sha = next(
            item["sha"]
            for item in listing["items"]
            if item["subject"] == "feat: add payment gateway"
        )
        assert _generate(client, {"kind": "commit", "ref": sha})["generation"]["status"] == "skipped"

        client.post(f"/api/adr/commits/{sha}/override", json={"member_id": "member-1"})
        detail = _generate(client, {"kind": "commit", "ref": sha})["generation"]
        assert detail["status"] == "failed"
        assert detail["stage"] == "override_refused"
        assert "人工驳回后模型仍判定非决策" in detail["error_message"]
        # The generation prompt tells the model a human overruled the skip.
        assert "人工复核" in prompts[-1]

        after = client.get("/api/adr/commits", params={"member_id": "member-1"}).json()
        row = next(item for item in after["items"] if item["sha"] == sha)
        assert row["stage"] == "failed"
        assert row["generation_error"]
        assert sha in after["pending_shas"]


def test_generation_listing_filters_live_statuses(tmp_path):
    """Re-entering the workbench asks only for the rows that are still live."""
    _repo, store, _service, _prompts, client = _setup(tmp_path)
    queued = store.create_generation(
        member_id="member-1",
        source_kind="text",
        source_ref="排队中",
        source_payload={"text": {"text": "排队中"}},
        source_digest="sha256:q",
        status="queued",
    )
    running = store.create_generation(
        member_id="member-1",
        source_kind="file",
        source_ref="app/payments.py",
        source_payload={"file": {"filename": "app/payments.py"}},
        source_digest="sha256:r",
        status="running",
    )
    finished = store.create_generation(
        member_id="member-1",
        source_kind="text",
        source_ref="已完成",
        source_payload={"text": {"text": "已完成"}},
        source_digest="sha256:f",
        status="succeeded",
    )

    with client:
        response = client.get(
            "/api/adr/generations",
            params={"snapshot_id": "snapshot-1", "status": "queued,running"},
        )
        assert response.status_code == 200, response.text
        ids = {item["id"] for item in response.json()["generations"]}
        assert ids == {queued["id"], running["id"]}
        assert finished["id"] not in ids

        # Unknown statuses match nothing instead of widening the result.
        empty = client.get(
            "/api/adr/generations",
            params={"member_id": "member-1", "status": "nope"},
        ).json()
        assert empty["generations"] == []

        # Without the filter every row is still listed (old behaviour).
        everything = client.get(
            "/api/adr/generations", params={"member_id": "member-1"}
        ).json()
        assert {item["id"] for item in everything["generations"]} == {
            queued["id"], running["id"], finished["id"],
        }
