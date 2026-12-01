from codeevolution.infrastructure.rule_map_store import RuleMapReviewStore


def test_rule_map_review_store_persists_status(tmp_path):
    store = RuleMapReviewStore(tmp_path / "rule-map.db")
    try:
        assert store.statuses("snap-1") == {}
        store.set_status("snap-1", "conflict-1", "accepted", "different tenants")
        assert store.statuses("snap-1") == {"conflict-1": "accepted"}
        store.set_status("snap-1", "conflict-1", "resolved")
        assert store.statuses("snap-1") == {"conflict-1": "resolved"}
    finally:
        store.close()


def test_rule_map_store_saves_atoms_and_latest_payload(tmp_path):
    store = RuleMapReviewStore(tmp_path / "rule-map.db")
    payload = {
        "digest": "digest-1",
        "service": {"rules": [{
            "atom_id": "a1", "surface": "api", "text": "金额必须大于 0",
            "rule_type": "validation", "groups": ["order"], "evidence": [{"file": "A.java", "line": 1}],
        }]},
        "interface_surface": {"service": {"rules": [{
            "atom_id": "i1", "surface": "interface", "text": "调用前必须配置地址",
            "rule_type": "validation", "groups": ["pkg.client"], "evidence": [{"file": "client.py", "line": 3}],
        }]}},
    }
    try:
        saved = store.save_map("snap-1", payload)
        assert saved["atom_count"] == 2
        assert store.save_map("snap-1", payload)["atom_count"] == 2  # idempotent digest

        latest = store.latest_map("snap-1")
        assert latest["digest"] == "digest-1"
        assert latest["payload"]["service"]["rules"][0]["atom_id"] == "a1"

        atoms = store.list_atoms("snap-1")
        assert {atom["atom_id"] for atom in atoms} == {"a1", "i1"}
        assert store.list_atoms("snap-1", "interface")[0]["atom_id"] == "i1"
    finally:
        store.close()
