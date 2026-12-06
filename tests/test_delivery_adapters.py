import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from codeevolution import api, cli
from codeevolution.api import (
    ChatRequest,
    _request_dependencies,
    app,
    ask_repository,
    create_app,
    get_knowledge_report,
    list_assistant_audit_logs,
)
from codeevolution.application.knowledge_service import KnowledgeService
from codeevolution.domain.knowledge import ApiContract, ApiEndpoint
from codeevolution.knowledge import KnowledgeExtractor


def test_chat_and_audit_routes_use_injected_services():
    class ChatStub:
        def ask(self, repo, question):
            return {"answer": question, "repo": repo}

    class AuditStub:
        def list(self, repo, limit):
            return [{"repository": repo, "limit": limit}]

    dependencies = {"chat_service": ChatStub(), "audit_store": AuditStub()}
    token = _request_dependencies.set(dependencies)
    try:
        assert ask_repository(ChatRequest(repo="mall", question="调用链")) == {
            "answer": "调用链",
            "repo": "mall",
        }
        assert list_assistant_audit_logs("mall", 10) == {
            "logs": [{"repository": "mall", "limit": 10}]
        }
    finally:
        _request_dependencies.reset(token)


def test_create_app_preserves_routes_and_injects_configuration():
    isolated = create_app({"cors_origins": ["https://example.test"]})
    assert isolated is not app
    assert isolated.state.dependencies["cors_origins"] == ["https://example.test"]
    assert isolated.openapi()["paths"] == app.openapi()["paths"]


def test_knowledge_route_uses_injected_service_without_closing_it():
    class FakeKnowledgeService:
        def __init__(self):
            self.closed = False

        def report(self, include_llm=False):
            return {"include_llm": include_llm, "api_contract": {"endpoint_count": 2}}

        def close(self):
            self.closed = True

    service = FakeKnowledgeService()
    isolated = create_app({"knowledge_service": service})
    token = _request_dependencies.set(isolated.state.dependencies)
    try:
        assert get_knowledge_report(repo="demo", include_llm=True) == {
            "include_llm": True,
            "api_contract": {"endpoint_count": 2},
        }
        assert service.closed is False
    finally:
        _request_dependencies.reset(token)


def test_knowledge_api_returns_all_endpoints_in_report():
    endpoints = [
        ApiEndpoint(
            method="GET",
            path=f"/items/{index}",
            handler_name=f"handlers::get_item_{index}",
            file_path="handlers.py",
            line=index + 1,
        )
        for index in range(101)
    ]
    extractor = KnowledgeExtractor.__new__(KnowledgeExtractor)
    extractor.extract_adr_records = lambda: {"version": "adr/v1", "available": False}
    extractor.extract_api_contract = lambda: ApiContract(
        endpoints=endpoints,
        resource_groups={"items": endpoints},
    )
    extractor.extract_module_topology = lambda: SimpleNamespace(
        modules=[], coupling_score=0, dependency_graph={}
    )
    extractor.extract_core_entities = lambda _top_n: []
    extractor.extract_layer_violations = lambda: []
    extractor.extract_config_consumption = lambda: []
    extractor.extract_external_dependencies = lambda: []
    extractor.extract_interface_contract = lambda: []
    extractor.extract_authorization_model = lambda: []
    extractor.extract_heat_map = lambda: []
    extractor.extract_frontend_pages = lambda: []
    extractor._term_facts = SimpleNamespace(extract=lambda: {})

    client = TestClient(create_app({"knowledge_service": KnowledgeService(extractor)}))
    response = client.get("/api/knowledge")

    assert response.status_code == 200
    contract = response.json()["api_contract"]
    assert contract["endpoint_count"] == 101
    assert len(contract["endpoints"]) == 101
    assert contract["endpoints"][-1]["path"] == "/items/100"
    assert len(contract["resource_groups"]["items"]) == 101


