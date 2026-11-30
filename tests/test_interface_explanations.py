from types import SimpleNamespace

from codeevolution.application.snapshot_query_service import _interface_entry_details


class _Graph:
    def symbols_in_file(self, file_path):
        return [
            {"id": "m1", "kind": "method", "name": "execute", "qualified_name": "Client::execute"},
            {"id": "m2", "kind": "method", "name": "_internal", "qualified_name": "Client::_internal"},
        ]


def _handle():
    return SimpleNamespace(graph=_Graph())


def test_interface_entry_details_merge_node_rules_and_explanations():
    entry = {
        "name": "Client", "qualified_name": "Client", "kind": "class",
        "module": "pkg.client", "file_path": "pkg/client.py", "line": 3,
        "node_id": "c1", "docstring": "Client facade.", "public_surface": "declared",
    }
    node_rules = {
        "m1": {
            "rules": [{"rule": "调用前必须配置地址", "rule_type": "validation", "evidence_lines": [9]}],
            "description": "客户端执行入口",
        }
    }
    explanations = {
        "c1": {
            "business_rules": [{"rule": "调用前必须配置地址", "evidence_lines": [9]}],
            "summary": "客户端门面",
        }
    }

    result = _interface_entry_details(_handle(), entry, node_rules, explanations)

    assert result["explanation_status"] == "explained"
    assert result["business_description"] == "客户端执行入口"
    assert [rule["text"] for rule in result["business_rules"]] == ["调用前必须配置地址"]
    assert result["business_rules"][0]["evidence"]["method"] == "execute"
    assert "Client" in result["feature_explanation"]


def test_interface_entry_details_report_missing_sources():
    entry = {
        "name": "orphan", "qualified_name": "orphan", "kind": "function",
        "module": "pkg.api", "file_path": "pkg/api.py", "line": 1,
        "node_id": "f1", "docstring": "", "public_surface": "root",
    }

    result = _interface_entry_details(_handle(), entry, {}, {})

    assert result["explanation_status"] == "missing"
    assert result["business_description"] == ""
    assert result["business_rules"] == []


class _Sources:
    def snippet(self, file_path, start, end):
        return "def execute():\n    if amount <= 0:\n        raise ValueError()"


class _FunctionGraph:
    def get_function_by_id(self, node_id):
        return SimpleNamespace(start_line=3, end_line=5)

    def symbols_in_file(self, file_path):
        return []


class _Handle:
    graph = _FunctionGraph()
    sources = _Sources()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _Queries:
    def interface_contract(self, snapshot_id):
        return {"entries": [{
            "name": "execute", "qualified_name": "execute", "kind": "function",
            "module": "pkg.api", "signature": "execute()", "docstring": "",
            "file_path": "pkg/api.py", "line": 3, "node_id": "f1",
            "public_surface": "declared",
        }]}

    def open(self, snapshot_id):
        return _Handle()


class _RuleStore:
    def __init__(self):
        self.candidates = []
        self.finished = []

    def create_rule_candidate(self, **kwargs):
        self.candidates.append(kwargs)
        return {"id": "candidate-1"}

    def finish_rule_candidate(self, candidate_id, **kwargs):
        self.finished.append((candidate_id, kwargs))


def test_interface_explanation_service_generates_and_persists(monkeypatch):
    from codeevolution import llm
    from codeevolution.application.interface_explanation_service import (
        InterfaceExplanationService,
    )

    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm,
        "complete_json",
        lambda prompt: {
            "feature_explanation": "Validates and executes an operation.",
            "business_description": "订单执行入口",
            "business_rules": [{
                "rule": "金额必须大于 0", "rule_type": "validation",
                "condition": "amount <= 0", "failure_mode": "raise ValueError",
                "evidence_lines": [4],
            }],
        },
    )
    store = _RuleStore()

    details = InterfaceExplanationService(_Queries(), store).explain("snap-1", "execute")

    assert details["explanation_status"] == "explained"
    assert details["business_description"] == "订单执行入口"
    assert details["business_rules"][0]["text"] == "金额必须大于 0"
    assert details["business_rules"][0]["evidence"]["lines"] == [4]
    subject = store.candidates[0]["subject_key"]
    assert subject == "snap-1::f1"
    assert "\"business_rules\"" in store.finished[0][1]["result"]
