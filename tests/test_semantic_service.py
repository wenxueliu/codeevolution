from codeevolution import llm
from codeevolution.semantic.json_parser import complete_json, parse_json
from codeevolution.semantic.service import SemanticService


class FakeClient:
    def complete(self, prompt, **options):
        assert prompt == "prompt"
        return '```json\n{"ok": true}\n```'


def test_complete_json_is_public_and_transport_independent():
    assert complete_json(FakeClient(), "prompt") == {"ok": True}
    assert parse_json("not json") == {"raw": "not json"}
    assert parse_json(None) is None


def test_legacy_parser_is_reexported():
    assert llm._parse_json('{"ok": true}') == {"ok": True}


def test_semantic_service_uses_injected_client():
    assert SemanticService(FakeClient()).complete_json("prompt") == {"ok": True}