def test_knowledge_route_can_request_complete_api_contract():
    class SnapshotQueries:
        def api_contract(self, snapshot_id):
            assert snapshot_id == "frozen-1"
            return {"endpoint_count": 2, "endpoints": [{"path": "/one"}, {"path": "/two"}]}

    class SnapshotStore:
        def get_llm_knowledge_job(self, snapshot_id):
            assert snapshot_id == "frozen-1"
            return None

    class Runtime:
        snapshot_queries = SnapshotQueries()
        store = SnapshotStore()

    isolated = create_app({"snapshot_runtime": Runtime()})
    token = _request_dependencies.set(isolated.state.dependencies)
    try:
        assert get_knowledge_report(
            snapshot_id="frozen-1", section="api", complete=True
        ) == {
            "api_contract": {
                "endpoint_count": 2,
                "endpoints": [{"path": "/one"}, {"path": "/two"}],
            }
        }
    finally:
        _request_dependencies.reset(token)


def test_cli_exports_one_contract_file_per_endpoint_without_source(monkeypatch, tmp_path):
    class Queries:
        def api_contract(self, snapshot_id):
            assert snapshot_id == "frozen-1"
            return {
                "endpoint_count": 2,
                "endpoints": [
                    {
                        "method": "GET",
                        "path": "/orders/{id}",
                        "request_headers": [{"name": "Authorization"}],
                        "request_body": None,
                        "path_params": [{"name": "id"}],
                        "query_params": [],
                        "response_body": {"type": "Order"},
                        "call_chain": [
                            {"id": "root", "name": "get", "source": "secret"},
                            {"id": "child", "name": "load", "aggregate_explanation": {"summary": "secret"}},
                        ],
                    },
                    {"method": "POST", "path": "/orders", "call_chain": []},
                ],
            }

    class Runtime:
        snapshot_queries = Queries()

        def __init__(self, _root):
            pass

        def close(self):
            pass

    output_dir = tmp_path / "contracts"
    monkeypatch.setattr(cli, "SnapshotRuntime", Runtime)
    monkeypatch.setattr(cli, "analysis_data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "codeevolution",
            "api-contract",
            "--snapshot-id",
            "frozen-1",
            "--format",
            "json",
            "--output-dir",
            str(output_dir),
        ],
    )

    cli.main()

    files = sorted(output_dir.glob("*.json"))
    assert len(files) == 2
    first = json.loads(files[0].read_text())
    assert set(first) == {
        "url", "method", "request_headers", "request_body", "path_params",
        "query_params", "response_body", "call_chain", "main_node_explanation",
    }
    assert "source" not in json.dumps(first, ensure_ascii=False)
    assert "aggregate_explanation" not in json.dumps(first["call_chain"], ensure_ascii=False)


def test_cli_exports_one_json_file_per_term_with_evidence(monkeypatch, tmp_path):
    terms = [
        {
            "id": "term-order",
            "canonical_name": "Order",
            "normalized_name": "order",
            "term_type": "entity",
            "bounded_context": "orders",
            "definition": "A purchase order.",
            "confidence_score": 0.95,
            "confidence_band": "high",
            "status": "accepted",
            "source": "rule",
            "risk_flags": [],
            "aliases": ["PurchaseOrder"],
        },
        {
            "id": "term-create-order",
            "canonical_name": "CreateOrder",
            "normalized_name": "createorder",
            "term_type": "action",
            "bounded_context": "orders",
            "definition": "Create an order.",
            "confidence_score": 0.9,
            "confidence_band": "high",
            "status": "accepted",
            "source": "rule",
            "risk_flags": [],
            "aliases": [],
        },
    ]

    class Service:
        def list(self, **query):
            assert query == {"snapshot_id": "frozen-1", "limit": 100, "offset": 0}
            return {"terms": terms, "total": len(terms), "limit": 100, "offset": 0}

        def evidence(self, snapshot_id, term_id):
            assert snapshot_id == "frozen-1"
            return [{
                "evidence_type": "entity_anchor",
                "evidence_value": term_id,
                "weight": 1.0,
                "source_location": {"file": "orders.py", "line": 12},
                "node_id": "node-order",
                "rule_id": "entity-anchor",
            }]

    class Resource:
        def close(self):
            pass

    monkeypatch.setattr(cli, "_terms_local_context", lambda: (Resource(), Resource(), Service()))
    output_dir = tmp_path / "terms"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "codeevolution",
            "terms",
            "export",
            "--snapshot-id",
            "frozen-1",
            "--format",
            "json",
            "--output-dir",
            str(output_dir),
        ],
    )

    cli.main()

    files = sorted(output_dir.glob("*.json"))
    assert len(files) == 2
    first = json.loads(files[0].read_text())
    assert first["canonical_name"] == "Order"
    assert first["snapshot_id"] == "frozen-1"
    assert first["evidence"][0]["source_location"] == {"file": "orders.py", "line": 12}


