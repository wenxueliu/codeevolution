from types import SimpleNamespace

from codeevolution.application.rule_map_service import RuleMapService, normalize_rule_text


class _Store:
    def __init__(self):
        self.nodes = {
            "GET|/order/list|OrderController.list": {
                "business_rules": [
                    {"rule": "订单列表只返回当前用户有权限的订单", "rule_type": "authorization",
                     "evidence_lines": [42]},
                    {"rule": "订单金额必须大于 0", "rule_type": "validation",
                     "condition": "amount <= 0", "failure_mode": "400"},
                ],
                "integration_contracts": [
                    {"kind": "http", "target": "member-service",
                     "operation": "GET /member/{id}", "input_or_key": "userId",
                     "result_usage": "校验会员", "evidence_lines": [12]},
                ],
            },
            "GET|/order/detail|OrderController.detail": {
                "business_rules": [
                    {"rule": "订单列表只返回当前用户有权限的订单。", "rule_type": "authorization",
                     "evidence_lines": [55]},
                    {"rule": "已取消订单不允许再次支付", "rule_type": "workflow"},
                ],
                "integration_contracts": [
                    {"kind": "database", "target": "order 表", "operation": "SELECT"},
                ],
            },
        }
        self.current = ""

    def list_snapshots_for_repository_snapshot(self, snapshot_id, key):
        if key in self.nodes:
            self.current = key
            return [SimpleNamespace(id="explanation", entry_node_key="node")]
        return []

    def get_node(self, snapshot_id, node_key):
        return SimpleNamespace(
            aggregate_explanation=self.nodes.get(self.current, {}),
            local_explanation={},
        )


class _Queries:
    def api_contract(self, snapshot_id):
        return {
            "endpoints": [
                {"method": "GET", "path": "/order/list", "handler": "OrderController.list",
                 "file": "OrderController.java", "line": 10},
                {"method": "GET", "path": "/order/detail", "handler": "OrderController.detail",
                 "file": "OrderController.java", "line": 20},
                {"method": "POST", "path": "/user/login", "handler": "UserController.login",
                 "file": "UserController.java", "line": 30},
            ]
        }


def test_rule_map_dedupes_group_rules_and_keeps_provenance():
    result = RuleMapService(_Queries(), _Store()).build("snap-1")

    assert result["summary"]["interface_count"] == 3
    assert result["summary"]["interfaces_with_rules"] == 2
    assert result["summary"]["rule_count"] == 3
    assert result["summary"]["shared_rule_count"] == 1
    assert result["summary"]["coverage"] == 0.6667

    order = next(group for group in result["groups"] if group["group_key"] == "order")
    shared = next(rule for rule in order["rules"] if rule["role"] == "shared")
    assert shared["text"] == "订单列表只返回当前用户有权限的订单"
    assert len(shared["source_interfaces"]) == 2
    assert {item["line"] for item in shared["evidence"]} == {10, 20}

    assert result["service"]["rule_count"] == 3
    assert result["integrations"]["total"] == 2
    assert result["integrations"]["cross_service_count"] == 1


def test_rule_map_normalizes_text_before_deduping():
    assert normalize_rule_text("订单金额必须大于 0。") == normalize_rule_text(" 订单金额必须大于 0 ")
    assert normalize_rule_text("阈值 ≥ 10") == "阈值 >= 10"


def test_rule_map_carries_interface_rules_and_integrations():
    result = RuleMapService(_Queries(), _Store()).build("snap-1")

    interface = next(item for item in result["interfaces"] if item["path"] == "/order/list")
    assert interface["rule_count"] == 2
    assert len(interface["rules"]) == 2
    assert result["integrations"]["items"][0]["source_interface"].startswith("GET|/order")
    assert result["integrations"]["by_kind"] == [
        {"kind": "database", "count": 1},
        {"kind": "http", "count": 1},
    ]


class _QualityStore:
    def __init__(self):
        self.nodes = {
            "GET|/order/a|A.a": {
                "business_rules": [
                    {"rule": "订单金额必须大于 10", "rule_type": "validation"},
                    {"rule": "必须提供有效的 snapshot_id", "rule_type": "validation"},
                ],
            },
            "GET|/order/b|B.b": {
                "business_rules": [
                    {"rule": "订单金额必须小于 5", "rule_type": "validation"},
                    {"rule": "必须提供有效的snapshot_id", "rule_type": "validation"},
                ],
            },
        }
        self.current = ""

    def list_snapshots_for_repository_snapshot(self, snapshot_id, key):
        if key in self.nodes:
            self.current = key
            return [SimpleNamespace(id="explanation", entry_node_key="node")]
        return []

    def get_node(self, snapshot_id, node_key):
        return SimpleNamespace(
            aggregate_explanation=self.nodes.get(self.current, {}),
            local_explanation={},
        )


class _QualityQueries:
    def api_contract(self, snapshot_id):
        return {
            "endpoints": [
                {"method": "GET", "path": "/order/a", "handler": "A.a",
                 "file": "A.java", "line": 1},
                {"method": "GET", "path": "/order/b", "handler": "B.b",
                 "file": "B.java", "line": 2},
            ]
        }


