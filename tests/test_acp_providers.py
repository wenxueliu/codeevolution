"""ACP provider registry: one entry must feed every consumer.

The point of ``acp_providers`` is that adding a preset agent is one constant
change.  These tests fail if a consumer starts keeping its own copy again.
"""

import pytest
from pydantic import ValidationError

from codeevolution.acp_providers import (
    ACP_PROVIDERS,
    ACP_PROVIDER_LABELS,
    DEFAULT_ACP_COMMANDS,
    acp_provider_pattern,
    provider_catalog,
)
from codeevolution.api import (
    AdrAgentSettingsRequest,
    LLMConfigRequest,
    get_acp_providers,
)
from codeevolution.infrastructure.llm_config_store import (
    ACP_PROVIDERS as STORE_PROVIDERS,
)
from codeevolution.semantic.acp_llm_client import (
    ACP_PROVIDERS as CLIENT_PROVIDERS,
    DEFAULT_ACP_COMMANDS as CLIENT_COMMANDS,
)


def test_registry_is_the_single_source_of_truth():
    assert ACP_PROVIDERS == ("claude", "codex", "opencode")
    assert STORE_PROVIDERS == ACP_PROVIDERS
    assert CLIENT_PROVIDERS == ACP_PROVIDERS
    assert CLIENT_COMMANDS == DEFAULT_ACP_COMMANDS
    assert set(ACP_PROVIDER_LABELS) == set(ACP_PROVIDERS)


def test_catalog_exposes_id_label_and_default_command():
    catalog = provider_catalog()
    assert [item["id"] for item in catalog] == list(ACP_PROVIDERS)
    by_id = {item["id"]: item for item in catalog}
    assert by_id["claude"]["label"] == "Claude Code"
    assert "claude-agent-acp" in by_id["claude"]["command"]
    assert by_id["opencode"]["command"] == "opencode acp"
    assert all(item["label"] and item["command"] for item in catalog)


def test_api_endpoint_serves_the_catalog():
    payload = get_acp_providers()
    assert payload["providers"] == provider_catalog()


@pytest.mark.parametrize("provider", ACP_PROVIDERS)
def test_every_registered_provider_is_accepted_by_request_models(provider):
    assert (
        LLMConfigRequest(provider="acp", acp_provider=provider).acp_provider
        == provider
    )
    assert AdrAgentSettingsRequest(acp_provider=provider).acp_provider == provider


def test_request_models_reject_unregistered_provider():
    with pytest.raises(ValidationError):
        LLMConfigRequest(provider="acp", acp_provider="gemini")
    with pytest.raises(ValidationError):
        AdrAgentSettingsRequest(acp_provider="gemini")


def test_patterns_are_derived_from_the_registry():
    assert acp_provider_pattern() == "^(?:claude|codex|opencode)$"
    assert acp_provider_pattern(include_custom=True) == (
        "^(?:claude|codex|opencode|custom)$"
    )