def test_cli_exports_terms_as_markdown(monkeypatch, tmp_path):
    class Service:
        def list(self, **_query):
            return {"terms": [{
                "id": "term-order", "canonical_name": "Order", "term_type": "entity",
                "definition": "A purchase order.", "aliases": [], "risk_flags": [],
            }]}

        def evidence(self, _snapshot_id, _term_id):
            return []

    class Resource:
        def close(self):
            pass

    monkeypatch.setattr(cli, "_terms_local_context", lambda: (Resource(), Resource(), Service()))
    output_dir = tmp_path / "terms"
    monkeypatch.setattr(
        sys,
        "argv",
        ["codeevolution", "terms", "export", "--snapshot-id", "frozen-1", "--output-dir", str(output_dir)],
    )

    cli.main()

    content = next(output_dir.glob("*.md")).read_text()
    assert "# Order" in content
    assert "## Evidence" in content
    assert "_No evidence recorded._" in content


def test_unregister_route_removes_registration_and_closes_cached_store(monkeypatch):
    removed = []

    class FakeStore:
        closed = False

        def close(self):
            self.closed = True

    store = FakeStore()
    api._stores["orders"] = store
    monkeypatch.setattr(api, "get_repo", lambda name: {"name": name})
    monkeypatch.setattr(api, "unregister_repo", removed.append)
    try:
        assert api.api_unregister_repo("orders") == {
            "ok": True,
            "name": "orders",
            "deleted_data": False,
        }
        assert removed == ["orders"]
        assert store.closed is True
        assert "orders" not in api._stores
    finally:
        api._stores.pop("orders", None)


def test_cli_dispatches_through_parser_handler(monkeypatch):
    called = []
    monkeypatch.setattr(cli, "cmd_repos", lambda args: called.append(args.command))
    monkeypatch.setattr(sys, "argv", ["codeevolution", "repos"])
    cli.main()
    assert called == ["repos"]


def test_cli_without_command_keeps_exit_contract(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["codeevolution"])
    with pytest.raises(SystemExit) as raised:
        cli.main()
    assert raised.value.code == 1
    assert "usage: codeevolution" in capsys.readouterr().out


def test_interface_contract_export_returns_one_document_per_entry():
    class Queries:
        def interface_contract_export(self, snapshot_id, explanation_store=None):
            assert snapshot_id == "repo-snapshot"
            return [{
                "name": "Client",
                "kind": "class",
                "qualified_name": "Client",
                "module": "pkg.client",
                "file_path": "pkg/client.py",
                "line": 3,
                "signature": "class Client",
                "docstring": "A client.",
                "public_surface": "declared",
                "declared_by": "pkg/__init__.py",
                "member_count": 2,
                "caller_count": 0,
                "internal_callers": [],
                "calls": [{"name": "connect", "file": "pkg/client.py", "line": 9, "call_line": 20}],
            }]

    app = create_app({"snapshot_query_service": Queries()})
    with TestClient(app) as client:
        response = client.get(
            "/api/interface-contract/export",
            params={"repository_snapshot_id": "repo-snapshot", "format": "markdown"},
        )

    assert response.status_code == 200
    payload = response.json()
    assert payload["entry_count"] == 1
    document = payload["documents"][0]
    assert document["filename"].endswith(".md")
    assert document["content"].startswith("# Client (class)")
    assert "## Public Surface" in document["content"]
    assert "declared export" in document["content"]
    assert "## Business Description" in document["content"]
    assert "## Business Rules" in document["content"]


