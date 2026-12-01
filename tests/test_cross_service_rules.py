import json
from types import SimpleNamespace

from codeevolution.application.cross_service_rule_service import CrossServiceRuleService


class _RuleStore:
    def __init__(self, data):
        self.data = data
        self.current = None

    def list_snapshots_for_repository_snapshot(self, snapshot_id, key):
        if (snapshot_id, key) in self.data:
            self.current = (snapshot_id, key)
            return [SimpleNamespace(id="explanation", entry_node_key="node")]
        return []

    def get_node(self, snapshot_id, node_key):
        return SimpleNamespace(
            aggregate_explanation=self.data.get(self.current, {}),
            local_explanation={},
        )


class _Queries:
    def api_contract(self, snapshot_id):
        return {
            "endpoints": [
                {"method": "GET", "path": "/gateway/orders", "handler": "gw.list",
                 "file": "gw.py", "line": 1},
                {"method": "GET", "path": "/orders", "handler": "orders.list",
                 "file": "orders.py", "line": 2},
            ]
        }


class _Artifacts:
    def __init__(self, payload):
        self.payload = payload

    def get(self, view_id, artifact_kind, params):
        return {"payload_json": json.dumps(self.payload)}


def _artifact():
    return {
        "payload_digest": "digest-1",
        "services": [
            {
                "member_id": "gateway", "display_name": "gateway", "snapshot_id": "snap-gw",
                "availability": "available",
                "entries": [{
                    "entry_id": "gw1", "method": "GET", "path_template": "/gateway/orders",
                    "handler": {"qualified_name": "gw.list"},
                }],
            },
            {
                "member_id": "orders", "display_name": "orders", "snapshot_id": "snap-order",
                "availability": "available",
                "entries": [{
                    "entry_id": "ord1", "method": "GET", "path_template": "/orders",
                    "handler": {"qualified_name": "orders.list"},
                }],
            },
        ],
        "endpoint_dependencies": [{
            "edge_id": "edge-1", "kind": "http",
            "transport": {"protocol": "http", "method": "GET", "path": "/orders"},
            "source": {"member_id": "gateway", "snapshot_id": "snap-gw", "entry_id": "gw1"},
            "target": {"member_id": "orders", "entry_ids": ["ord1"]},
            "evidence": {"file": "gw.py", "line": 10},
        }],
    }


def _store():
    return _RuleStore({
        ("snap-gw", "GET|/gateway/orders|gw.list"): {"business_rules": [
            {"rule": "必须校验租户", "rule_type": "authorization"},
            {"rule": "下游调用失败后重试三次", "rule_type": "workflow"},
        ]},
        ("snap-order", "GET|/orders|orders.list"): {"business_rules": [
            {"rule": "订单金额必须大于 0", "rule_type": "validation"},
        ]},
    })


def test_cross_service_rules_derive_contract_security_and_budget():
    result = CrossServiceRuleService(
        _Queries(), _store(), None, _Artifacts(_artifact())
    ).build("view-1")

    assert result["summary"]["services"] == 2
    assert result["summary"]["edges"] == 1
    edge = result["edges"][0]
    categories = {rule["category"] for rule in edge["rules"]}
    assert {"contract", "security", "consistency", "budget"} <= categories
    kinds = {rule["kind"] for rule in edge["rules"]}
    assert "mismatch" in kinds  # caller auth, callee has none
    assert "assumption" in kinds  # retry without documented callee idempotency
    assert result["summary"]["mismatches"] >= 1
    assert edge["caller"]["entry"]["handler"] == "gw.list"
    assert edge["callee"]["entry"]["handler"] == "orders.list"


def test_cross_service_rules_require_artifact():
    try:
        CrossServiceRuleService(_Queries(), _store(), None, _Artifacts({})).build("view-1")
    except RuntimeError as error:
        assert "not generated" in str(error)
    else:
        raise AssertionError("missing artifact must fail")
