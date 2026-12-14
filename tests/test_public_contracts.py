"""Characterization tests for public delivery and import contracts."""

import dataclasses
import inspect
import json
import subprocess
import sys

from codeevolution import codegraph_reader, cross_repo, knowledge, mcp_server, p2_advanced
from codeevolution.api import app


def test_legacy_dto_contracts_are_stable():
    expected = {
        codegraph_reader.FunctionDef: [
            "node_id",
            "name",
            "qualified_name",
            "file_path",
            "language",
            "start_line",
            "end_line",
            "kind",
            "signature",
            "visibility",
            "is_exported",
            "is_async",
            "is_static",
            "is_test",
            "parent_class",
            "decorators",
        ],
        knowledge.ApiEndpoint: [
            "method",
            "path",
            "handler_name",
            "file_path",
            "line",
            "node_id",
            "params",
            "return_type",
                "decorators",
                "downstream_calls",
                "request_headers",
                "query_params",
                "path_params",
                "request_body",
                "response_body",
                "call_chain",
                "call_chain_mermaid",
                "frontend_callers",
        ],
        cross_repo.UnifiedTopology: [
            "services",
            "cross_edges",
            "dependency_graph",
            "potential_edges",
            "message_edges",
            "resource_edges",
            "resource_dependency_graph",
        ],
        p2_advanced.FlowDiagram: [
            "entry_service",
            "entry_api",
            "steps",
            "services_involved",
            "total_cross_service_calls",
            "channels_used",
        ],
    }
    for dto, field_names in expected.items():
        assert [field.name for field in dataclasses.fields(dto)] == field_names


def test_cli_help_lists_all_public_commands():
    result = subprocess.run(
        [sys.executable, "-m", "codeevolution.cli", "--help"],
        check=True,
        capture_output=True,
        text=True,
    )
    commands = {
        "serve",
        "web",
        "register",
        "repos",
        "knowledge",
        "interface-contract",
        "rule-map",
        "adr",
        "terms",
        "topology",
        "impact",
        "discover",
        "check",
        "flow",
    }
    words = result.stdout.replace("{", " ").replace("}", " ").replace(",", " ").split()
    assert commands <= set(words)
    assert not {"backfill", "update", "status", "init-all"}.intersection(set(words))
    assert result.stderr == ""