def test_rule_map_route_projects_interface_rules(monkeypatch):
    class Queries:
        def api_contract(self, snapshot_id):
            return {"endpoints": [{
                "method": "GET", "path": "/order/list", "handler": "OrderController.list",
                "file": "OrderController.java", "line": 10,
            }]}

    class Store:
        def list_snapshots_for_repository_snapshot(self, snapshot_id, key):
            return [SimpleNamespace(id="explanation", entry_node_key="node")]

        def get_node(self, snapshot_id, node_key):
            return SimpleNamespace(
                aggregate_explanation={"business_rules": [{"rule": "订单金额必须大于 0"}]},
                local_explanation={},
            )

    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: Queries())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: Store())

    payload = api.get_rule_map("snap-1")

    assert payload["summary"]["rule_count"] == 1
    assert payload["groups"][0]["group_key"] == "order"
    assert payload["groups"][0]["rules"][0]["text"] == "订单金额必须大于 0"


def test_interface_contract_entry_exposes_explanation_description_and_rules(monkeypatch):
    class Queries:
        def interface_contract_export(self, snapshot_id, explanation_store=None):
            assert snapshot_id == "snap-1"
            return [{
                "name": "Client", "qualified_name": "Client", "kind": "class",
                "feature_explanation": "Client is a public class.",
                "business_description": "客户端门面",
                "business_rules": [{"text": "调用前必须配置地址", "rule_type": "validation",
                                    "evidence": {"lines": [9]}}],
                "explanation_status": "explained",
            }]

    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: Queries())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: object())

    payload = api.get_interface_contract_entry("snap-1", "Client")

    assert payload["entry"]["business_description"] == "客户端门面"
    assert payload["entry"]["business_rules"][0]["text"] == "调用前必须配置地址"
    assert payload["entry"]["feature_explanation"] == "Client is a public class."


def test_explain_interface_entry_route_returns_generated_sections(monkeypatch):
    from codeevolution.application import interface_explanation_service as service_module

    monkeypatch.setattr(
        service_module.InterfaceExplanationService,
        "explain",
        lambda self, snapshot_id, qualified_name: {
            "feature_explanation": "Client is a public class.",
            "business_description": "客户端门面",
            "business_rules": [{"text": "调用前必须配置地址", "rule_type": "validation"}],
            "explanation_status": "explained",
        },
    )
    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: object())
    monkeypatch.setattr(api, "get_snapshot_runtime", lambda: SimpleNamespace(store=object()))

    payload = api.explain_interface_entry(
        api.InterfaceExplanationRequest(
            repository_snapshot_id="snap-1", qualified_name="Client"
        )
    )

    assert payload["entry"]["qualified_name"] == "Client"
    assert payload["entry"]["business_description"] == "客户端门面"
    assert payload["entry"]["business_rules"][0]["text"] == "调用前必须配置地址"


def test_rule_map_conflict_review_route_persists_status(monkeypatch):
    class Store:
        def set_status(self, snapshot_id, conflict_id, status, note=""):
            return {"snapshot_id": snapshot_id, "conflict_id": conflict_id,
                    "status": status, "note": note}

    monkeypatch.setattr(api, "get_rule_map_review_store", lambda: Store())

    payload = api.update_rule_map_conflict(
        "conflict-1",
        api.RuleConflictStatusRequest(
            repository_snapshot_id="snap-1", status="resolved", note="checked"
        ),
    )

    assert payload == {
        "snapshot_id": "snap-1",
        "conflict_id": "conflict-1",
        "status": "resolved",
        "note": "checked",
    }


def test_rule_map_save_route_persists_payload(monkeypatch):
    from codeevolution.application import rule_map_service

    class Store:
        def save_map(self, snapshot_id, payload):
            assert snapshot_id == "snap-1"
            assert payload["digest"] == "digest-1"
            return {"digest": "digest-1", "saved_at": "now", "atom_count": 2}

    monkeypatch.setattr(api, "get_rule_map_review_store", lambda: Store())
    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: object())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: object())
    monkeypatch.setattr(
        rule_map_service.RuleMapService, "build",
        lambda self, snapshot_id: {"digest": "digest-1", "summary": {"rule_count": 2}},
    )

    payload = api.save_rule_map_snapshot(api.RuleMapSaveRequest(repository_snapshot_id="snap-1"))

    assert payload["digest"] == "digest-1"
    assert payload["atom_count"] == 2
    assert payload["summary"] == {"rule_count": 2}


