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