def test_rule_map_detects_numeric_conflicts_and_near_duplicate_candidates():
    result = RuleMapService(_QualityQueries(), _QualityStore()).build("snap-1")

    quality = result["quality"]
    assert quality["summary"]["conflict_count"] == 1
    assert quality["summary"]["merge_candidate_count"] == 1
    conflict = quality["conflicts"][0]
    assert conflict["kind"] == "numeric_bound"
    assert conflict["status"] == "open"
    assert {conflict["atom_a"]["text"], conflict["atom_b"]["text"]} == {
        "订单金额必须大于 10", "订单金额必须小于 5",
    }
    candidate = quality["merge_candidates"][0]
    assert candidate["similarity"] >= 0.82
    assert {candidate["atom_a"]["text"], candidate["atom_b"]["text"]} == {
        "必须提供有效的 snapshot_id", "必须提供有效的snapshot_id",
    }


def test_rule_map_merge_candidate_requires_both_source_ids(monkeypatch):
    from codeevolution import llm

    result = RuleMapService(_QualityQueries(), _QualityStore()).build("snap-1")
    candidate = result["quality"]["merge_candidates"][0]
    required = {candidate["atom_a"]["atom_id"], candidate["atom_b"]["atom_id"]}

    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm,
        "merge_rule_pair",
        lambda a, b: {
            "merged_text": "必须提供有效的 snapshot_id",
            "rule_type": "validation",
            "source_atom_ids": sorted(required),
            "rationale": "wording only",
        },
    )

    merged = RuleMapService(_QualityQueries(), _QualityStore()).merge_candidate(
        "snap-1", candidate["candidate_id"]
    )

    assert merged["merged_text"] == "必须提供有效的 snapshot_id"
    assert merged["source_atom_ids"] == sorted(required)


def test_rule_map_merge_candidate_rejects_missing_provenance(monkeypatch):
    from codeevolution import llm

    candidate = RuleMapService(_QualityQueries(), _QualityStore()).build("snap-1")[
        "quality"
    ]["merge_candidates"][0]
    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm,
        "merge_rule_pair",
        lambda a, b: {"merged_text": "x", "source_atom_ids": [candidate["atom_a"]["atom_id"]]},
    )

    try:
        RuleMapService(_QualityQueries(), _QualityStore()).merge_candidate(
            "snap-1", candidate["candidate_id"]
        )
    except ValueError as error:
        assert "source_atom_ids" in str(error)
    else:
        raise AssertionError("merge should reject a missing source atom id")


class _ServiceStore:
    def __init__(self):
        self.nodes = {
            "GET|/order/a|A.a": {"business_rules": [
                {"rule": "必须校验租户", "rule_type": "authorization"},
                {"rule": "订单金额必须大于 0", "rule_type": "validation"},
            ]},
            "GET|/user/a|U.a": {"business_rules": [
                {"rule": "必须校验租户", "rule_type": "authorization"},
            ]},
        }
        self.current = ""

    def list_snapshots_for_repository_snapshot(self, snapshot_id, key):
        if key in self.nodes:
            self.current = key
            return [SimpleNamespace(id="explanation", entry_node_key="node")]
        return []

    def get_node(self, snapshot_id, node_key):
        return SimpleNamespace(
            aggregate_explanation=self.nodes.get(self.current, {}), local_explanation={}
        )


class _ServiceQueries:
    def api_contract(self, snapshot_id):
        return {"endpoints": [
            {"method": "GET", "path": "/order/a", "handler": "A.a", "file": "A.java", "line": 1},
            {"method": "GET", "path": "/user/a", "handler": "U.a", "file": "U.java", "line": 2},
        ]}


def test_rule_map_service_projection_marks_cross_group_invariants():
    result = RuleMapService(_ServiceQueries(), _ServiceStore()).build("snap-1")
    service = result["service_all"]

    assert service["group_count"] == 2
    invariant = next(rule for rule in service["invariants"] if rule["text"] == "必须校验租户")
    assert invariant["role"] == "invariant"
    assert invariant["group_count"] == 2
    assert service["invariant_count"] == 1


def test_rule_map_synthesize_service_requires_existing_sources(monkeypatch):
    from codeevolution import llm

    result = RuleMapService(_ServiceQueries(), _ServiceStore()).build("snap-1")
    atom = result["service_all"]["rules"][0]
    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm,
        "synthesize_service_rules",
        lambda rules: {"service_rules": [{
            "statement": "所有接口必须校验租户", "rule_type": "authorization",
            "kind": "invariant", "groups": ["order", "user"],
            "source_rule_ids": [atom["atom_id"]], "rationale": "shared",
        }]},
    )

    synthesized = RuleMapService(_ServiceQueries(), _ServiceStore()).synthesize_service("snap-1")

    assert synthesized["service_rules"][0]["source_rule_ids"] == [atom["atom_id"]]
    assert synthesized["service_rules"][0]["kind"] == "invariant"


def test_rule_map_synthesize_service_rejects_unknown_source(monkeypatch):
    from codeevolution import llm

    monkeypatch.setattr(llm, "is_available", lambda: True)
    monkeypatch.setattr(
        llm,
        "synthesize_service_rules",
        lambda rules: {"service_rules": [{
            "statement": "x", "source_rule_ids": ["missing-atom"],
        }]},
    )

    try:
        RuleMapService(_ServiceQueries(), _ServiceStore()).synthesize_service("snap-1")
    except ValueError as error:
        assert "source_rule_ids" in str(error)
    else:
        raise AssertionError("service synthesis should reject unknown atom ids")