def test_rule_map_merge_route_returns_suggestion(monkeypatch):
    from codeevolution.application import rule_map_service

    monkeypatch.setattr(api, "get_rule_map_review_store", lambda: object())
    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: object())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: object())
    monkeypatch.setattr(
        rule_map_service.RuleMapService, "merge_candidate",
        lambda self, snapshot_id, candidate_id: {
            "candidate_id": candidate_id, "merged_text": "merged", "source_atom_ids": ["a", "b"],
        },
    )

    payload = api.merge_rule_map_candidate(
        "candidate-1", api.RuleMapSaveRequest(repository_snapshot_id="snap-1")
    )

    assert payload["merged_text"] == "merged"
    assert payload["source_atom_ids"] == ["a", "b"]


def test_rule_map_service_synthesis_route(monkeypatch):
    from codeevolution.application import rule_map_service

    monkeypatch.setattr(api, "get_rule_map_review_store", lambda: object())
    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: object())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: object())
    monkeypatch.setattr(
        rule_map_service.RuleMapService, "synthesize_service",
        lambda self, snapshot_id, surface="all": {
            "snapshot_id": snapshot_id, "surface": surface,
            "service_rules": [{"statement": "所有接口必须校验租户"}],
        },
    )

    payload = api.synthesize_rule_map_service(
        api.RuleMapSaveRequest(repository_snapshot_id="snap-1"), "all"
    )

    assert payload["service_rules"][0]["statement"] == "所有接口必须校验租户"


def test_cross_service_rule_route(monkeypatch):
    from codeevolution.application import cross_service_rule_service

    monkeypatch.setattr(api, "get_snapshot_query_service", lambda: object())
    monkeypatch.setattr(api, "get_explanation_snapshot_store", lambda: object())
    monkeypatch.setattr(api, "get_rule_map_review_store", lambda: object())
    monkeypatch.setattr(api, "get_graph_artifact_service", lambda: object())
    monkeypatch.setattr(
        cross_service_rule_service.CrossServiceRuleService, "build",
        lambda self, view_id: {
            "view_id": view_id,
            "summary": {"edges": 1},
            "edges": [{"edge_id": "e1", "rules": [{"kind": "obligation"}]}],
        },
    )

    payload = api.get_cross_service_rule_map("view-1")

    assert payload["view_id"] == "view-1"
    assert payload["summary"]["edges"] == 1


def test_interface_policy_routes_expose_and_save_the_declaration(tmp_path, monkeypatch):
    from codeevolution.analysis.knowledge import interface_policy

    monkeypatch.setattr(
        api, "_layers_repo_root", lambda snapshot_id: tmp_path
    )
    monkeypatch.setattr(
        api, "_interface_policy_preview",
        lambda snapshot_id, policy: {"entry_count": 3, "file_count": 2, "entries": [], "truncated": False},
    )
    monkeypatch.setattr(
        api,
        "get_snapshot_store",
        lambda: SimpleNamespace(get_snapshot=lambda _id: SimpleNamespace(facts={})),
    )

    with TestClient(create_app({"snapshot_query_service": object()})) as client:
        read = client.get("/api/repository-snapshots/snap-1/interface-policy")
        defaults = client.get("/api/repository-snapshots/snap-1/interface-policy/defaults")

        assert read.status_code == 200
        body = read.json()
        assert body["exists"] is False
        assert body["config_path"].endswith(".codeevolution/interface.json")
        assert "excluded_segments" in body["policy"]

        assert defaults.status_code == 200
        assert "toString" in defaults.json()["policy"]["object_methods"]

        draft = dict(body["policy"])
        draft["excluded_segments"] = [*draft["excluded_segments"], "vendor"]
        saved = client.put(
            "/api/repository-snapshots/snap-1/interface-policy",
            json={"policy": draft, "preview": False},
        )
        assert saved.status_code == 200
        assert saved.json()["saved"] is True
        assert saved.json()["preview"]["entry_count"] == 3
        assert (tmp_path / ".codeevolution" / "interface.json").is_file()

        # Invalid declarations are rejected instead of silently accepted.
        rejected = client.put(
            "/api/repository-snapshots/snap-1/interface-policy",
            json={"policy": {"excluded_segments": {"bad": 1}}, "preview": True},
        )
        assert rejected.status_code == 400