def test_openapi_path_snapshot():
    schema = app.openapi()
    assert schema["info"]["title"] == "CodeEvolution API"
    assert sorted(schema["paths"]) == [
        "/api/acp-providers",
        "/api/adr/agent-settings",
        "/api/adr/backtest-runs",
        "/api/adr/backtest-runs/batch",
        "/api/adr/backtest-runs/batches/{batch_id}",
        "/api/adr/backtest-runs/{run_id}",
        "/api/adr/backtest-runs/{run_id}/cancel",
        "/api/adr/backtest-runs/{run_id}/logs",
        "/api/adr/batches/{batch_id}",
        "/api/adr/commits",
        "/api/adr/commits/scan",
        "/api/adr/commits/{sha}/override",
        "/api/adr/drafts",
        "/api/adr/drafts/{draft_id}",
        "/api/adr/drafts/{draft_id}/backtest",
        "/api/adr/drafts/{draft_id}/export",
        "/api/adr/drafts/{draft_id}/review",
        "/api/adr/generations",
        "/api/adr/generations/batch",
        "/api/adr/generations/{generation_id}",
        "/api/adr/history",
        "/api/adr/mapping",
        "/api/adr/prompts",
        "/api/adr/template",
        "/api/analysis-runs",
        "/api/analysis-runs/{run_id}",
        "/api/analysis-runs/{run_id}/cancel",
        "/api/analysis-runs/{run_id}/members/{member_id}/cancel",
        "/api/analysis-runs/{run_id}/retry",
        "/api/api-explanation-prompts",
        "/api/api-explanations/batches",
        "/api/api-explanations/batches/{batch_id}",
        "/api/api-explanations/batches/{batch_id}/cancel",
        "/api/api-explanations/batches/{batch_id}/retry-failed",
        "/api/api-explanations/current",
        "/api/api-explanations/export",
        "/api/api-explanations/generate",
        "/api/api-explanations/snapshots",
        "/api/api-explanations/snapshots/{snapshot_id}",
        "/api/api-explanations/snapshots/{snapshot_id}/cancel",
        "/api/api-explanations/snapshots/{snapshot_id}/nodes/{node_key}",
        "/api/api-explanations/snapshots/{snapshot_id}/nodes/{node_key}/chunks",
        "/api/api-explanations/statuses",
        "/api/audit-logs",
        "/api/business-taxonomy",
        "/api/call-tree/children",
        "/api/call-tree/rule",
        "/api/chat",
        "/api/graph-artifact-jobs/{job_id}",
        "/api/graph-artifact-jobs/{job_id}/retry",
        "/api/graph-views",
        "/api/graph-views/current",
        "/api/graph-views/{view_id}",
        "/api/graph-views/{view_id}/artifact-jobs",
        "/api/graph-views/{view_id}/artifacts/topology",
        "/api/graph-views/{view_id}/artifacts/topology/history",
        "/api/graph-views/{view_id}/flow",
        "/api/graph-views/{view_id}/impact",
        "/api/graph-views/{view_id}/pin",
        "/api/interface-contract/entry",
        "/api/interface-contract/entry/explain",
        "/api/interface-contract/export",
        "/api/knowledge",
        "/api/llm-config",
        "/api/llm-config/test",
        "/api/llm-status",
        "/api/module-evidence",
        "/api/releases",
        "/api/releases/{release_id}",
        "/api/releases/{release_id}/diff",
        "/api/repos",
        "/api/repos/register",
        "/api/repos/{name}",
        "/api/repos/{name}/members",
        "/api/repository-members/{member_id}",
        "/api/repository-members/{member_id}/snapshots",
        "/api/repository-snapshots/{snapshot_id}",
        "/api/repository-snapshots/{snapshot_id}/interface-policy",
        "/api/repository-snapshots/{snapshot_id}/interface-policy/defaults",
        "/api/repository-snapshots/{snapshot_id}/layers",
        "/api/repository-snapshots/{snapshot_id}/layers/baseline",
        "/api/repository-snapshots/{snapshot_id}/layers/check",
        "/api/repository-snapshots/{snapshot_id}/layers/init",
        "/api/repository-snapshots/{snapshot_id}/metadata",
        "/api/repository-snapshots/{snapshot_id}/source",
        "/api/rule-map",
        "/api/rule-map/atoms",
        "/api/rule-map/conflicts/{conflict_id}",
        "/api/rule-map/cross-service",
        "/api/rule-map/merge-candidates/{candidate_id}/merge",
        "/api/rule-map/saved",
        "/api/rule-map/service/synthesize",
        "/api/rule-map/snapshot",
        "/api/scopes",
        "/api/scopes/{scope_id}",
        "/api/scopes/{scope_id}/members",
        "/api/terms",
        "/api/terms/align",
        "/api/terms/alignments",
        "/api/terms/alignments/{alignment_id}/review",
        "/api/terms/analysis-runs",
        "/api/terms/analysis-runs/{run_id}",
        "/api/terms/assets",
        "/api/terms/conflicts",
        "/api/terms/definitions",
        "/api/terms/definitions/{definition_id}/review",
        "/api/terms/extract",
        "/api/terms/manual",
        "/api/terms/merge",
        "/api/terms/merge/{merge_id}/reverse",
        "/api/terms/merges",
        "/api/terms/pair-judgments",
        "/api/terms/pair-judgments/{judgment_id}/review",
        "/api/terms/review-records",
        "/api/terms/{term_id}",
        "/api/terms/{term_id}/definition",
        "/api/terms/{term_id}/evidence",
        "/api/terms/{term_id}/evidence-package",
        "/api/terms/{term_id}/review",
        "/api/traceability",
        "/api/traceability/build",
        "/api/ui-recordings",
        "/api/ui-recordings/start",
        "/api/ui-recordings/{recording_id}/checkpoints",
        "/api/ui-recordings/{recording_id}/collect",
        "/api/ui-recordings/{recording_id}/run",
        "/api/ui-recordings/{recording_id}/stop",
        "/api/ui-test-targets",
    ]


def test_mcp_tool_function_contracts():
    expected = {
        "get_feature_timeline": ["feature_name"],
        "list_features": [],
        "get_stats": [],
        "search_feature_history": ["query"],
        "get_feature_summary": ["feature_name"],
    }
    for name, params in expected.items():
        function = getattr(mcp_server, name)
        assert list(inspect.signature(function).parameters) == params
        assert json.loads(function(**{param: "x" for param in params})) == {
            "error": "No store configured"
        }


def test_matcher_characterization_tables():
    analyzer = p2_advanced.P2Analyzer([])
    assert analyzer._topics_match("orders.created", "orders.created")
    assert not analyzer._topics_match("orders.*", "orders.created")
    assert not analyzer._topics_match("orders.created", "payments.created")
    assert analyzer._entity_similarity("UserService", "UserSvc") >= 0.8
    assert analyzer._entity_similarity("Order", "Payment") < 0.5
