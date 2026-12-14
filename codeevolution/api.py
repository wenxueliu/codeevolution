"""FastAPI backend for the CodeEvolution web dashboard — multi-repo support."""

import json
import os
import threading
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import asdict
from enum import Enum
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import JSONResponse

from .acp_providers import acp_provider_pattern, provider_catalog
from .adr.service import MAX_BATCH_COMMITS, AdrServiceError
from .adr.store import max_list_limit
from .analysis.knowledge.node_rule import NodeRuleService
from .application.chat_service import ChatService, SnapshotChatService
from .application.knowledge_service import GroupedKnowledgeService, KnowledgeService
from .application.snapshot_query_service import SnapshotQueryService
from .application.snapshot_runtime import SnapshotRuntime
from .application.term_service import TermRecognitionService
from .application.ui_recording_service import UiRecordingService
from .infrastructure.audit_store import AuditStore
from .infrastructure.explanation_snapshot_store import (
    ExplanationSnapshotStore,
    SnapshotStateError,
)
from .infrastructure.llm_config_store import LLMConfigStore
from .infrastructure.rule_map_store import RuleMapReviewStore
from .infrastructure.term_store import TermStore
from .infrastructure.ui_test_store import UiTestStore
from .infrastructure.webbridge_client import WebBridgeClient, WebBridgeError
from .paths import analysis_data_dir, data_dir, repo_data_file
from .registry import (
    REGISTRY_FILE,
    get_repo,
    list_repos,
    register_repo,
    repository_members,
    unregister_member,
    unregister_repo,
)
from .semantic.explanation_templates import (
    default_prompt_guidance,
    default_prompt_templates,
    normalize_prompt_templates,
    prompt_digest,
)
from .store import EvolutionStore

app = FastAPI(title="CodeEvolution API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_stores: dict[str, EvolutionStore] = {}
_audit_store: AuditStore | None = None
_ui_test_store: UiTestStore | None = None
_explanation_snapshot_store: ExplanationSnapshotStore | None = None
_rule_map_review_store: RuleMapReviewStore | None = None
_term_store: TermStore | None = None
_api_explanation_batch_scheduler = None
_adr_store = None
_adr_service = None
_adr_scheduler = None
_backtest_service = None
_backtest_scheduler = None
_snapshot_runtime: SnapshotRuntime | None = None
_request_dependencies: ContextVar[dict] = ContextVar("codeevolution_dependencies", default={})
_explanation_generation_lock = threading.Lock()


async def _topology_http_exception_handler(request: Request, exc: HTTPException):
    """Use the documented error envelope for topology delivery endpoints."""
    if request.url.path.startswith(("/api/graph-views/", "/api/graph-artifact-jobs/")):
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            error = detail["error"]
        else:
            error = str(detail)
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={
                "error": {
                    "code": error,
                    "message": error,
                    "details": {},
                    "request_id": request.headers.get("x-request-id", ""),
                }
            },
        )
    return await http_exception_handler(request, exc)


async def _topology_validation_exception_handler(request: Request, exc: RequestValidationError):
    """Keep malformed topology requests on the same documented envelope."""
    if request.url.path.startswith(("/api/graph-views/", "/api/graph-artifact-jobs/")):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "malformed_request",
                    "message": "request validation failed",
                    "details": {"errors": exc.errors()},
                    "request_id": request.headers.get("x-request-id", ""),
                }
            },
        )
    from fastapi.exception_handlers import request_validation_exception_handler

    return await request_validation_exception_handler(request, exc)


class ChatRequest(BaseModel):
    repo: str = ""
    snapshot_id: str = Field(default="", max_length=200)
    question: str = Field(min_length=1, max_length=2000)


class UiTargetRequest(BaseModel):
    repo: str
    name: str = Field(min_length=1, max_length=100)
    base_url: str
    allowed_origins: list[str] = Field(default_factory=list)


class UiRecordingRequest(BaseModel):
    repo: str
    target_id: int
    name: str = Field(min_length=1, max_length=150)
    start_url: str


class UiCheckpointRequest(BaseModel):
    action: str
    target: dict = Field(default_factory=dict)
    payload: dict = Field(default_factory=dict)
    page_url: str = ""


class LLMConfigRequest(BaseModel):
    provider: str | None = Field(default=None, pattern="^(openai|acp)$")
    model: str = Field(default="", max_length=200)
    api_base: str = Field(default="", max_length=1000)
    api_key: str | None = Field(default=None, max_length=4000)
    disable_thinking: bool | None = Field(default=None)
    disable_ssl_verification: bool | None = Field(default=None)
    context_window: int | None = Field(default=None, ge=1, le=1_000_000)
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    # ACP transport (provider="acp"); the adapter command wins over the preset.
    acp_provider: str | None = Field(
        default=None, pattern=acp_provider_pattern(include_custom=True)
    )
    acp_command: str | None = Field(default=None, max_length=4000)
    acp_cwd: str | None = Field(default=None, max_length=1000)
    acp_permission_policy: str | None = Field(
        default=None, pattern="^(deny|allow_once|deny_edit)$"
    )
    acp_timeout_seconds: int | None = Field(default=None, ge=10, le=3600)
    acp_idle_timeout_seconds: int | None = Field(default=None, ge=5, le=3600)


class KnowledgeExtractionRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)


class RuleMapSaveRequest(BaseModel):
    repository_snapshot_id: str = Field(min_length=1, max_length=200)


class RuleConflictStatusRequest(BaseModel):
    repository_snapshot_id: str = Field(min_length=1, max_length=200)
    status: str = Field(pattern="^(open|accepted|resolved)$")
    note: str = Field(default="", max_length=2000)


class InterfaceExplanationRequest(BaseModel):
    repository_snapshot_id: str = Field(min_length=1, max_length=200)
    qualified_name: str = Field(min_length=1, max_length=500)


class AdrSourceRequest(BaseModel):
    kind: str = Field(default="commit", pattern="^(commit|file|text)$")
    ref: str = Field(default="", max_length=200)
    path: str = Field(default="", max_length=2000)
    filename: str = Field(default="", max_length=500)
    content: str = Field(default="", max_length=400_000)
    text: str = Field(default="", max_length=40_000)


class AdrCommitScanRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    since: str = Field(default="", max_length=100)
    until: str = Field(default="", max_length=100)
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=50, ge=1, le=100)
    include_merges: bool = True
    refresh: bool = False
    stage: str = Field(default="", max_length=40)
    candidate: str = Field(default="", max_length=20)
    reason: str = Field(default="", max_length=20)
    order: str = Field(default="desc", pattern="^(asc|desc)$")


class AdrCommitOverrideRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    action: str = Field(default="candidate", pattern="^(candidate|skip)$")
    reason: str = Field(default="", max_length=300)
    actor: str = Field(default="", max_length=200)


class AdrBatchGenerationRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    commits: list[str] = Field(min_length=1, max_length=MAX_BATCH_COMMITS)
    force: bool = False


class AdrTemplateRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    template_text: str = Field(min_length=1, max_length=40_000)


class AdrReviewRequest(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    rating: int | None = Field(default=None, ge=1, le=5)
    comment: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)


class AdrDraftUpdateRequest(BaseModel):
    markdown: str = Field(min_length=1, max_length=200_000)
    title: str = Field(default="", max_length=200)
    editor: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=2000)


class AdrBacktestRequest(BaseModel):
    force: bool = False


class AdrBacktestRunRequest(BaseModel):
    draft_id: str = Field(min_length=1, max_length=200)
    runner: str = Field(default="", max_length=40)
    mode: str = Field(default="agent", pattern="^(agent|prompt)$")


class AdrBacktestBatchRequest(BaseModel):
    draft_ids: list[str] = Field(min_length=1, max_length=200)
    runner: str = Field(default="", max_length=40)
    mode: str = Field(default="agent", pattern="^(agent|prompt)$")


class AdrAgentSettingsRequest(BaseModel):
    runner: str | None = Field(
        default=None, pattern="^(acp|dsh|claude|codex|custom)$"
    )
    command: str | None = Field(default=None, max_length=4000)
    acp_provider: str | None = Field(
        default=None, pattern=acp_provider_pattern()
    )
    timeout_seconds: int | None = Field(default=None, ge=30, le=3600)
    idle_timeout_seconds: int | None = Field(default=None, ge=15, le=1800)
    max_concurrency: int | None = Field(default=None, ge=1, le=8)
    fallback_to_prompt: bool | None = None
    write_report: bool | None = None
    native_tools: bool | None = None


class AdrGenerationRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    source: AdrSourceRequest
    force: bool = False


class AdrHistoryRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    since: str = Field(default="", max_length=100)
    until: str = Field(default="", max_length=100)
    limit: int = Field(default=10, ge=1, le=100)
    include_merges: bool = False
    force: bool = False


class AdrPromptRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    member_id: str = Field(default="", max_length=200)
    source_kind: str = Field(pattern="^(commit|file|text|triage|backtest)$")
    prompt_text: str = Field(min_length=1, max_length=40_000)


class TermExtractionRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    types: list[str] = Field(default_factory=list, max_length=16)


class TermReviewRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    action: str = Field(pattern="^(accept|reject|rename|reclassify|alias|relate)$")
    value: dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(default="", max_length=2000)
    author: str = Field(default="", max_length=200)


class ManualTermRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    canonical_name: str = Field(min_length=1, max_length=200)
    term_type: str = Field(default="entity", max_length=40)
    bounded_context: str = Field(default="", max_length=200)
    definition: str = Field(default="", max_length=5000)
    aliases: list[str] = Field(default_factory=list, max_length=32)
    reason: str = Field(default="", max_length=2000)
    author: str = Field(default="", max_length=200)


class TermAlignRequest(BaseModel):
    view_id: str = Field(min_length=1, max_length=200)
    service_ids: list[str] = Field(default_factory=list, max_length=32)


class TermAlignmentReviewRequest(BaseModel):
    action: str = Field(pattern="^(accept|reject)$")
    reason: str = Field(default="", max_length=2000)
    author: str = Field(default="", max_length=200)


class PairJudgmentRequest(BaseModel):
    snapshot_id: str = Field(default="", max_length=200)
    view_id: str = Field(default="", max_length=200)
    service_ids: list[str] = Field(default_factory=list, max_length=32)


class PairJudgmentReviewRequest(BaseModel):
    action: str = Field(pattern="^(accept|reject)$")
    reason: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=80)


class TermMergeRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    source_term_ids: list[str] = Field(min_length=1, max_length=32)
    target_term_id: str = Field(min_length=1, max_length=200)
    reason: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=80)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)
    confirm_hard_constraints: bool = False


class TermMergeReverseRequest(BaseModel):
    reason: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=80)


class DefinitionReviewRequest(BaseModel):
    action: str = Field(pattern="^(accept|reject)$")
    reason: str = Field(default="", max_length=2000)
    reviewer: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=80)


class ReleaseCreateRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    version: str = Field(min_length=1, max_length=80)
    name: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    created_by: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=80)
    term_ids: list[str] = Field(default_factory=list, max_length=500)
    previous_release_id: str = Field(default="", max_length=200)


class TermAnalysisRunRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    commit_id: str = Field(default="", max_length=200)


class ApiExplanationGenerateRequest(BaseModel):
    repository_snapshot_id: str = Field(default="", max_length=200)
    repo: str = Field(default="", max_length=200)
    member: str = Field(default="", max_length=200)
    method: str = Field(min_length=1, max_length=16)
    path: str = Field(min_length=1, max_length=1000)
    handler: str = Field(min_length=1, max_length=500)
    file: str = Field(default="", max_length=2000)
    line: int | None = Field(default=None, ge=1)
    prompt_profile_id: str = Field(default="", max_length=300)
    custom_prompt: str = Field(default="", max_length=5000)


class ApiExplanationPromptRequest(BaseModel):
    repository_snapshot_id: str = Field(min_length=1, max_length=200)
    prompt_text: str = Field(default="", max_length=5000)
    templates: dict[str, str] = Field(default_factory=dict)


class ApiExplanationBatchRequest(BaseModel):
    repository_snapshot_id: str = Field(min_length=1, max_length=200)
    prompt_profile_id: str = Field(default="", max_length=300)
    mode: str = Field(default="all", pattern="^(all|stale)$")
    concurrency: int = Field(default=2, ge=1, le=5)


class AnalysisRunCreateRequest(BaseModel):
    member_ids: list[str] = Field(min_length=1)
    external_context: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=200)


class BusinessTaxonomyRequest(BaseModel):
    snapshot_id: str = Field(min_length=1, max_length=200)
    hint: str = Field(default="", max_length=2000)


class AnalysisRunRetryRequest(BaseModel):
    member_ids: list[str] | None = None


class RepositoryMembersCheckRequest(BaseModel):
    member_ids: list[str] = Field(min_length=1)


class ScopeCreateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class ScopeUpdateRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class RepositoryMemberCreateRequest(BaseModel):
    display_name: str = Field(min_length=1, max_length=200)
    registered_path: str = Field(min_length=1, max_length=4000)
    declared_aliases: list[str] = Field(default_factory=list, max_length=32)
    base_path: str = Field(default="", max_length=500)


class RepositoryMemberUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=200)
    registered_path: str | None = Field(default=None, min_length=1, max_length=4000)
    declared_aliases: list[str] | None = Field(default=None, max_length=32)
    base_path: str | None = Field(default=None, max_length=500)


class SnapshotMetadataRequest(BaseModel):
    label: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=5000)
    pinned: bool = False
    metadata_version: int = Field(ge=1)


class CurrentGraphViewRequest(BaseModel):
    scope_ids: list[str] | None = None
    member_ids: list[str] | None = None


class ExplicitGraphViewMemberRequest(BaseModel):
    member_id: str
    snapshot_id: str | None = None
    availability: str = Field(pattern="^(available|unparsed|retired)$")
    display_name: str | None = Field(default=None, max_length=200)
    declared_aliases: list[str] = Field(default_factory=list, max_length=32)
    base_path: str = Field(default="", max_length=500)


class ExplicitGraphViewRequest(BaseModel):
    members: list[ExplicitGraphViewMemberRequest] = Field(min_length=1)


class GraphViewPinRequest(BaseModel):
    label: str = Field(default="", max_length=200)
    note: str = Field(default="", max_length=5000)


class GraphArtifactJobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_kind: str = Field(default="topology", min_length=1, max_length=40)
    params: dict[str, Any] = Field(default_factory=dict)


def get_store(repo: str = "") -> EvolutionStore:
    dependencies = _request_dependencies.get()
    if factory := dependencies.get("store_factory"):
        return factory(repo)
    if injected := dependencies.get("store"):
        return injected
    if not repo:
        repos = list_repos()
        if repos:
            repo = repos[0]["name"]
        else:
            raise HTTPException(400, "No repos registered. Register a repo first.")

    if repo not in _stores:
        entry = get_repo(repo)
        if not entry:
            raise HTTPException(404, f"Repo '{repo}' not found")
        db_path = entry.get("db_path") or str(repo_data_file(entry["path"], "evolution.db"))
        _stores[repo] = EvolutionStore(db_path)

    return _stores[repo]


def get_audit_store() -> AuditStore:
    global _audit_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("audit_store"):
        return injected
    if _audit_store is None:
        _audit_store = AuditStore(str(codeevolution_data_dir() / "assistant-audit.db"))
    return _audit_store


def get_chat_service() -> ChatService:
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("chat_service"):
        return injected
    llm_client = dependencies.get("llm_client")
    if llm_client is None:
        from .semantic.client import build_llm_client
        from .semantic.config import get_llm_config

        config = get_llm_config()
        llm_client = build_llm_client(config) if config else None

    def resolve_members(repo: str):
        entry = get_repo(repo)
        if not entry:
            raise ValueError(f"Repo '{repo}' not found")
        return repository_members(entry)

    return ChatService(get_audit_store(), resolve_members, get_store, llm_client)


def get_snapshot_chat_service() -> SnapshotChatService:
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("snapshot_chat_service"):
        return injected
    return SnapshotChatService(get_audit_store(), get_snapshot_query_service(), dependencies.get("llm_client"))


def get_term_store() -> TermStore:
    global _term_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("term_store"):
        return injected
    if _term_store is None:
        _term_store = TermStore(analysis_data_dir() / "terms.db")
    return _term_store


def get_term_service() -> TermRecognitionService:
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("term_service"):
        return injected
    llm_client = dependencies.get("term_llm_client")
    if llm_client is None:
        from .semantic.client import build_llm_client
        from .semantic.config import get_llm_config

        config = get_llm_config()
        llm_client = build_llm_client(config) if config else None
    return TermRecognitionService(get_term_store(), llm_client=llm_client)


def get_ui_recording_service() -> UiRecordingService:
    global _ui_test_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("ui_recording_service"):
        return injected
    if _ui_test_store is None:
        _ui_test_store = UiTestStore(str(codeevolution_data_dir() / "ui-tests.db"))
    bridge = dependencies.get("webbridge_client") or WebBridgeClient()
    return UiRecordingService(_ui_test_store, bridge)


def codeevolution_data_dir() -> Path:
    return data_dir()


def get_snapshot_runtime() -> SnapshotRuntime:
    global _snapshot_runtime
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("snapshot_runtime"):
        return injected
    if _snapshot_runtime is None:
        _snapshot_runtime = SnapshotRuntime(
            analysis_data_dir(),
            legacy_registry=REGISTRY_FILE,
            concurrency=int(os.environ.get("CODEEVOLUTION_ANALYSIS_CONCURRENCY", "2")),
        )
    return _snapshot_runtime


def get_catalog_service():
    dependencies = _request_dependencies.get()
    return dependencies.get("catalog_service") or get_snapshot_runtime().catalog


def get_analysis_run_service():
    dependencies = _request_dependencies.get()
    return dependencies.get("analysis_run_service") or get_snapshot_runtime().runs


def get_repository_snapshot_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("repository_snapshot_service"):
        return injected
    from .application.repository_snapshot_service import RepositorySnapshotService

    return RepositorySnapshotService(get_snapshot_runtime().store)


def get_graph_view_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("graph_view_service"):
        return injected
    from .application.repository_snapshot_service import GraphViewService

    return GraphViewService(get_snapshot_runtime().store)


def get_graph_artifact_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("graph_artifact_service"):
        return injected
    runtime = get_snapshot_runtime()
    return runtime.graph_artifacts


def get_graph_artifact_scheduler():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("graph_artifact_scheduler"):
        return injected
    if dependencies.get("graph_artifact_service") is not None:
        return None
    return get_snapshot_runtime().graph_artifact_scheduler


def get_snapshot_topology_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("snapshot_topology_service"):
        return injected
    from .application.snapshot_topology_service import SnapshotTopologyService
    runtime = get_snapshot_runtime()
    return SnapshotTopologyService(runtime.store, get_snapshot_query_service())


def get_topology_query_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("topology_query_service"):
        return injected
    from .application.topology_query_service import TopologyQueryService

    return TopologyQueryService()


def get_graph_artifact_store():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("graph_artifact_store"):
        return injected
    if injected := dependencies.get("graph_artifact_service"):
        return injected.store
    return get_snapshot_runtime().store


def get_snapshot_query_service() -> SnapshotQueryService:
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("snapshot_query_service"):
        return injected
    return get_snapshot_runtime().snapshot_queries


def get_llm_knowledge_scheduler():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("llm_knowledge_scheduler"):
        return injected
    if runtime := dependencies.get("snapshot_runtime"):
        return runtime.llm_knowledge_scheduler
    return get_snapshot_runtime().llm_knowledge_scheduler


def get_business_taxonomy_scheduler():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("business_taxonomy_scheduler"):
        return injected
    if runtime := dependencies.get("snapshot_runtime"):
        return runtime.business_taxonomy_scheduler
    return get_snapshot_runtime().business_taxonomy_scheduler


def get_snapshot_store():
    dependencies = _request_dependencies.get()
    if runtime := dependencies.get("snapshot_runtime"):
        return runtime.store
    return get_snapshot_runtime().store


def get_adr_store():
    global _adr_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("adr_store"):
        return injected
    if _adr_store is None:
        from .adr.store import AdrStore

        _adr_store = AdrStore(analysis_data_dir() / "adr.db")
    return _adr_store


def get_adr_service():
    global _adr_service
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("adr_service"):
        return injected
    if _adr_service is None:
        from .adr.service import AdrService

        completer = dependencies.get("adr_completer")
        _adr_service = AdrService(get_adr_store(), get_snapshot_store().get_member, completer)
    return _adr_service


def get_adr_scheduler():
    global _adr_scheduler
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("adr_scheduler"):
        return injected
    if _adr_scheduler is None:
        from .adr.service import AdrScheduler

        _adr_scheduler = AdrScheduler(get_adr_service())
    return _adr_scheduler


def get_backtest_service():
    global _backtest_service
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("backtest_service"):
        return injected
    adr_service = dependencies.get("adr_service")
    if adr_service is not None:
        # Injected services (tests, embedders) get their own backtest facade so
        # a global instance never outlives them.
        from .adr.backtest import BacktestService

        return BacktestService(adr_service)
    if _backtest_service is None:
        from .adr.backtest import BacktestService

        _backtest_service = BacktestService(get_adr_service())
    return _backtest_service


class _InlineBacktestScheduler:
    """Runs a queued backtest inline (injected test/embedder services)."""

    def __init__(self, service):
        self.service = service

    def start(self):
        pass

    def close(self):
        pass

    def submit(self, run_id):
        return self.service.run(run_id)


def _submit_adr_backtest_run(service, run: dict) -> None:
    """Hand a queued run to the worker pool (inline when a test scheduler is injected)."""
    if run.get("status") != "queued":
        return
    scheduler = get_backtest_scheduler()
    submit = getattr(scheduler, "submit", None)
    if callable(submit):
        submit(run["id"])
    else:  # injected test schedulers may not implement backtests
        service.run(run["id"])


def get_backtest_scheduler():
    global _backtest_scheduler
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("backtest_scheduler"):
        return injected
    if dependencies.get("adr_service") is not None:
        return _InlineBacktestScheduler(get_backtest_service())
    if _backtest_scheduler is None:
        from .adr.backtest import BacktestScheduler

        service = get_backtest_service()
        workers = int(service.settings().get("max_concurrency") or 2)
        _backtest_scheduler = BacktestScheduler(service, workers=workers)
    return _backtest_scheduler


def _adr_member_id(snapshot_id: str, member_id: str) -> str:
    if member_id:
        return member_id
    snapshot = get_snapshot_store().get_snapshot(snapshot_id) if snapshot_id else None
    if snapshot is None:
        raise HTTPException(400, "snapshot_id or member_id is required")
    return snapshot.member_id


def _adr_member(snapshot_id: str, member_id: str):
    service = get_adr_service()
    try:
        return service.member(_adr_member_id(snapshot_id, member_id))
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


def get_api_explanation_batch_scheduler():
    global _api_explanation_batch_scheduler
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("api_explanation_batch_scheduler"):
        return injected
    if _api_explanation_batch_scheduler is None:
        from .application.api_explanation_batch_service import (
            ApiExplanationBatchScheduler,
            ApiExplanationBatchService,
        )
        from .application.api_explanation_status_service import ApiExplanationStatusService
        from .infrastructure.explanation_source import SnapshotExplanationSource

        captured = dict(dependencies)
        store = captured.get("explanation_snapshot_store") or get_explanation_snapshot_store()
        queries = captured.get("snapshot_query_service") or get_snapshot_query_service()
        source_loader = captured.get("explanation_source_loader") or SnapshotExplanationSource(queries)
        if captured.get("snapshot_runtime"):
            central = captured["snapshot_runtime"].store
        elif captured.get("snapshot_query_service"):
            central = None
        else:
            central = get_snapshot_runtime().store
        _api_explanation_batch_scheduler = ApiExplanationBatchScheduler(
            ApiExplanationBatchService(
                store, queries, lambda: _build_explanation_service(captured), central,
                status_service=ApiExplanationStatusService(store),
                source_loader=source_loader,
            )
        )
    return _api_explanation_batch_scheduler


def get_snapshot_retention_service():
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("snapshot_retention_service"):
        return injected
    from .application.snapshot_retention_service import SnapshotRetentionService
    runtime = get_snapshot_runtime()
    return SnapshotRetentionService(runtime.store, runtime.artifacts)


def _jsonable(value):
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


def _resource(value) -> dict:
    return _jsonable(asdict(value))


def _run_resource(service, run) -> dict:
    attempts = {item.id: _resource(item) for item in service.attempts(run.id)}
    result = _resource(run)
    for member in result["members"]:
        attempt_id = member.get("attempt_id")
        member["attempt"] = attempts.get(attempt_id)
    result["counts"] = {
        "total": len(result["members"]),
        "queued": sum(item["disposition"] == "queued" for item in result["members"]),
        "already_running": sum(
            item["disposition"] == "already_running" for item in result["members"]
        ),
    }
    return result


def _notify_analysis_scheduler() -> None:
    dependencies = _request_dependencies.get()
    if notify := dependencies.get("analysis_scheduler_notify"):
        notify()
    elif "analysis_run_service" not in dependencies:
        get_snapshot_runtime().notify()


# --- Repository snapshot runtime ---


@app.get("/api/scopes")
def list_analysis_scopes():
    return {"scopes": [_resource(item) for item in get_catalog_service().list_scopes()]}


@app.post("/api/scopes", status_code=201)
def create_analysis_scope(request: ScopeCreateRequest):
    try:
        return {"scope": _resource(get_catalog_service().create_scope(request.name))}
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@app.patch("/api/scopes/{scope_id}")
def update_analysis_scope(scope_id: str, request: ScopeUpdateRequest):
    try:
        return {"scope": _resource(get_catalog_service().rename_scope(scope_id, request.name))}
    except KeyError as error:
        raise HTTPException(404, "scope not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@app.delete("/api/scopes/{scope_id}")
def retire_analysis_scope(scope_id: str):
    try:
        return {"scope": _resource(get_catalog_service().retire_scope(scope_id))}
    except KeyError as error:
        raise HTTPException(404, "scope not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


def repository_index_state(registered_path: str) -> str:
    """Report what the console can actually claim about a registered path.

    The Home card is the surface that first earns the user's trust, so the
    state has to come from the filesystem rather than from a default.
    """
    path = Path(registered_path).expanduser()
    try:
        if not path.is_dir():
            return "missing"
        if not (path / ".git").exists():
            return "not_git"
        if not (path / ".codegraph" / "codegraph.db").is_file():
            return "no_index"
    except OSError:
        return "missing"
    return "ready"


def repository_snapshot_summary(store, member_id: str) -> dict | None:
    """Summarise the published snapshot so the console never claims more than it holds."""
    current = store.get_current_snapshot(member_id)
    if current is None:
        return None
    return {
        "id": current.id,
        "captured_at": current.captured_at,
        "dirty": bool(current.dirty),
        "completeness": current.analysis_completeness,
    }


@app.get("/api/scopes/{scope_id}/members")
def list_analysis_scope_members(scope_id: str):
    try:
        members = get_catalog_service().list_members(scope_id)
    except KeyError as error:
        raise HTTPException(404, "scope not found") from error
    store = get_snapshot_runtime().store
    payload = []
    for item in members:
        data = _resource(item)
        data["index_state"] = repository_index_state(item.registered_path)
        try:
            data["snapshot"] = repository_snapshot_summary(store, item.id)
            data["last_attempt"] = store.latest_attempt_for_member(item.id)
        except Exception:  # a broken row must read as unknown, never as success
            data["snapshot"] = None
            data["last_attempt"] = None
            data["status_error"] = True
        payload.append(data)
    return {"members": payload}


@app.get("/api/repository-members/preflight", include_in_schema=False)
def preflight_repository_path(path: str = Query("", min_length=1)):
    """Validate a path before it becomes a registration (Home add form)."""
    candidate = Path(path).expanduser()
    try:
        resolved = str(candidate.resolve())
    except OSError:
        resolved = str(candidate)
    if not candidate.is_dir():
        return {"path": resolved, "state": "missing", "ok": False}
    if not (candidate / ".git").exists():
        return {"path": resolved, "state": "not_git", "ok": False}
    if not (candidate / ".codegraph" / "codegraph.db").is_file():
        return {"path": resolved, "state": "no_index", "ok": True}
    return {"path": resolved, "state": "ready", "ok": True}


@app.post("/api/scopes/{scope_id}/members", status_code=201)
def create_repository_member(scope_id: str, request: RepositoryMemberCreateRequest):
    try:
        member = get_catalog_service().add_member(
            scope_id,
            request.display_name,
            request.registered_path,
            declared_aliases=tuple(request.declared_aliases),
            base_path=request.base_path,
        )
        return {"member": _resource(member)}
    except KeyError as error:
        raise HTTPException(404, "scope not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.patch("/api/repository-members/{member_id}")
def update_repository_member(member_id: str, request: RepositoryMemberUpdateRequest):
    try:
        member = get_catalog_service().update_member(
            member_id,
            display_name=request.display_name,
            registered_path=request.registered_path,
            declared_aliases=(
                None if request.declared_aliases is None
                else tuple(request.declared_aliases)
            ),
            base_path=request.base_path,
        )
        return {"member": _resource(member)}
    except KeyError as error:
        raise HTTPException(404, "repository member not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/repository-members/check", include_in_schema=False)
def check_repository_members(request: RepositoryMembersCheckRequest):
    """Check selected workspaces without syncing or creating a Snapshot."""
    from .infrastructure.workspace_input_scanner import WorkspaceInputScanner

    store = get_snapshot_runtime().store
    results = []
    for member_id in request.member_ids:
        member = store.get_member(member_id)
        if member is None:
            raise HTTPException(404, f"repository member not found: {member_id}")
        current = store.get_current_snapshot(member_id)
        if current is None:
            results.append({"member_id": member_id, "status": "unparsed", "source_changed": False,
                            "version_drift": False})
            continue
        try:
            observed = WorkspaceInputScanner(member.registered_path).scan()
            evidence = store.get_evidence(current.evidence_digest)
            changed = evidence is None or observed.source_digest != evidence.source_digest
            # The analyzer digest is part of a snapshot's identity, so a report
            # produced by older analyzer code is published but stale even when
            # the workspace itself did not move.
            from .application.repository_attempt_worker import ANALYZER_BUNDLE_DIGEST

            drift = current.analyzer_bundle_digest != ANALYZER_BUNDLE_DIGEST
            if changed:
                status = "source_changed"
            elif drift:
                status = "analyzer_outdated"
            else:
                status = "unchanged"
            results.append({"member_id": member_id, "status": status, "source_changed": changed,
                            "version_drift": drift, "snapshot_id": current.id,
                            "input_digest": observed.source_digest})
        except Exception as error:
            results.append({"member_id": member_id, "status": "check_failed",
                            "source_changed": False, "version_drift": False,
                            "error_code": type(error).__name__, "error_message": str(error)[:500]})
    return {"items": results}


@app.delete("/api/repository-members/{member_id}")
def retire_repository_member(member_id: str):
    try:
        member = get_catalog_service().retire_member(member_id)
        return {"member": _resource(member), "deleted_data": False}
    except KeyError as error:
        raise HTTPException(404, "repository member not found") from error


@app.post("/api/analysis-runs", status_code=202)
def create_analysis_run(request: AnalysisRunCreateRequest, response: Response):
    service = get_analysis_run_service()
    try:
        run = service.create_run(
            request.member_ids,
            external_context=request.external_context,
            tags=request.tags,
            idempotency_key=request.idempotency_key,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    response.headers["Location"] = f"/api/analysis-runs/{run.id}"
    _notify_analysis_scheduler()
    return {"run": _run_resource(service, run)}


@app.get("/api/analysis-runs/{run_id}")
def get_analysis_run(run_id: str):
    service = get_analysis_run_service()
    try:
        return {"run": _run_resource(service, service.get_run(run_id))}
    except KeyError as error:
        raise HTTPException(404, "analysis run not found") from error


@app.post("/api/analysis-runs/{run_id}/retry", status_code=202)
def retry_analysis_run(run_id: str, request: AnalysisRunRetryRequest, response: Response):
    service = get_analysis_run_service()
    try:
        run = service.retry_run(run_id, request.member_ids)
    except KeyError as error:
        raise HTTPException(404, "analysis run not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    response.headers["Location"] = f"/api/analysis-runs/{run.id}"
    _notify_analysis_scheduler()
    return {"run": _run_resource(service, run)}


@app.post("/api/analysis-runs/{run_id}/cancel")
def cancel_analysis_run(run_id: str):
    service = get_analysis_run_service()
    try:
        return {"run": _run_resource(service, service.cancel_run(run_id))}
    except KeyError as error:
        raise HTTPException(404, "analysis run not found") from error


@app.post("/api/analysis-runs/{run_id}/members/{member_id}/cancel")
def cancel_analysis_run_member(run_id: str, member_id: str):
    service = get_analysis_run_service()
    try:
        return {"run": _run_resource(service, service.cancel_member(run_id, member_id))}
    except KeyError as error:
        raise HTTPException(404, "analysis run or member not found") from error


@app.get("/api/repository-members/{member_id}/snapshots")
def list_repository_snapshots(member_id: str, cursor: str = Query(""), limit: int = Query(50, ge=1, le=200)):
    try:
        items = get_repository_snapshot_service().list_snapshots(member_id)
    except KeyError as error:
        raise HTTPException(404, "repository member not found") from error
    try:
        offset = int(cursor) if cursor else 0
    except ValueError as error:
        raise HTTPException(400, "invalid cursor") from error
    page = items[offset:offset + limit]
    next_cursor = str(offset + limit) if offset + limit < len(items) else None
    return {"items": [_resource(item) for item in page], "next_cursor": next_cursor}


@app.get("/api/repository-snapshots/{snapshot_id}")
def get_repository_snapshot(snapshot_id: str, include: str = Query(default="")):
    try:
        item = _resource(get_repository_snapshot_service().get_snapshot(snapshot_id))
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(410 if str(error) == "snapshot_gone" else 409, str(error)) from error
    if include != "facts":
        item.pop("facts", None)
    return {"snapshot": item}


@app.patch("/api/repository-snapshots/{snapshot_id}/metadata")
def update_repository_snapshot_metadata(snapshot_id: str, request: SnapshotMetadataRequest):
    try:
        item = get_repository_snapshot_service().update_metadata(
            snapshot_id,
            label=request.label,
            note=request.note,
            pinned=request.pinned,
            expected_version=request.metadata_version,
        )
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"snapshot": _resource(item)}


@app.post("/api/repository-snapshots/{snapshot_id}/deletion-preview", include_in_schema=False)
def preview_repository_snapshot_deletion(snapshot_id: str):
    try:
        return get_snapshot_retention_service().preview(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error


@app.delete("/api/repository-snapshots/{snapshot_id}", status_code=202, include_in_schema=False)
def delete_repository_snapshot(
    snapshot_id: str,
    response: Response,
    deletion_confirmation: str = Query(""),
    deletion_header: str = Header("", alias="X-Deletion-Confirmation"),
):
    try:
        result = get_snapshot_retention_service().delete(snapshot_id, deletion_header or deletion_confirmation)
        response.headers["Location"] = f"/api/repository-snapshots/{snapshot_id}/deletion"
        return {"job": result}
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except ValueError as error:
        status = 409 if str(error) in {"snapshot_protected", "invalid_deletion_confirmation"} else 400
        raise HTTPException(status, str(error)) from error


@app.post("/api/snapshot-retention/scavenge", include_in_schema=False)
def scavenge_snapshot_retention():
    return get_snapshot_retention_service().scavenge_orphans()


@app.post("/api/graph-views/current", status_code=201)
def create_current_graph_view(request: CurrentGraphViewRequest):
    try:
        view = get_graph_view_service().create_current(
            scope_ids=request.scope_ids, member_ids=request.member_ids
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"view": _resource(view)}


@app.get("/api/graph-views")
def list_graph_views():
    return {"views": [_resource(item) for item in get_graph_view_service().list_views()]}


@app.post("/api/graph-views", status_code=201)
def create_explicit_graph_view(request: ExplicitGraphViewRequest):
    from .domain.analysis_snapshot import GraphViewMember, ViewAvailability

    members = [
        GraphViewMember(
            member_id=item.member_id,
            ordinal=index,
            snapshot_id=item.snapshot_id,
            availability=ViewAvailability(item.availability),
            display_name=item.display_name or "",
            declared_aliases=tuple(item.declared_aliases),
            base_path=item.base_path,
        )
        for index, item in enumerate(request.members)
    ]
    try:
        view = get_graph_view_service().create_explicit(members)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"view": _resource(view)}


@app.get("/api/graph-views/{view_id}")
def get_graph_view(view_id: str):
    from .infrastructure.analysis_snapshot_sqlite import ViewExpiredError

    try:
        return {"view": _resource(get_graph_view_service().get(view_id))}
    except ViewExpiredError as error:
        raise HTTPException(410, "graph view expired") from error
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error


@app.post("/api/graph-views/{view_id}/pin")
def pin_graph_view(view_id: str, request: GraphViewPinRequest):
    from .infrastructure.analysis_snapshot_sqlite import ViewExpiredError
    try:
        view = get_graph_view_service().pin(view_id, label=request.label, note=request.note)
    except ViewExpiredError as error:
        raise HTTPException(410, "graph view expired") from error
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error
    except ValueError as error:
        raise HTTPException(410, str(error)) from error
    return {"view": _resource(view)}


@app.post("/api/graph-views/{view_id}/refresh", status_code=201, include_in_schema=False)
def refresh_graph_view(view_id: str):
    from .infrastructure.analysis_snapshot_sqlite import ViewExpiredError
    try:
        return {"view": _resource(get_graph_view_service().refresh(view_id))}
    except ViewExpiredError as error:
        raise HTTPException(410, "graph view expired") from error
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error


@app.get("/api/graph-views/{view_id}/export", include_in_schema=False)
def export_graph_view(view_id: str):
    from .infrastructure.analysis_snapshot_sqlite import ViewExpiredError
    try:
        return get_graph_view_service().export(view_id)
    except ViewExpiredError as error:
        raise HTTPException(410, "graph view expired") from error
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error


@app.post("/api/graph-views/{view_id}/artifact-jobs")
def create_graph_artifact_job(
    view_id: str, request: GraphArtifactJobCreateRequest, response: Response
):
    from .application.graph_artifact_service import GraphArtifactRequestError

    if request.artifact_kind != "topology" or request.params:
        raise HTTPException(422, "invalid_artifact_request")
    dependencies = _request_dependencies.get()
    if "graph_artifact_scheduler" in dependencies and dependencies.get("graph_artifact_scheduler") is None:
        raise HTTPException(503, "artifact_scheduler_unavailable")
    try:
        job = get_graph_artifact_service().create_job(
            view_id, request.artifact_kind, request.params
        )
    except KeyError as error:
        raise HTTPException(404, "view_not_found") from error
    except GraphArtifactRequestError as error:
        code = str(error)
        status = 410 if code in {"view_expired", "snapshot_gone"} else 409 if code in {"view_has_no_analyzable_members", "legacy_mixed_scope_view"} else 424 if code in {"snapshot_unavailable", "snapshot_artifact_corrupt"} else 422
        raise HTTPException(status, code) from error
    response.headers["Location"] = f"/api/graph-artifact-jobs/{job['id']}"
    scheduler = get_graph_artifact_scheduler()
    if scheduler is not None and hasattr(scheduler, "submit") and job.get("status") == "pending":
        scheduler.submit(job["id"])
    if job.get("status") == "completed":
        response.status_code = 200
        return _topology_artifact_delivery(view_id)
    else:
        response.status_code = 202
        response.headers["Retry-After"] = "2"
    return {
        "job_id": job["id"],
        "status": job.get("status", "pending"),
        "reused": bool(job.get("reused", False)),
        "status_url": f"/api/graph-artifact-jobs/{job['id']}",
        "retry_after_seconds": 2,
        "job": job,
    }


def _topology_artifact_delivery(view_id: str) -> dict[str, Any]:
    from .application.graph_artifact_service import GraphArtifactRequestError

    artifact_service = get_graph_artifact_service()
    try:
        cached = artifact_service.get(view_id, "topology", {})
    except KeyError as error:
        raise HTTPException(404, "view_not_found") from error
    except GraphArtifactRequestError as error:
        code = str(error)
        status = 410 if code == "view_expired" else 409 if code == "legacy_mixed_scope_view" else 424
        raise HTTPException(status, code) from error
    if cached is None:
        raise HTTPException(404, "artifact_not_generated")
    payload_json = cached.get("payload_json")
    if not payload_json and cached.get("payload_storage") == "artifact":
        try:
            # Hold a durable reader lease while opening the CAS directory so
            # a concurrent TTL/LRU sweep cannot remove metadata or payload
            # between the cache lookup and the digest/read operation.
            store = getattr(artifact_service, "store", None)
            lease_factory = getattr(store, "artifact_cache_reader", None)
            lease = (
                lease_factory(cached["cache_key_digest"])
                if callable(lease_factory) and cached.get("cache_key_digest")
                else nullcontext()
            )
            with lease:
                root = get_snapshot_runtime().artifacts.open(cached["artifact_key"])
                from .infrastructure.artifact_store_fs import directory_digest

                if directory_digest(root) != str(cached["artifact_key"]).removeprefix("sha256:"):
                    raise ValueError("artifact directory digest mismatch")
                payload_json = (root / "payload.json").read_text(encoding="utf-8")
        except (OSError, KeyError, ValueError, RuntimeError) as error:
            raise HTTPException(424, "snapshot_artifact_corrupt") from error
    try:
        payload = json.loads(payload_json) if payload_json else {}
    except json.JSONDecodeError as error:
        raise HTTPException(424, "snapshot_artifact_corrupt") from error
    if not isinstance(payload, dict):
        raise HTTPException(424, "snapshot_artifact_corrupt")
    expected_digest = cached.get("payload_digest")
    if expected_digest:
        from .domain.topology import canonical_digest

        digest_payload = dict(payload)
        digest_payload.pop("payload_digest", None)
        if canonical_digest(digest_payload) != expected_digest:
            raise HTTPException(424, "snapshot_artifact_corrupt")
    return {
        "view_id": view_id,
        "artifact_url": f"/api/graph-views/{view_id}/artifacts/topology",
        "payload_digest": cached.get("payload_digest"),
        "artifact": payload,
    }


@app.get("/api/graph-views/{view_id}/artifacts/topology")
def get_topology_artifact(view_id: str, response: Response):
    delivery = _topology_artifact_delivery(view_id)
    if delivery.get("payload_digest"):
        response.headers["ETag"] = f'"{delivery["payload_digest"]}"'
    return delivery


@app.get("/api/graph-views/{view_id}/artifacts/topology/history")
def get_topology_artifact_history(view_id: str, limit: int = Query(20, ge=1, le=100)):
    from .application.graph_artifact_service import GraphArtifactRequestError

    try:
        return {
            "view_id": view_id,
            "artifact_kind": "topology",
            "items": get_graph_artifact_service().history(view_id, "topology", limit=limit),
        }
    except KeyError as error:
        raise HTTPException(404, "view_not_found") from error
    except GraphArtifactRequestError as error:
        raise HTTPException(422, str(error)) from error


@app.get("/api/graph-artifact-jobs/{job_id}")
def get_graph_artifact_job_contract(job_id: str):
    from .application.graph_artifact_service import GraphArtifactRequestError

    try:
        job = get_graph_artifact_service().get_job(job_id)
    except KeyError as error:
        raise HTTPException(404, "job_not_found") from error
    except GraphArtifactRequestError as error:
        code = str(error)
        status = 410 if code == "view_expired" else 404
        raise HTTPException(status, code) from error
    return {"job": job}


@app.post("/api/graph-artifact-jobs/{job_id}/retry", status_code=202)
def retry_graph_artifact_job(job_id: str):
    from .application.graph_artifact_service import GraphArtifactRequestError

    try:
        job = get_graph_artifact_service().retry_job(job_id)
        scheduler = get_graph_artifact_scheduler()
        if scheduler is None and job.get("status") == "pending":
            raise HTTPException(503, "artifact_scheduler_unavailable")
        if scheduler is not None and job.get("status") == "pending":
            scheduler.submit(job["id"])
        return {"job": job}
    except KeyError as error:
        raise HTTPException(404, "job_not_found") from error
    except GraphArtifactRequestError as error:
        code = str(error)
        status = 410 if code == "view_expired" else 409 if code == "artifact_view_unavailable" else 422
        raise HTTPException(status, code) from error


@app.get("/api/graph-views/{view_id}/impact")
def query_graph_impact(
    view_id: str,
    member_id: str = Query(...),
    direction: str = Query("both"),
    max_depth: int = Query(5, ge=0, le=20),
    channels: str = Query("http,message,grpc"),
    include_resources: bool = Query(True),
    include_shared_resource_risks: bool = Query(False),
    include_candidates: bool = Query(False),
):
    from .application.graph_artifact_service import GraphArtifactRequestError
    from .application.topology_query_service import TopologyQueryError

    try:
        payload = _topology_artifact_delivery(view_id)["artifact"]
        return get_topology_query_service().impact(
            payload,
            member_id,
            direction=direction,
            max_depth=max_depth,
            channels=tuple(item for item in channels.split(",") if item),
            include_resources=include_resources,
            include_shared_resource_risks=include_shared_resource_risks,
            include_candidates=include_candidates,
            view_id=view_id,
        )
    except HTTPException:
        raise
    except (GraphArtifactRequestError, TopologyQueryError) as error:
        code = str(error)
        raise HTTPException(422, code) from error


@app.get("/api/graph-views/{view_id}/flow")
def query_graph_flow(
    view_id: str,
    member_id: str = Query(...),
    entry_id: str = Query(""),
    method: str = Query(""),
    path: str = Query(""),
    max_depth: int = Query(8, ge=0, le=20),
    max_nodes: int = Query(500, ge=1, le=5000),
    max_edges: int = Query(1000, ge=1, le=10000),
    channels: str = Query("http,message,grpc"),
    include_resources: bool = Query(False),
    include_candidates: bool = Query(False),
):
    from .application.topology_query_service import TopologyQueryError

    try:
        payload = _topology_artifact_delivery(view_id)["artifact"]
        return get_topology_query_service().flow(
            payload,
            member_id,
            entry_id=entry_id or None,
            method=method or None,
            path=path or None,
            max_depth=max_depth,
            max_nodes=max_nodes,
            max_edges=max_edges,
            channels=tuple(item for item in channels.split(",") if item),
            include_resources=include_resources,
            include_candidates=include_candidates,
            view_id=view_id,
        )
    except HTTPException:
        raise
    except TopologyQueryError as error:
        raise HTTPException(422, str(error)) from error


@app.get("/api/entities", include_in_schema=False)
def snapshot_entities(view_id: str = Query(...)):
    try:
        return get_snapshot_topology_service().entities(view_id)
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error


def get_llm_config_store() -> LLMConfigStore:
    dependencies = _request_dependencies.get()
    return dependencies.get("llm_config_store") or LLMConfigStore(
        codeevolution_data_dir() / "llm-config.json"
    )


def get_explanation_snapshot_store() -> ExplanationSnapshotStore:
    global _explanation_snapshot_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("explanation_snapshot_store"):
        return injected
    if _explanation_snapshot_store is None:
        path = codeevolution_data_dir() / "api-explanations.db"
        try:
            _explanation_snapshot_store = ExplanationSnapshotStore(path)
        except OSError:
            # SnapshotRuntime already has a writable fallback for managed
            # environments where ~/.codeevolution is read-only. Keep the
            # explanation DB in that same persistence boundary in that case.
            runtime = dependencies.get("snapshot_runtime") or globals().get("_snapshot_runtime")
            fallback_root = getattr(runtime, "data_root", None)
            if not fallback_root or Path(fallback_root) == path.parent:
                raise
            _explanation_snapshot_store = ExplanationSnapshotStore(Path(fallback_root) / "api-explanations.db")
    return _explanation_snapshot_store


def get_rule_map_review_store() -> RuleMapReviewStore:
    global _rule_map_review_store
    dependencies = _request_dependencies.get()
    if injected := dependencies.get("rule_map_review_store"):
        return injected
    if _rule_map_review_store is None:
        _rule_map_review_store = RuleMapReviewStore(
            codeevolution_data_dir() / "rule-map.db"
        )
    return _rule_map_review_store


def get_knowledge_service(repo: str = "") -> tuple[KnowledgeService, bool]:
    """Return a knowledge service and whether the caller owns its lifecycle."""
    dependencies = _request_dependencies.get()
    if factory := dependencies.get("knowledge_service_factory"):
        return factory(repo), True
    if injected := dependencies.get("knowledge_service"):
        return injected, False

    raise HTTPException(400, "snapshot_id or view_id is required")

    if not repo:
        repos = list_repos()
        if not repos:
            raise HTTPException(400, "No repos registered. Register a repo first.")
        repo = repos[0]["name"]

    entry = get_repo(repo)
    if not entry:
        raise HTTPException(404, f"Repo '{repo}' not found")
    services = []
    missing = []
    for member in repository_members(entry):
        codegraph_db = Path(member["path"]) / ".codegraph" / "codegraph.db"
        if not codegraph_db.exists():
            missing.append(member.get("name") or Path(member["path"]).name)
            continue
        services.append(
            (
                member.get("name") or Path(member["path"]).name,
                KnowledgeService.from_codegraph(str(codegraph_db)),
                member["path"],
            )
        )
    if missing:
        for _, service, _path in services:
            service.close()
        raise HTTPException(
            409,
            f"CodeGraph database not found for: {', '.join(missing)}. Run codegraph init first.",
        )
    if len(services) == 1:
        return services[0][1], True
    return GroupedKnowledgeService(services), True


# --- Repo management ---


@app.get("/api/repos")
def api_list_repos():
    repos = list_repos()
    result = []
    for r in repos:
        entry = {
            "name": r["name"],
            "path": r["path"],
            "repositories": repository_members(r),
        }
        result.append(entry)
    return {"repos": result}


@app.post("/api/repos/register")
def api_register_repo(name: str = Query(...), path: str = Query(...)):
    try:
        entry = register_repo(name, path)
        return {"ok": True, "repo": entry}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/repos/{name}")
def api_unregister_repo(name: str):
    """Remove a logical service registration without deleting repository data."""
    if not get_repo(name):
        raise HTTPException(404, f"Repo '{name}' not found")
    if store := _stores.pop(name, None):
        store.close()
    unregister_repo(name)
    return {"ok": True, "name": name, "deleted_data": False}


@app.get("/api/repos/{name}/members")
def api_list_members(name: str):
    """List all physical repo members under a logical service."""
    entry = get_repo(name)
    if not entry:
        raise HTTPException(404, f"Repo '{name}' not found")
    return {"members": repository_members(entry)}


class AddMemberRequest(BaseModel):
    path: str = Field(min_length=1, max_length=2000)


@app.post("/api/repos/{name}/members")
def api_add_member(name: str, request: AddMemberRequest):
    """Add a physical repo to an existing logical service."""
    entry = get_repo(name)
    if not entry:
        raise HTTPException(404, f"Repo '{name}' not found")
    try:
        updated = register_repo(name, request.path)
        return {"ok": True, "repo": updated}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@app.delete("/api/repos/{name}/members")
def api_remove_member(name: str, path: str = Query(..., min_length=1)):
    """Remove a physical repo from a logical service."""
    if not get_repo(name):
        raise HTTPException(404, f"Repo '{name}' not found")
    try:
        result = unregister_member(name, path)
        if result is None:
            # Last member removed → service deleted
            if store := _stores.pop(name, None):
                store.close()
            return {"ok": True, "name": name, "deleted_service": True}
        return {"ok": True, "repo": result}
    except ValueError as exc:
        raise HTTPException(400, str(exc))


# --- Architecture layers ---

_LAYERS_WRITE_FIELDS = ("version", "layers", "rules", "generated", "evidence", "ratchet")


def _layers_repo_root(snapshot_id: str) -> Path:
    """Resolve the checkout that owns a snapshot's single layer declaration."""
    store = get_snapshot_store()
    snapshot = store.get_snapshot(snapshot_id)
    if snapshot is None:
        raise HTTPException(404, "repository snapshot not found")
    member = store.get_member(snapshot.member_id)
    if member is None:
        raise HTTPException(404, "repository member not found")
    root = Path(member.registered_path).expanduser()
    if not root.is_dir():
        raise HTTPException(409, f"repository checkout not found: {root}")
    return root


def _layers_graph(snapshot_id: str):
    """Open the snapshot's frozen CodeGraph so checks match the shown facts."""
    try:
        handle = get_snapshot_query_service().open(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(410 if str(error) == "snapshot_gone" else 409, str(error)) from error
    return handle


def _layers_paths(repo_path: Path) -> tuple[Path, Path]:
    from .analysis.knowledge.layer_config import BASELINE_RELPATH, CONFIG_RELPATH

    return repo_path / CONFIG_RELPATH, repo_path / BASELINE_RELPATH


def _write_layers_file(target: Path, payload: dict[str, Any]) -> None:
    """Atomically replace the declaration so a half-written file is never read."""
    from .platform import atomic_replace

    target.parent.mkdir(parents=True, exist_ok=True)
    staged = target.with_name(f".{target.name}.tmp")
    staged.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    atomic_replace(staged, target)


def _layers_config_view(config) -> dict[str, Any]:
    payload = config.to_dict()
    payload["origin"] = config.origin
    payload["strict"] = config.strict
    return payload


def _layers_violation_rows(items) -> list[dict[str, Any]]:
    return [
        {
            "source": item.source_name,
            "source_file": item.source_file,
            "source_layer": item.source_layer,
            "target": item.target_name,
            "target_file": item.target_file,
            "target_layer": item.target_layer,
            "call_line": item.call_line,
        }
        for item in items
    ]


def _layers_report(report: dict[str, Any], config) -> dict[str, Any]:
    """Shape a ``LayerConfigService.check`` report for the console."""
    return {
        "origin": config.origin,
        "total": report["total"],
        "baselined": report["baseline"],
        "new_count": len(report["new"]),
        "groups": [
            {
                "from": group["from"],
                "to": group["to"],
                "count": group["count"],
                "items": _layers_violation_rows(group["items"]),
            }
            for group in report["groups"]
        ],
    }


def _layers_document_or_default(config_path: Path):
    """Return ``(config, document, exists)`` for a repository's declaration.

    The document is served verbatim when the file exists so the console editor
    shows exactly what is on disk, including generation evidence.
    """
    from .analysis.knowledge.layer_config import builtin_layers_config, load_layers_config

    if not config_path.exists():
        config = builtin_layers_config()
        return config, _layers_config_view(config), False
    config = load_layers_config(config_path)
    document = json.loads(config_path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        document = _layers_config_view(config)
    return config, document, True


def _layers_check_under(snapshot_id: str, config) -> dict[str, Any]:
    """Check one declaration against the snapshot graph without writing files."""
    from .application.layer_config_service import LayerConfigService

    repo_path = _layers_repo_root(snapshot_id)
    _config_path, baseline_path = _layers_paths(repo_path)
    from .application.layer_config_service import read_baseline

    with _layers_graph(snapshot_id) as handle:
        report = LayerConfigService(handle.graph).check(config, read_baseline(baseline_path))
    return _layers_report(report, config)


@app.get("/api/repository-snapshots/{snapshot_id}/source")
def api_snapshot_source(
    snapshot_id: str,
    path: str = Query(..., min_length=1),
    line: int = Query(0, ge=0),
    context: int = Query(12, ge=0, le=200),
):
    """Serve one manifest-listed source file so a violation can open its code.

    Only files frozen into the snapshot manifest are readable, so a layer
    violation can never turn this route into arbitrary filesystem access.
    Without ``line`` the whole file is returned (bounded); with ``line`` a
    window of ``context`` lines around it is returned along with the offset.
    """
    from .text_encoding import decode_text_bytes

    try:
        handle = get_snapshot_query_service().open(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(410 if str(error) == "snapshot_gone" else 409, str(error)) from error
    with handle:
        raw = handle.sources.read_bytes(path)
    if raw is None:
        raise HTTPException(404, "source file is not part of this snapshot")
    text, encoding = decode_text_bytes(raw)
    lines = text.splitlines()
    start, end = 1, len(lines)
    if line:
        edge = max(context, 1)
        start = max(1, line - edge)
        end = min(len(lines), line + edge)
        window = lines[start - 1 : end]
    else:
        window = lines[:2000]
        end = min(len(lines), 2000)
    return {
        "snapshot_id": snapshot_id,
        "path": path,
        "encoding": encoding,
        "total_lines": len(lines),
        "start_line": start,
        "end_line": end,
        "truncated": end < len(lines),
        "content": "\n".join(window),
    }


@app.get("/api/repository-snapshots/{snapshot_id}/layers")
def api_get_layers(snapshot_id: str):
    """Read the declaration the snapshot's repository owns, or the built-in default."""
    from .application.layer_config_service import read_baseline

    repo_path = _layers_repo_root(snapshot_id)
    config_path, baseline_path = _layers_paths(repo_path)
    try:
        config, document, exists = _layers_document_or_default(config_path)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return {
        "snapshot_id": snapshot_id,
        "repo_path": str(repo_path),
        "config_path": str(config_path),
        "baseline_path": str(baseline_path),
        "exists": exists,
        "baseline_pairs": len(read_baseline(baseline_path)),
        "config": document,
    }


class LayersWriteRequest(BaseModel):
    config: dict[str, Any]


@app.put("/api/repository-snapshots/{snapshot_id}/layers")
def api_put_layers(snapshot_id: str, request: LayersWriteRequest, check: bool = Query(True)):
    """Validate and persist an edited declaration, keeping generation metadata.

    Saving immediately re-checks the new declaration against the snapshot graph
    (``check=false`` skips it) so the console can show the effect of an edit
    without a second round-trip or a re-analysis.
    """
    from .analysis.knowledge.layer_config import LayerConfig

    repo_path = _layers_repo_root(snapshot_id)
    config_path, _baseline_path = _layers_paths(repo_path)
    try:
        config = LayerConfig.from_dict(request.config, origin=str(config_path))
    except ValueError as error:
        raise HTTPException(400, str(error))
    payload = {
        key: value for key, value in request.config.items() if key in _LAYERS_WRITE_FIELDS
    }
    payload["version"] = config.to_dict()["version"]
    payload["layers"] = config.to_dict()["layers"]
    payload["rules"] = config.to_dict()["rules"]
    _write_layers_file(config_path, payload)
    result: dict[str, Any] = {
        "ok": True,
        "config_path": str(config_path),
        "config": _layers_config_view(config),
    }
    if check:
        result["check"] = _layers_check_under(snapshot_id, config)
    return result


@app.post("/api/repository-snapshots/{snapshot_id}/layers/init")
def api_init_layers(snapshot_id: str, write: bool = Query(False)):
    """Derive a declaration from the snapshot graph; writes only when asked."""
    from .application.layer_config_service import LayerConfigService

    repo_path = _layers_repo_root(snapshot_id)
    config_path, _baseline_path = _layers_paths(repo_path)
    with _layers_graph(snapshot_id) as handle:
        generated = LayerConfigService(handle.graph).generate()
    if write:
        _write_layers_file(config_path, generated)
    return {"ok": True, "config_path": str(config_path), "written": write, "generated": generated}


class LayersCheckRequest(BaseModel):
    config: dict[str, Any] | None = None


@app.post("/api/repository-snapshots/{snapshot_id}/layers/check")
def api_check_layers(snapshot_id: str, request: LayersCheckRequest | None = None):
    """Check the snapshot graph against the saved declaration or an unsaved draft."""
    from .analysis.knowledge.layer_config import LayerConfig

    repo_path = _layers_repo_root(snapshot_id)
    config_path, baseline_path = _layers_paths(repo_path)
    try:
        if request and request.config:
            config = LayerConfig.from_dict(request.config, origin="draft")
        else:
            config, _document, _exists = _layers_document_or_default(config_path)
    except ValueError as error:
        raise HTTPException(400, str(error))
    return _layers_check_under(snapshot_id, config)


class LayersBaselineRequest(BaseModel):
    config: dict[str, Any] | None = None
    pairs: list[list[str]] | None = None
    remove: list[list[str]] | None = None


@app.post("/api/repository-snapshots/{snapshot_id}/layers/baseline")
def api_baseline_layers(snapshot_id: str, request: LayersBaselineRequest | None = None):
    """Accept violations into the baseline, or remove explicit pairs from it.

    With no ``pairs`` every current violation is grandfathered; ``pairs`` adds
    exactly those ``[source_file, target_file]`` entries and ``remove`` drops
    them again, so the console can grandfather one row at a time.
    """
    from .analysis.knowledge.layer_config import LayerConfig
    from .application.layer_config_service import (
        LayerConfigService,
        read_baseline,
        write_baseline,
        write_baseline_pairs,
    )

    if request and request.pairs is not None and request.remove is not None:
        raise HTTPException(400, "pairs and remove are mutually exclusive")

    repo_path = _layers_repo_root(snapshot_id)
    config_path, baseline_path = _layers_paths(repo_path)
    try:
        if request and request.config:
            config = LayerConfig.from_dict(request.config, origin="draft")
        else:
            config, _document, _exists = _layers_document_or_default(config_path)
    except ValueError as error:
        raise HTTPException(400, str(error))

    if request and request.pairs is not None:
        entries = [tuple(pair) for pair in request.pairs if len(pair) == 2]
        count = write_baseline_pairs(baseline_path, {*read_baseline(baseline_path), *entries})
    elif request and request.remove is not None:
        entries = [tuple(pair) for pair in request.remove if len(pair) == 2]
        count = write_baseline_pairs(baseline_path, set(read_baseline(baseline_path)) - set(entries))
    else:
        with _layers_graph(snapshot_id) as handle:
            report = LayerConfigService(handle.graph).check(config, read_baseline(baseline_path))
        count = write_baseline(baseline_path, report["known"] + report["new"])
    return {"ok": True, "baseline_path": str(baseline_path), "pairs": count}


# --- Public interface exclusion policy ---


def _interface_policy_path(snapshot_id: str) -> Path:
    from .analysis.knowledge.interface_policy import config_path_for

    return config_path_for(_layers_repo_root(snapshot_id))


def _interface_policy_view(policy) -> dict[str, Any]:
    document = policy.to_dict()
    document["origin"] = policy.origin
    return document


def _interface_policy_preview(snapshot_id: str, policy) -> dict[str, Any]:
    """Recompute the surface under a policy without persisting anything."""
    service = get_snapshot_query_service()
    with service.open(snapshot_id) as handle:
        from .knowledge import KnowledgeExtractor

        extractor = KnowledgeExtractor(handle.graph, handle.sources)
        entries = extractor.extract_interface_contract(policy)
    return {
        "entry_count": len(entries),
        "file_count": len({item["file_path"] for item in entries}),
        "entries": [
            {
                "name": item.get("name") or "",
                "qualified_name": item.get("qualified_name") or "",
                "kind": item.get("kind") or "",
                "file_path": item.get("file_path") or "",
                "line": item.get("line") or 0,
                "language": item.get("language") or "",
            }
            for item in entries[:200]
        ],
        "truncated": len(entries) > 200,
    }


@app.get("/api/repository-snapshots/{snapshot_id}/interface-policy")
def api_get_interface_policy(snapshot_id: str):
    """Read the exclusion policy the snapshot was analysed under.

    The declaration is frozen into the snapshot facts, so this reports what
    actually produced the published surface rather than what the checkout says
    today.  ``config_path`` is where an edit would be written.
    """
    from .analysis.knowledge.interface_policy import InterfacePolicy, builtin_policy

    repo_path = _layers_repo_root(snapshot_id)
    config_path = _interface_policy_path(snapshot_id)
    snapshot = get_snapshot_store().get_snapshot(snapshot_id)
    if snapshot is None:
        raise HTTPException(404, "repository snapshot not found")
    facts = snapshot.facts or {}
    frozen = facts.get("interface_policy")
    try:
        policy = (
            InterfacePolicy.from_dict(frozen, origin="snapshot")
            if isinstance(frozen, dict)
            else builtin_policy()
        )
    except ValueError:
        policy = builtin_policy()
    return {
        "snapshot_id": snapshot_id,
        "repo_path": str(repo_path),
        "config_path": str(config_path),
        "exists": config_path.is_file(),
        "policy": _interface_policy_view(policy),
    }


class InterfacePolicyWriteRequest(BaseModel):
    policy: dict[str, Any]
    preview: bool = False


@app.put("/api/repository-snapshots/{snapshot_id}/interface-policy")
def api_put_interface_policy(snapshot_id: str, request: InterfacePolicyWriteRequest):
    """Validate, optionally preview, then persist an edited exclusion policy.

    ``preview=true`` only recomputes the surface with the draft and writes
    nothing, so the console can show the effect of an edit before saving.
    Saving writes ``.codeevolution/interface.json``; the next analysis run
    freezes it into a new snapshot (the policy joins the rules digest, so an
    edit invalidates snapshot reuse instead of silently changing history).
    """
    from .analysis.knowledge.interface_policy import (
        InterfacePolicy,
        write_policy,
    )

    config_path = _interface_policy_path(snapshot_id)
    try:
        policy = InterfacePolicy.from_dict(request.policy, origin=str(config_path))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    result: dict[str, Any] = {
        "ok": True,
        "config_path": str(config_path),
        "policy": _interface_policy_view(policy),
    }
    if request.preview:
        result["preview"] = _interface_policy_preview(snapshot_id, policy)
        result["saved"] = False
        return result
    write_policy(config_path, policy)
    result["saved"] = True
    result["preview"] = _interface_policy_preview(snapshot_id, policy)
    return result


@app.get("/api/repository-snapshots/{snapshot_id}/interface-policy/defaults")
def api_interface_policy_defaults(snapshot_id: str):
    """The built-in defaults, so the console can offer a reset."""
    from .analysis.knowledge.interface_policy import builtin_policy

    return {"snapshot_id": snapshot_id, "policy": _interface_policy_view(builtin_policy())}


# --- Scoped API routes ---


@app.get("/api/llm-status")
def llm_status():
    from .semantic.config import get_llm_config_status

    return get_llm_config_status()


@app.get("/api/acp-providers")
def get_acp_providers():
    """Preset ACP agents for the Web console; one code entry feeds every UI."""
    return {"providers": provider_catalog()}


@app.get("/api/llm-config")
def get_llm_settings():
    from .semantic.config import get_environment_llm_config, get_llm_provider

    environment = get_environment_llm_config()
    stored = get_llm_config_store().load()
    effective = environment or stored
    provider = get_llm_provider(effective)
    response = {
        "available": effective is not None,
        "source": "environment" if environment else ("page" if stored else "none"),
        "provider": provider,
        "model": effective.get("model", "") if effective else "",
        "api_base": effective.get("api_base", "") if effective else "",
        "disable_thinking": bool(effective and effective.get("disable_thinking", True)),
        "disable_ssl_verification": bool(
            effective and effective.get("disable_ssl_verification", False)
        ),
        "context_window": (effective or {}).get("context_window"),
        "max_output_tokens": (effective or {}).get("max_output_tokens"),
        "api_key_configured": bool(effective and effective.get("api_key")),
        "stored_configured": stored is not None,
        "environment_override": environment is not None,
    }
    if provider == "acp" and effective:
        response.update(
            {
                "acp_provider": effective.get("acp_provider", ""),
                "acp_command": effective.get("acp_command", ""),
                "acp_cwd": effective.get("acp_cwd", ""),
                "acp_permission_policy": effective.get(
                    "acp_permission_policy", "deny"
                ),
                "acp_timeout_seconds": effective.get("acp_timeout_seconds", 300),
                "acp_idle_timeout_seconds": effective.get(
                    "acp_idle_timeout_seconds", 300
                ),
            }
        )
    return response


@app.put("/api/llm-config")
def save_llm_settings(request: LLMConfigRequest):
    store = get_llm_config_store()
    current = store.load() or {}
    api_key = (request.api_key or "").strip() or current.get("api_key", "")

    # 字段省略 => 保留现值；显式传 null => 清除（context_window / max_output_tokens）。
    provided = request.model_fields_set

    def keep_or_take(field: str, fallback):
        return getattr(request, field) if field in provided else fallback

    try:
        payload = {
            "provider": keep_or_take(
                "provider", current.get("provider") or "openai"
            ),
            "model": keep_or_take("model", current.get("model", "")),
            "api_base": keep_or_take("api_base", current.get("api_base", "")),
            "api_key": api_key,
        }
        for field in (
            "disable_thinking",
            "disable_ssl_verification",
            "context_window",
            "max_output_tokens",
            "acp_provider",
            "acp_command",
            "acp_cwd",
            "acp_permission_policy",
            "acp_timeout_seconds",
            "acp_idle_timeout_seconds",
        ):
            if field in provided or field in current:
                payload[field] = keep_or_take(field, current.get(field))
        saved = store.save(payload)
    except (OSError, ValueError) as error:
        if isinstance(error, OSError):
            raise HTTPException(500, "LLM 配置保存失败，请检查数据目录权限") from error
        raise HTTPException(400, str(error)) from error
    return {"ok": True, "api_key_configured": bool(saved.get("api_key"))}


@app.delete("/api/llm-config")
def delete_llm_settings():
    return {"ok": True, "deleted": get_llm_config_store().delete()}


@app.post("/api/llm-config/test")
def test_llm_settings():
    from .semantic.client import build_llm_client
    from .semantic.config import get_llm_config, get_llm_provider

    config = get_llm_config()
    if not config:
        raise HTTPException(409, "请先保存 LLM 配置")
    # Reasoning models spend tokens on reasoning_content before emitting
    # content; an 8-token budget is consumed entirely by reasoning, yielding
    # an empty content. 128 tokens gives the probe headroom to actually answer.
    provider = get_llm_provider(config)
    content = build_llm_client(config).complete("Reply with exactly: OK", 128, 0)
    if not content:
        raise HTTPException(502, "LLM 未返回内容，请检查模型与服务地址")
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict) and parsed.get("error"):
        raise HTTPException(502, f"连接失败：{parsed['error']}")
    # An ACP adapter reports auth/provider failures as ordinary assistant text
    # ("Missing environment variable: ..."), so a non-empty reply alone is not
    # proof the agent can answer.  The probe asks for exactly "OK".
    if provider == "acp" and "OK" not in content.upper():
        raise HTTPException(
            502,
            "ACP Agent 未返回预期回复，请检查其登录/凭据与模型配置："
            + content.strip()[:800],
        )
    return {
        "ok": True,
        "message": "连接成功",
        "model": config.get("model", ""),
        "provider": provider,
    }


@app.get("/api/knowledge")
def get_knowledge_report(
    snapshot_id: str = Query("", min_length=0),
    view_id: str = Query("", min_length=0),
    section: str | None = Query(None),
    complete: bool = Query(False),
    # Compatibility is deliberately limited to an explicitly injected test/
    # embedding service; production never falls back to a live repo.
    repo: str = Query(""),
    include_llm: bool = Query(False),
):
    """Project immutable knowledge facts; never access a registered checkout."""
    if not isinstance(snapshot_id, str):  # direct Python compatibility calls
        snapshot_id = ""
    injected = _request_dependencies.get().get("knowledge_service")
    if not snapshot_id and injected is not None:
        return injected.report(include_llm=include_llm)
    if not snapshot_id:
        if view_id:
            try:
                return get_snapshot_query_service().view_knowledge(view_id)
            except KeyError as error:
                raise HTTPException(404, "graph view not found") from error
            except ValueError as error:
                raise HTTPException(409, str(error)) from error
        raise HTTPException(400, "snapshot_id is required")
    try:
        if complete and section == "api":
            report = {"api_contract": get_snapshot_query_service().api_contract(snapshot_id)}
        else:
            report = get_snapshot_query_service().knowledge(snapshot_id, section=section)
        job = get_snapshot_store().get_llm_knowledge_job(snapshot_id)
        if job is not None:
            report = {**report, "llm_job": job}
            if section is None and job["status"] == "completed" and isinstance(job.get("result"), dict):
                report.update(job["result"])
        return report
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error


@app.get("/api/rule-map")
def get_rule_map(snapshot_id: str = Query(..., min_length=1)):
    """Deterministic interface -> group -> service rule map for one snapshot."""
    from .application.rule_map_service import RuleMapService

    try:
        return RuleMapService(
            get_snapshot_query_service(),
            get_explanation_snapshot_store(),
            get_rule_map_review_store(),
        ).build(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error


@app.get("/api/rule-map/cross-service")
def get_cross_service_rule_map(view_id: str = Query(..., min_length=1)):
    """Compose cross-service rules along a generated topology artifact."""
    from .application.cross_service_rule_service import CrossServiceRuleService

    service = CrossServiceRuleService(
        get_snapshot_query_service(),
        get_explanation_snapshot_store(),
        get_rule_map_review_store(),
        get_graph_artifact_service(),
    )
    try:
        return service.build(view_id)
    except KeyError as error:
        raise HTTPException(404, "view not found") from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/rule-map/snapshot")
def save_rule_map_snapshot(request: RuleMapSaveRequest):
    """Persist the current deterministic rule map (atoms + digest + payload)."""
    from .application.rule_map_service import RuleMapService

    store = get_rule_map_review_store()
    try:
        payload = RuleMapService(
            get_snapshot_query_service(), get_explanation_snapshot_store(), store
        ).build(request.repository_snapshot_id)
        saved = store.save_map(request.repository_snapshot_id, payload)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {**saved, "summary": payload.get("summary") or {}}


@app.get("/api/rule-map/saved")
def get_saved_rule_map(repository_snapshot_id: str = Query(..., min_length=1)):
    """Return the latest explicitly saved rule map for one snapshot."""
    saved = get_rule_map_review_store().latest_map(repository_snapshot_id)
    if saved is None:
        raise HTTPException(404, "no saved rule map")
    return {"repository_snapshot_id": repository_snapshot_id, **saved}


@app.get("/api/rule-map/atoms")
def list_rule_atoms(
    repository_snapshot_id: str = Query(..., min_length=1),
    surface: str = Query(""),
):
    """Return persisted rule atoms for auditing/diffing."""
    return {
        "repository_snapshot_id": repository_snapshot_id,
        "atoms": get_rule_map_review_store().list_atoms(repository_snapshot_id, surface),
    }


@app.post("/api/rule-map/service/synthesize")
def synthesize_rule_map_service(request: RuleMapSaveRequest, surface: str = Query("all")):
    """Synthesize service-level rules that cite existing rule atoms."""
    from .application.rule_map_service import RuleMapService

    service = RuleMapService(
        get_snapshot_query_service(),
        get_explanation_snapshot_store(),
        get_rule_map_review_store(),
    )
    try:
        return service.synthesize_service(request.repository_snapshot_id, surface)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/rule-map/merge-candidates/{candidate_id}/merge")
def merge_rule_map_candidate(candidate_id: str, request: RuleMapSaveRequest):
    """Generate a canonical merge suggestion that cites both source atoms."""
    from .application.rule_map_service import RuleMapService

    service = RuleMapService(
        get_snapshot_query_service(),
        get_explanation_snapshot_store(),
        get_rule_map_review_store(),
    )
    try:
        return service.merge_candidate(request.repository_snapshot_id, candidate_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(409, str(error)) from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.patch("/api/rule-map/conflicts/{conflict_id}")
def update_rule_map_conflict(conflict_id: str, request: RuleConflictStatusRequest):
    """Persist a reviewer decision for one detected rule conflict."""
    try:
        return get_rule_map_review_store().set_status(
            request.repository_snapshot_id, conflict_id, request.status, request.note
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error


@app.post("/api/knowledge", status_code=202)
def start_llm_knowledge_extraction(request: KnowledgeExtractionRequest):
    """Start or reuse the durable Phase 3 extraction job for a snapshot."""
    from .semantic.config import get_llm_config

    if not get_llm_config():
        raise HTTPException(409, "请先在 LLM 设置中配置模型和 API Key")
    store = get_snapshot_store()
    if store.get_snapshot(request.snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    try:
        job = store.create_llm_knowledge_job(request.snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    get_llm_knowledge_scheduler().submit(job["id"])
    return {"job": job}


# ── ADR generation ──


@app.get("/api/adr/prompts")
def list_adr_prompts(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
):
    mid = _adr_member_id(snapshot_id, member_id)
    try:
        return get_adr_service().prompts(mid)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.get("/api/adr/mapping")
def adr_source_mapping(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
):
    mid = _adr_member_id(snapshot_id, member_id)
    return get_adr_service().source_mapping(mid)


@app.put("/api/adr/prompts")
def save_adr_prompt(request: AdrPromptRequest):
    mid = _adr_member_id(request.snapshot_id, request.member_id)
    service = get_adr_service()
    try:
        prompt = service.save_prompt(mid, request.source_kind, request.prompt_text)
        return {"prompt": prompt, "kinds": service.prompts(mid)["kinds"]}
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.delete("/api/adr/prompts")
def reset_adr_prompt(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
    source_kind: str = Query(..., pattern="^(commit|file|text|triage|backtest)$"),
):
    mid = _adr_member_id(snapshot_id, member_id)
    service = get_adr_service()
    try:
        reset = service.reset_prompt(mid, source_kind)
        return {"reset": reset, "kinds": service.prompts(mid)["kinds"]}
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.get("/api/adr/commits")
def list_adr_commits(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
    since: str = Query("", max_length=100),
    until: str = Query("", max_length=100),
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    include_merges: bool = Query(True),
    stage: str = Query("", max_length=40),
    candidate: str = Query("", max_length=20),
    reason: str = Query("", max_length=20),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    member = _adr_member(snapshot_id, member_id)
    try:
        return get_adr_service().list_commits(
            member,
            since=since,
            until=until,
            offset=offset,
            limit=limit,
            include_merges=include_merges,
            stage=stage,
            candidate=candidate,
            reason=reason,
            order=order,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/commits/scan")
def scan_adr_commits(request: AdrCommitScanRequest):
    member = _adr_member(request.snapshot_id, request.member_id)
    try:
        return get_adr_service().scan_commits(
            member,
            since=request.since,
            until=request.until,
            offset=request.offset,
            limit=request.limit,
            include_merges=request.include_merges,
            refresh=request.refresh,
            stage=request.stage,
            candidate=request.candidate,
            reason=request.reason,
            order=request.order,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/commits/{sha}/override")
def override_adr_commit(sha: str, request: AdrCommitOverrideRequest):
    member = _adr_member(request.snapshot_id, request.member_id)
    try:
        return get_adr_service().override_commit(
            member,
            sha,
            action=request.action,
            reason=request.reason,
            actor=request.actor,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/generations/batch", status_code=202)
def create_adr_batch(request: AdrBatchGenerationRequest):
    member = _adr_member(request.snapshot_id, request.member_id)
    try:
        batch = get_adr_service().batch_generate(member, request.commits, force=request.force)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error
    scheduler = get_adr_scheduler()
    for generation in batch["generations"]:
        if generation["status"] == "queued":
            scheduler.submit(generation["id"])
    return batch


@app.get("/api/adr/template")
def get_adr_template(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
):
    mid = _adr_member_id(snapshot_id, member_id)
    return get_adr_service().template(mid)


@app.put("/api/adr/template")
def save_adr_template(request: AdrTemplateRequest):
    mid = _adr_member_id(request.snapshot_id, request.member_id)
    service = get_adr_service()
    try:
        template = service.save_template(mid, request.template_text)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error
    return {"template": template, **service.template(mid)}


@app.delete("/api/adr/template")
def reset_adr_template(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
):
    mid = _adr_member_id(snapshot_id, member_id)
    service = get_adr_service()
    reset = service.reset_template(mid)
    return {"reset": reset, **service.template(mid)}


@app.post("/api/adr/generations", status_code=202)
def create_adr_generation(request: AdrGenerationRequest):
    member = _adr_member(request.snapshot_id, request.member_id)
    service = get_adr_service()
    try:
        generation = service.create_generation(member, request.source.model_dump(), force=request.force)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error
    if generation["status"] == "queued":
        get_adr_scheduler().submit(generation["id"])
    return {"generation": generation}


@app.post("/api/adr/history", status_code=202)
def create_adr_history(request: AdrHistoryRequest):
    member = _adr_member(request.snapshot_id, request.member_id)
    service = get_adr_service()
    try:
        batch = service.start_history(
            member,
            since=request.since,
            until=request.until,
            limit=request.limit,
            include_merges=request.include_merges,
            force=request.force,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error
    scheduler = get_adr_scheduler()
    for generation in batch["generations"]:
        if generation["status"] == "queued":
            scheduler.submit(generation["id"])
    return batch


@app.get("/api/adr/generations")
def list_adr_generations(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
    batch_id: str = Query("", max_length=100),
    status: str = Query("", max_length=200),
    limit: int = Query(50, ge=1, le=max_list_limit()),
    offset: int = Query(0, ge=0),
):
    service = get_adr_service()
    if batch_id:
        return service.batch_progress(batch_id)
    mid = member_id
    if not mid and snapshot_id:
        mid = _adr_member_id(snapshot_id, "")
    return {
        "generations": service.list_generations(
            member_id=mid, status=status, limit=limit, offset=offset
        )
    }


@app.get("/api/adr/generations/{generation_id}")
def get_adr_generation(generation_id: str):
    try:
        return get_adr_service().get_generation(generation_id)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.get("/api/adr/batches/{batch_id}")
def get_adr_batch(batch_id: str):
    return get_adr_service().batch_progress(batch_id)


@app.get("/api/adr/drafts")
def list_adr_drafts(
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
    limit: int = Query(100, ge=1, le=max_list_limit()),
):
    mid = member_id
    if not mid and snapshot_id:
        mid = _adr_member_id(snapshot_id, "")
    return {"drafts": get_adr_service().list_drafts(member_id=mid, limit=limit)}


@app.get("/api/adr/drafts/{draft_id}")
def get_adr_draft(draft_id: str):
    try:
        return get_adr_service().get_draft(draft_id)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.put("/api/adr/drafts/{draft_id}")
def update_adr_draft(draft_id: str, request: AdrDraftUpdateRequest):
    try:
        return get_adr_service().edit_draft(
            draft_id,
            markdown=request.markdown,
            title=request.title,
            editor=request.editor,
            note=request.note,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/drafts/{draft_id}/backtest")
def backtest_adr_draft(draft_id: str, request: AdrBacktestRequest | None = None):
    try:
        return {"backtest": get_adr_service().backtest(draft_id, force=bool(request and request.force))}
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/backtest-runs", status_code=202)
def create_adr_backtest_run(request: AdrBacktestRunRequest):
    from .adr.backtest import BacktestError

    service = get_backtest_service()
    try:
        run = service.start_run(request.draft_id, runner=request.runner, mode=request.mode)
    except BacktestError as error:
        raise HTTPException(error.status, str(error)) from error
    _submit_adr_backtest_run(service, run)
    return {"run": run}


@app.post("/api/adr/backtest-runs/batch", status_code=202)
def create_adr_backtest_batch(request: AdrBacktestBatchRequest):
    from .adr.backtest import BacktestError

    service = get_backtest_service()
    try:
        batch = service.start_many(
            request.draft_ids, runner=request.runner, mode=request.mode
        )
    except BacktestError as error:
        raise HTTPException(error.status, str(error)) from error
    for run in batch["runs"]:
        _submit_adr_backtest_run(service, run)
    return batch


@app.get("/api/adr/backtest-runs/batches/{batch_id}")
def get_adr_backtest_batch(batch_id: str):
    return get_backtest_service().batch_progress(batch_id)


@app.get("/api/adr/backtest-runs")
def list_adr_backtest_runs(
    draft_id: str = Query("", max_length=200),
    status: str = Query("", max_length=120),
    snapshot_id: str = Query("", max_length=200),
    member_id: str = Query("", max_length=200),
    batch_id: str = Query("", max_length=200),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    mid = member_id
    if not mid and snapshot_id:
        mid = _adr_member_id(snapshot_id, "")
    return get_backtest_service().list_runs(
        draft_id=draft_id,
        status=status,
        limit=limit,
        offset=offset,
        member_id=mid,
        batch_id=batch_id,
    )


@app.get("/api/adr/backtest-runs/{run_id}")
def get_adr_backtest_run(run_id: str, tail: int = Query(80, ge=0, le=1000)):
    from .adr.backtest import BacktestError

    service = get_backtest_service()
    try:
        run = service.get_run(run_id)
        payload = {
            "run": run,
            "backtest": service.store.get_backtest(run["draft_id"]),
            "draft": service.store.get_draft(run["draft_id"]),
            "log": service.logs(run_id, tail=tail)["log"] if tail else "",
        }
    except BacktestError as error:
        raise HTTPException(error.status, str(error)) from error
    return payload


@app.get("/api/adr/backtest-runs/{run_id}/logs")
def get_adr_backtest_run_logs(run_id: str, tail: int = Query(200, ge=1, le=1000)):
    from .adr.backtest import BacktestError

    try:
        return get_backtest_service().logs(run_id, tail=tail)
    except BacktestError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/backtest-runs/{run_id}/cancel")
def cancel_adr_backtest_run(run_id: str):
    from .adr.backtest import BacktestError

    try:
        return {"run": get_backtest_service().cancel(run_id)}
    except BacktestError as error:
        raise HTTPException(error.status, str(error)) from error


@app.get("/api/adr/agent-settings")
def get_adr_agent_settings():
    return get_backtest_service().settings()


@app.put("/api/adr/agent-settings")
def save_adr_agent_settings(request: AdrAgentSettingsRequest):
    return get_backtest_service().save_settings(
        **{key: value for key, value in request.model_dump().items() if value is not None}
    )


@app.post("/api/adr/drafts/{draft_id}/review")
def review_adr_draft(draft_id: str, request: AdrReviewRequest):
    try:
        return get_adr_service().review(
            draft_id,
            action=request.action,
            rating=request.rating,
            comment=request.comment,
            reviewer=request.reviewer,
        )
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.post("/api/adr/drafts/{draft_id}/export")
def export_adr_draft(draft_id: str):
    try:
        return get_adr_service().export_draft(draft_id)
    except AdrServiceError as error:
        raise HTTPException(error.status, str(error)) from error


@app.delete("/api/adr/drafts/{draft_id}")
def delete_adr_draft(draft_id: str):
    deleted = get_adr_store().delete_draft(draft_id)
    if not deleted:
        raise HTTPException(404, "draft not found")
    return {"deleted": True}


# ── LLM business taxonomy for module topology ──


@app.get("/api/business-taxonomy")
def read_business_taxonomy(snapshot_id: str):
    """Return the stored classification (if any) and the latest job."""
    store = get_snapshot_store()
    if store.get_snapshot(snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    return {
        "taxonomy": store.get_business_taxonomy(snapshot_id),
        "job": store.get_business_taxonomy_job(snapshot_id),
    }


@app.post("/api/business-taxonomy", status_code=202)
def start_business_taxonomy(request: BusinessTaxonomyRequest):
    """Start or reuse the on-demand classification job for a snapshot."""
    from .semantic.config import get_llm_config

    if not get_llm_config():
        raise HTTPException(409, "请先在 LLM 设置中配置模型和 API Key")
    store = get_snapshot_store()
    if store.get_snapshot(request.snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    try:
        job = store.create_business_taxonomy_job(request.snapshot_id, hint=request.hint)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    get_business_taxonomy_scheduler().submit(job["id"])
    return {"job": job}


@app.delete("/api/business-taxonomy")
def delete_business_taxonomy(snapshot_id: str):
    """Drop the override so the deterministic layout is served again."""
    store = get_snapshot_store()
    if store.get_snapshot(snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    return {"deleted": store.delete_business_taxonomy(snapshot_id)}


@app.get("/api/module-evidence")
def read_module_evidence(snapshot_id: str, module_id: str):
    """Files plus declared classes/functions behind one module node."""
    try:
        return get_snapshot_query_service().module_evidence(snapshot_id, module_id)
    except KeyError as error:
        raise HTTPException(404, "module not found") from error


# ── Evidence-backed terminology ──

def _term_snapshot_context(snapshot_id: str) -> tuple[dict, str]:
    try:
        facts = get_snapshot_query_service().knowledge(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    snapshot = get_snapshot_store().get_snapshot(snapshot_id)
    if snapshot is None:
        raise HTTPException(404, "repository snapshot not found")
    repository_id = getattr(snapshot, "member_id", "")
    if isinstance(snapshot, dict):
        repository_id = snapshot.get("member_id", "")
    return facts, repository_id or f"snapshot:{snapshot_id}"


@app.post("/api/terms/extract")
def extract_terms(request: TermExtractionRequest):
    """Extract and persist ranked terms from one immutable repository snapshot."""
    facts, repository_id = _term_snapshot_context(request.snapshot_id)
    from .domain.term_types import LEGACY_TERM_TYPES, TERM_TYPES

    allowed = set(TERM_TYPES) | set(LEGACY_TERM_TYPES)
    if any(item not in allowed for item in request.types):
        raise HTTPException(422, "unsupported term type")
    return get_term_service().extract(request.snapshot_id, repository_id, facts, request.types or None)


@app.get("/api/terms")
def list_terms(
    snapshot_id: str = Query(..., min_length=1),
    type: str = Query("", alias="type"),
    status: str = Query(""),
    confidence_band: str = Query(""),
    name: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    _term_snapshot_context(snapshot_id)
    return get_term_service().list(
        snapshot_id, term_type=type, status=status, confidence_band=confidence_band,
        name=name, limit=limit, offset=offset,
    )


@app.get("/api/terms/alignments")
def list_term_alignments(
    view_id: str = Query(..., min_length=1),
    status: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    if get_snapshot_store().get_view(view_id) is None:
        raise HTTPException(404, "graph view not found")
    return get_term_service().list_alignments(view_id, status=status, limit=limit, offset=offset)


@app.get("/api/terms/conflicts")
def list_term_conflicts(snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    return {"conflicts": get_term_service().conflicts(snapshot_id)}


@app.get("/api/terms/assets")
def list_term_assets(snapshot_id: str = Query(..., min_length=1), asset_type: str = Query("")):
    _term_snapshot_context(snapshot_id)
    return {"assets": get_term_service().assets(snapshot_id, asset_type)}


@app.post("/api/terms/pair-judgments")
def judge_term_pairs(request: PairJudgmentRequest):
    """Run pairwise normalization for one snapshot or a Graph View."""
    service = get_term_service()
    if request.view_id:
        view = get_snapshot_store().get_view(request.view_id)
        if view is None:
            raise HTTPException(404, "graph view not found")
        selected = set(request.service_ids)
        snapshots = {
            member.member_id: member.snapshot_id
            for member in view.members
            if member.snapshot_id and (not selected or member.member_id in selected)
        }
        return service.pair_judgments_for_view(request.view_id, snapshots)
    if not request.snapshot_id:
        raise HTTPException(422, "snapshot_id or view_id is required")
    _term_snapshot_context(request.snapshot_id)
    return service.pair_judgments(request.snapshot_id)


@app.get("/api/terms/pair-judgments")
def list_term_pair_judgments(
    snapshot_id: str = Query(""),
    view_id: str = Query(""),
    status: str = Query(""),
    judgment: str = Query(""),
    limit: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    if not snapshot_id and not view_id:
        raise HTTPException(422, "snapshot_id or view_id is required")
    return get_term_store().list_pair_judgments(
        snapshot_id=snapshot_id, view_id=view_id, status=status,
        judgment=judgment, limit=limit, offset=offset,
    )


@app.post("/api/terms/pair-judgments/{judgment_id}/review")
def review_term_pair_judgment(judgment_id: str, request: PairJudgmentReviewRequest):
    try:
        judgment = get_term_service().review_pair_judgment(
            judgment_id, request.action, request.reason, request.reviewer, request.role,
        )
    except KeyError as error:
        raise HTTPException(404, "pair judgment not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"judgment": judgment}


@app.post("/api/terms/merge")
def merge_terms(request: TermMergeRequest):
    _term_snapshot_context(request.snapshot_id)
    try:
        merge = get_term_service().merge_terms(
            request.snapshot_id, request.source_term_ids, request.target_term_id,
            reason=request.reason, reviewer=request.reviewer, role=request.role,
            evidence_refs=request.evidence_refs,
            confirm_hard_constraints=request.confirm_hard_constraints,
        )
    except KeyError as error:
        raise HTTPException(404, "term not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"merge": merge}


@app.post("/api/terms/merge/{merge_id}/reverse")
def reverse_term_merge(merge_id: str, request: TermMergeReverseRequest):
    try:
        merge = get_term_service().reverse_merge(
            merge_id, request.reason, request.reviewer, request.role,
        )
    except KeyError as error:
        raise HTTPException(404, "merge not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"merge": merge}


@app.get("/api/terms/merges")
def list_term_merges(snapshot_id: str = Query("")):
    return get_term_service().list_merges(snapshot_id)


@app.get("/api/terms/definitions")
def list_term_definitions(snapshot_id: str = Query(..., min_length=1), status: str = Query("")):
    _term_snapshot_context(snapshot_id)
    return {"definitions": get_term_service().list_definitions(snapshot_id, status)}


@app.post("/api/terms/{term_id}/definition")
def generate_term_definition(term_id: str, snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    try:
        definition = get_term_service().generate_definition(snapshot_id, term_id)
    except KeyError as error:
        raise HTTPException(404, "term or evidence package not found") from error
    except ValueError as error:
        raise HTTPException(502, str(error)) from error
    return {"definition": definition}


@app.get("/api/terms/{term_id}/definition")
def get_term_definition(term_id: str, snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    definition = get_term_service().get_definition(snapshot_id, term_id)
    if definition is None:
        raise HTTPException(404, "definition not found")
    return {"definition": definition}


@app.post("/api/terms/definitions/{definition_id}/review")
def review_term_definition(definition_id: str, request: DefinitionReviewRequest):
    try:
        definition = get_term_service().review_definition(
            definition_id, request.action, request.reason, request.reviewer, request.role,
        )
    except KeyError as error:
        raise HTTPException(404, "definition not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"definition": definition}


@app.get("/api/terms/review-records")
def list_term_review_records(
    snapshot_id: str = Query(""), item_type: str = Query(""), item_id: str = Query(""),
):
    return get_term_service().review_records(snapshot_id, item_type, item_id)


@app.post("/api/releases", status_code=201)
def create_dictionary_release(request: ReleaseCreateRequest):
    _term_snapshot_context(request.snapshot_id)
    try:
        release = get_term_service().create_release(
            request.snapshot_id, version=request.version, name=request.name,
            description=request.description, created_by=request.created_by,
            role=request.role, term_ids=request.term_ids or None,
            previous_release_id=request.previous_release_id,
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"release": release}


@app.get("/api/releases")
def list_dictionary_releases():
    return get_term_service().list_releases()


@app.get("/api/releases/{release_id}")
def get_dictionary_release(release_id: str):
    release = get_term_service().get_release(release_id)
    if release is None:
        raise HTTPException(404, "release not found")
    return {"release": release}


@app.get("/api/releases/{release_id}/diff")
def diff_dictionary_release(release_id: str, compare_to: str = Query("")):
    try:
        return get_term_service().release_diff(release_id, compare_to)
    except KeyError as error:
        raise HTTPException(404, "release not found") from error


@app.post("/api/terms/analysis-runs", status_code=201)
def create_term_analysis_run(request: TermAnalysisRunRequest):
    """Idempotent term analysis keyed by repo/commit/analysis_version/input."""
    facts, repository_id = _term_snapshot_context(request.snapshot_id)
    return get_term_service().analysis_run(
        request.snapshot_id, repository_id, facts, request.commit_id,
    )


@app.get("/api/terms/analysis-runs/{run_id}")
def get_term_analysis_run(run_id: str):
    run = get_term_service().get_analysis_run(run_id)
    if run is None:
        raise HTTPException(404, "analysis run not found")
    return {"run": run}


@app.get("/api/terms/{term_id}")
def get_term(term_id: str, snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    result = get_term_service().get(snapshot_id, term_id)
    if result is None:
        raise HTTPException(404, "term not found")
    return {"term": result}


@app.get("/api/terms/{term_id}/evidence")
def get_term_evidence(term_id: str, snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    if get_term_service().get(snapshot_id, term_id) is None:
        raise HTTPException(404, "term not found")
    return {"evidence": get_term_service().evidence(snapshot_id, term_id)}


@app.get("/api/terms/{term_id}/evidence-package")
def get_term_evidence_package(term_id: str, snapshot_id: str = Query(..., min_length=1)):
    _term_snapshot_context(snapshot_id)
    package = get_term_service().evidence_package(snapshot_id, term_id)
    if package is None:
        raise HTTPException(404, "term not found")
    return {"package": package}


@app.post("/api/terms/{term_id}/review")
def review_term(term_id: str, request: TermReviewRequest):
    _term_snapshot_context(request.snapshot_id)
    try:
        result = get_term_service().review(
            request.snapshot_id, term_id, request.action, request.value, request.reason, request.author
        )
    except KeyError as error:
        raise HTTPException(404, "term not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"term": result}


@app.post("/api/terms/manual", status_code=201)
def add_manual_term(request: ManualTermRequest):
    _facts, repository_id = _term_snapshot_context(request.snapshot_id)
    try:
        term = get_term_service().add_manual(request.snapshot_id, repository_id, request.model_dump())
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"term": term}


@app.post("/api/terms/align")
def align_terms(request: TermAlignRequest):
    """Recommend alignments only for connected business services in a frozen Graph View."""
    view = get_snapshot_store().get_view(request.view_id)
    if view is None:
        raise HTTPException(404, "graph view not found")
    selected = set(request.service_ids)
    reports = []
    for member in view.members:
        if selected and member.member_id not in selected:
            continue
        if not member.snapshot_id:
            continue
        facts, repository_id = _term_snapshot_context(member.snapshot_id)
        report = get_term_service().extract(member.snapshot_id, repository_id, facts)
        display_name = getattr(member, "display_name", "") or member.member_id
        reports.append({**report, "service_id": member.member_id, "display_name": display_name})
    try:
        topology = get_snapshot_topology_service().topology(request.view_id)
    except KeyError as error:
        raise HTTPException(404, "graph view not found") from error
    result = get_term_service().align(reports, service_edges=topology.get("edges", []))
    persisted = get_term_service().save_alignments(request.view_id, result)
    return {"view_id": request.view_id, **result, "persisted": persisted}


@app.post("/api/terms/alignments/{alignment_id}/review")
def review_term_alignment(alignment_id: str, request: TermAlignmentReviewRequest, view_id: str = Query(..., min_length=1)):
    if get_snapshot_store().get_view(view_id) is None:
        raise HTTPException(404, "graph view not found")
    try:
        alignment = get_term_service().review_alignment(view_id, alignment_id, request.action, request.reason, request.author)
    except KeyError as error:
        raise HTTPException(404, "alignment not found") from error
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"alignment": alignment}


# ── Call-chain tree (lazy per-node expansion) ──


@app.get("/api/call-tree/children")
def call_tree_children(
    snapshot_id: str = Query(..., min_length=1),
    node_id: str = Query(..., min_length=1),
    view_id: str = Query("", min_length=0),
):
    """Expand one frozen graph node from the selected repository snapshot."""
    try:
        if view_id:
            get_snapshot_query_service().view_snapshot(view_id, snapshot_id)
        return get_snapshot_query_service().call_tree_children(snapshot_id, node_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error


@app.get("/api/call-tree/rule")
def call_tree_node_rule(
    snapshot_id: str = Query(..., min_length=1),
    node_id: str = Query(..., min_length=1),
    view_id: str = Query("", min_length=0),
):
    """Describe a node using only graph/source content frozen in its snapshot."""
    try:
        if view_id:
            get_snapshot_query_service().view_snapshot(view_id, snapshot_id)
        ctx = get_snapshot_query_service().node_rule_context(snapshot_id, node_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    if ctx is None:
        raise HTTPException(404, "snapshot node not found")
    svc = NodeRuleService()
    rule = get_snapshot_runtime().store.get_current_rule(
        rule_kind="node", snapshot_id=snapshot_id, subject_key=ctx["node_key"], view_id=view_id or None
    )
    return {
        "node": {
            "type": ctx["node_type"],
            "repository_snapshot_id": snapshot_id,
            "member_id": ctx["member_id"],
            "node_id": ctx["node_id"],
            "qualified_name": ctx["qualified_name"],
            "name": ctx["name"],
            "file": ctx["file"],
            "line": ctx["line"],
            "end_line": ctx.get("end_line", ctx["line"]),
        },
        "source": {
            "file": ctx["file"],
            "start_line": ctx["line"],
            "end_line": ctx.get("end_line", ctx["line"]),
            "content": ctx.get("snippet", ""),
        },
        "default_prompt": svc.default_prompt(ctx),
        "rule": rule,
    }


def _snapshot_payload(snapshot, *, include_nodes: bool = False) -> dict:
    payload = asdict(snapshot)
    if include_nodes:
        payload["nodes"] = [
            asdict(node) for node in get_explanation_snapshot_store().list_nodes(snapshot.id)
        ]
    return payload


def _explanation_member(repo: str, member: str) -> str:
    if member:
        return member
    entry = get_repo(repo)
    if not entry:
        raise HTTPException(404, f"Repo '{repo}' not found")
    members = repository_members(entry)
    if len(members) != 1:
        raise HTTPException(400, "多成员仓库必须明确指定 member")
    item = members[0]
    return item.get("name") or Path(item["path"]).name


def _build_explanation_service(captured_dependencies=None):
    dependencies = captured_dependencies or _request_dependencies.get()
    if factory := dependencies.get("explanation_generation_service_factory"):
        return factory()
    from .application.explanation_generation_service import ExplanationGenerationService
    from .infrastructure.explanation_source import SnapshotExplanationSource
    from .semantic.client import build_llm_client
    from .semantic.config import get_llm_config
    from .semantic.explanation_service import ExplanationSemanticService

    config = get_llm_config()
    if not config:
        raise HTTPException(409, "请先在 LLM 设置中配置模型和 API Key")
    return ExplanationGenerationService(
        dependencies.get("explanation_snapshot_store") or get_explanation_snapshot_store(),
        SnapshotExplanationSource(dependencies.get("snapshot_query_service") or get_snapshot_query_service()),
        ExplanationSemanticService(build_llm_client(config)),
        config["model"],
    )


def _submit_explanation_generation(service, snapshot_id: str, frozen: dict) -> None:
    def run_and_finalize() -> None:
        try:
            service.generate(snapshot_id, frozen)
        finally:
            source_snapshot_id = frozen.get("_generation_spec", {}).get("repository_snapshot_id")
            if source_snapshot_id:
                central = get_snapshot_runtime().store
                generated = get_explanation_snapshot_store().get_snapshot(snapshot_id)
                if generated and generated.status in {"completed", "partial"}:
                    central.make_snapshot_reference_permanent(source_snapshot_id, "api_explanation", snapshot_id)
                else:
                    central.remove_snapshot_reference(source_snapshot_id, "api_explanation", snapshot_id)

    submit = _request_dependencies.get().get("background_submit")
    if submit:
        submit(run_and_finalize)
        return
    threading.Thread(
        target=run_and_finalize,
        name=f"api-explanation-{snapshot_id[:8]}",
        daemon=True,
    ).start()


def _api_prompt_metadata(store, repository_snapshot_id: str, request) -> dict[str, Any]:
    """Resolve the documented prompt precedence and freeze it into the candidate."""
    templates = default_prompt_templates()
    if request.custom_prompt:
        text = " ".join(request.custom_prompt.split())
        digest = prompt_digest(text, templates)
        return {"_prompt_text": text, "_prompt_version": f"custom-{digest[:12]}", "_prompt_digest": digest,
                "_prompt_profile_id": "", "_prompt_templates": templates}
    if request.prompt_profile_id:
        profile = store.get_prompt_profile(request.prompt_profile_id)
        if profile is None or profile["repository_snapshot_id"] != repository_snapshot_id:
            raise HTTPException(400, "prompt profile does not belong to repository snapshot")
    else:
        profile = store.get_current_prompt_profile(repository_snapshot_id)
    if not profile:
        guidance = default_prompt_guidance()
        digest = prompt_digest(guidance, templates)
        return {"_prompt_text": guidance, "_prompt_version": "system-default", "_prompt_digest": digest,
                "_prompt_profile_id": "", "_prompt_templates": templates}
    templates = normalize_prompt_templates(profile.get("prompt_templates"))
    return {"_prompt_text": profile["prompt_text"], "_prompt_version": f"v{profile['version']}",
            "_prompt_digest": profile["prompt_digest"], "_prompt_profile_id": profile["id"],
            "_prompt_templates": templates}


@app.post("/api/api-explanations/generate", status_code=202)
def generate_api_explanation(request: ApiExplanationGenerateRequest):
    """Manually start one endpoint-scoped explanation candidate."""
    from .infrastructure.explanation_source import api_key

    store = get_explanation_snapshot_store()
    if request.repository_snapshot_id:
        try:
            with get_snapshot_query_service().open(request.repository_snapshot_id) as handle:
                member = handle.snapshot.member_id
        except KeyError as error:
            raise HTTPException(404, "repository snapshot not found") from error
        except RuntimeError as error:
            raise HTTPException(424, str(error)) from error
    elif _request_dependencies.get().get("explanation_generation_service_factory"):
        # Compatibility for an explicitly injected embedding/test generator.
        member = _explanation_member(request.repo, request.member)
    else:
        raise HTTPException(400, "repository_snapshot_id is required")
    repo_name = member if request.repository_snapshot_id else request.repo
    key = api_key(request.method, request.path, request.handler)
    with _explanation_generation_lock:
        active = next(
            (
                item
                for item in store.list_snapshots(repo_name, member, key)
                if item.status in {"pending", "running", "validating"}
            ),
            None,
        )
        if active:
            raise HTTPException(409, f"该 API 已有生成任务：{active.id}")
        service = _build_explanation_service()
        try:
            spec = request.model_dump()
            spec["member"] = member
            spec.update(_api_prompt_metadata(store, request.repository_snapshot_id, request))
            # Never permit a caller-selected live repository identity to affect
            # frozen evidence resolution.
            if request.repository_snapshot_id:
                spec["repo"] = member
            snapshot_id, frozen = service.prepare(spec)
        except ValueError as error:
            message = str(error)
            status = 409 if "CodeGraph" in message else 404
            raise HTTPException(status, message) from error
        snapshot = store.get_snapshot(snapshot_id)
        if request.repository_snapshot_id:
            get_snapshot_runtime().store.add_snapshot_reference(
                request.repository_snapshot_id, "api_explanation", snapshot_id
            )
        _submit_explanation_generation(service, snapshot_id, frozen)
    return {"snapshot": _snapshot_payload(snapshot)}


@app.get("/api/api-explanation-prompts")
def list_api_explanation_prompts(repository_snapshot_id: str = Query(...)):
    if get_snapshot_store().get_snapshot(repository_snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    store = get_explanation_snapshot_store()
    profiles = store.list_prompt_profiles(repository_snapshot_id)
    for profile in profiles:
        profile["prompt_templates"] = normalize_prompt_templates(profile.get("prompt_templates"))
    current = store.get_current_prompt_profile(repository_snapshot_id)
    if current:
        current["prompt_templates"] = normalize_prompt_templates(current.get("prompt_templates"))
    return {
        "current": current,
        "profiles": profiles,
        "default_guidance": default_prompt_guidance(),
        "defaults": default_prompt_templates(),
    }


@app.post("/api/api-explanation-prompts", status_code=201)
def create_api_explanation_prompt(request: ApiExplanationPromptRequest):
    if get_snapshot_store().get_snapshot(request.repository_snapshot_id) is None:
        raise HTTPException(404, "repository snapshot not found")
    try:
        profile = get_explanation_snapshot_store().create_prompt_profile(
            request.repository_snapshot_id,
            request.prompt_text,
            prompt_templates=normalize_prompt_templates(request.templates),
        )
        profile["prompt_templates"] = normalize_prompt_templates(profile.get("prompt_templates"))
    except ValueError as error:
        raise HTTPException(400, str(error)) from error
    return {"profile": profile}


@app.post("/api/api-explanations/batches", status_code=202)
def create_api_explanation_batch(request: ApiExplanationBatchRequest):
    try:
        batch = get_api_explanation_batch_scheduler().service.create(
            request.repository_snapshot_id,
            prompt_profile_id=request.prompt_profile_id,
            concurrency=request.concurrency,
            mode=request.mode,
        )
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except (ValueError, RuntimeError) as error:
        raise HTTPException(400, str(error)) from error
    get_api_explanation_batch_scheduler().submit(batch["id"])
    return {"batch": batch}


@app.get("/api/api-explanations/batches/{batch_id}")
def get_api_explanation_batch(batch_id: str):
    batch = get_api_explanation_batch_scheduler().service.store.get_batch(batch_id)
    if batch is None:
        raise HTTPException(404, "批量任务不存在")
    return {"batch": batch}


@app.get("/api/api-explanations/batches")
def list_api_explanation_batches(repository_snapshot_id: str = Query(...)):
    return {"batches": get_api_explanation_batch_scheduler().service.store.list_batches(repository_snapshot_id)}


@app.post("/api/api-explanations/batches/{batch_id}/cancel")
def cancel_api_explanation_batch(batch_id: str):
    try:
        batch = get_api_explanation_batch_scheduler().service.store.cancel_batch(batch_id)
    except KeyError as error:
        raise HTTPException(404, "批量任务不存在") from error
    return {"batch": batch}


@app.post("/api/api-explanations/batches/{batch_id}/retry-failed", status_code=202)
def retry_api_explanation_batch(batch_id: str):
    scheduler = get_api_explanation_batch_scheduler()
    try:
        batch = scheduler.service.retry_failed(batch_id)
    except KeyError as error:
        raise HTTPException(404, "批量任务不存在") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    scheduler.submit(batch["id"])
    return {"batch": batch}


@app.get("/api/api-explanations/export")
def export_api_explanations(
    repository_snapshot_id: str = Query(..., min_length=1),
    format: str = Query("markdown", pattern="^(markdown|json)$"),
):
    """Export one contract document per endpoint, including its current explanation."""
    queries = get_snapshot_query_service()
    try:
        contract = queries.api_contract(repository_snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    # Reuse the CLI exporter so the HTTP and file-system outputs cannot drift.
    from .cli import (
        _api_contract_document,
        _endpoint_filename,
        _local_main_node_explanation,
        _render_api_contract_markdown,
    )

    store = get_explanation_snapshot_store()
    extension = "json" if format == "json" else "md"
    documents = []
    for endpoint in contract.get("endpoints", []):
        if not isinstance(endpoint, dict):
            continue
        document = _api_contract_document(
            endpoint, _local_main_node_explanation(store, repository_snapshot_id, endpoint)
        )
        content = (
            json.dumps(document, ensure_ascii=False, indent=2) + "\n"
            if format == "json"
            else _render_api_contract_markdown(document)
        )
        documents.append(
            {
                "filename": _endpoint_filename(document, len(documents) + 1, extension),
                "content": content,
            }
        )
    return {
        "repository_snapshot_id": repository_snapshot_id,
        "format": format,
        "documents": documents,
    }


@app.get("/api/interface-contract/export")
def export_interface_contract(
    repository_snapshot_id: str = Query(..., min_length=1),
    format: str = Query("markdown", pattern="^(markdown|json)$"),
):
    """Export one contract document per public interface entry (SDK surface)."""
    queries = get_snapshot_query_service()
    try:
        entries = queries.interface_contract_export(
            repository_snapshot_id, get_explanation_snapshot_store()
        )
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    # Reuse the CLI exporter so the HTTP and file-system outputs cannot drift.
    from .cli import (
        _interface_contract_document,
        _interface_filename,
        _render_interface_contract_markdown,
    )

    extension = "json" if format == "json" else "md"
    documents = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        document = _interface_contract_document(entry)
        content = (
            json.dumps(document, ensure_ascii=False, indent=2) + "\n"
            if format == "json"
            else _render_interface_contract_markdown(document)
        )
        documents.append(
            {
                "filename": _interface_filename(document, len(documents) + 1, extension),
                "content": content,
            }
        )
    return {
        "repository_snapshot_id": repository_snapshot_id,
        "format": format,
        "entry_count": len(documents),
        "documents": documents,
    }


@app.get("/api/interface-contract/entry")
def get_interface_contract_entry(
    repository_snapshot_id: str = Query(..., min_length=1),
    qualified_name: str = Query(..., min_length=1),
):
    """One public-interface entry with feature explanation, description and rules."""
    queries = get_snapshot_query_service()
    try:
        entries = queries.interface_contract_export(
            repository_snapshot_id, get_explanation_snapshot_store()
        )
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    entry = next(
        (
            item for item in entries
            if qualified_name in {item.get("qualified_name"), item.get("name")}
        ),
        None,
    )
    if entry is None:
        raise HTTPException(404, "public interface entry not found")
    return {"entry": entry}


@app.post("/api/interface-contract/entry/explain")
def explain_interface_entry(request: InterfaceExplanationRequest):
    """Generate feature explanation, description and rules for one public entry."""
    from .application.interface_explanation_service import (
        InterfaceExplanationError,
        InterfaceExplanationService,
    )

    service = InterfaceExplanationService(
        get_snapshot_query_service(), get_snapshot_runtime().store
    )
    try:
        details = service.explain(
            request.repository_snapshot_id, request.qualified_name
        )
    except InterfaceExplanationError as error:
        raise HTTPException(error.status, str(error)) from error
    return {
        "entry": {
            "qualified_name": request.qualified_name,
            **details,
        }
    }


@app.get("/api/api-explanations/current")
def current_api_explanation(
    repo: str = Query(""), member: str = Query(""), api_key: str = Query(...),
    repository_snapshot_id: str = Query(""),
):
    if repository_snapshot_id:
        try:
            with get_snapshot_query_service().open(repository_snapshot_id) as handle:
                repo = handle.snapshot.member_id
                member = handle.snapshot.member_id
        except (KeyError, RuntimeError) as error:
            raise HTTPException(404, "repository snapshot not found") from error
    elif not (_request_dependencies.get().get("explanation_source_loader")
               or _request_dependencies.get().get("explanation_generation_service_factory")):
        raise HTTPException(400, "repository_snapshot_id is required")
    else:
        member = _explanation_member(repo, member)
    explanation_store = get_explanation_snapshot_store()
    snapshot = (
        explanation_store.get_current_for_repository_snapshot(repository_snapshot_id, api_key)
        if repository_snapshot_id
        else explanation_store.get_current(repo, member, api_key)
    )
    if snapshot is None:
        return {"status": "missing", "snapshot": None}
    freshness = "unknown"
    try:
        dependencies = _request_dependencies.get()
        source = dependencies.get("explanation_source_loader")
        if source is None and repository_snapshot_id:
            from .infrastructure.explanation_source import SnapshotExplanationSource
            source = SnapshotExplanationSource(get_snapshot_query_service())
        if source is None:
            raise ValueError("snapshot source loader is unavailable")
        spec = {"repo": snapshot.repo_name, "member": snapshot.member_name,
                "method": snapshot.method, "path": snapshot.path, "handler": snapshot.handler}
        if repository_snapshot_id:
            spec["repository_snapshot_id"] = repository_snapshot_id
        current = source.load(spec)
        freshness = (
            "current"
            if current["source_digest"] == snapshot.source_digest
            and current["graph_digest"] == snapshot.graph_digest
            else "outdated"
        )
    except (OSError, ValueError, KeyError):
        pass
    return {
        "freshness": freshness,
        "snapshot": _snapshot_payload(snapshot, include_nodes=True),
    }


@app.get("/api/api-explanations/statuses")
def api_explanation_statuses(repository_snapshot_id: str = Query(..., min_length=1)):
    """Batch explanation status for every endpoint of a snapshot.

    Resolves all endpoints in one pass so the web table can mark each row as
    待解释 (pending) / 已解释 (explained) / 待刷新 (stale) without a per-row query.
    """
    from .application.api_explanation_status_service import ApiExplanationStatusService

    queries = get_snapshot_query_service()
    try:
        with queries.open(repository_snapshot_id) as handle:
            member_id = handle.snapshot.member_id
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error
    try:
        report = queries.knowledge(repository_snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "repository snapshot not found") from error
    except RuntimeError as error:
        raise HTTPException(424, str(error)) from error

    endpoints = report.get("api_contract", {}).get("endpoints", [])
    source_loader = _request_dependencies.get().get("explanation_source_loader")
    if source_loader is None:
        from .infrastructure.explanation_source import SnapshotExplanationSource

        source_loader = SnapshotExplanationSource(queries)
    service = ApiExplanationStatusService(get_explanation_snapshot_store())
    return service.statuses(
        repository_snapshot_id, endpoints, member_id=member_id, source_loader=source_loader,
    )


@app.get("/api/api-explanations/snapshots")
def list_api_explanation_snapshots(
    repo: str = Query(""), member: str = Query(""), api_key: str = Query(...),
    repository_snapshot_id: str = Query("")
):
    if repository_snapshot_id:
        if get_snapshot_runtime().store.get_snapshot(repository_snapshot_id) is None:
            raise HTTPException(404, "repository snapshot not found")
        snapshots = get_explanation_snapshot_store().list_snapshots_for_repository_snapshot(
            repository_snapshot_id, api_key
        )
    elif (_request_dependencies.get().get("explanation_source_loader")
          or _request_dependencies.get().get("explanation_generation_service_factory")):
        member = _explanation_member(repo, member)
        snapshots = get_explanation_snapshot_store().list_snapshots(repo, member, api_key)
    else:
        raise HTTPException(400, "repository_snapshot_id is required")
    return {"snapshots": [_snapshot_payload(item) for item in snapshots]}


@app.get("/api/api-explanations/snapshots/{snapshot_id}")
def get_api_explanation_snapshot(snapshot_id: str):
    store = get_explanation_snapshot_store()
    snapshot = store.get_snapshot(snapshot_id)
    if snapshot is None:
        raise HTTPException(404, "解释快照不存在")
    payload = _snapshot_payload(snapshot, include_nodes=True)
    payload["edges"] = [asdict(edge) for edge in store.list_edges(snapshot_id)]
    return {"snapshot": payload}


@app.get("/api/api-explanations/snapshots/{snapshot_id}/nodes/{node_key}")
def get_api_explanation_node(snapshot_id: str, node_key: str):
    store = get_explanation_snapshot_store()
    node = store.get_node(snapshot_id, node_key)
    if node is None:
        raise HTTPException(404, "节点解释不存在")
    return {
        "node": asdict(node),
        "chunks": [asdict(chunk) for chunk in store.list_chunks(snapshot_id, node_key)],
    }


@app.get("/api/api-explanations/snapshots/{snapshot_id}/nodes/{node_key}/chunks")
def get_api_explanation_node_chunks(snapshot_id: str, node_key: str):
    store = get_explanation_snapshot_store()
    if store.get_node(snapshot_id, node_key) is None:
        raise HTTPException(404, "节点解释不存在")
    return {
        "chunks": [asdict(chunk) for chunk in store.list_chunks(snapshot_id, node_key)]
    }


@app.post("/api/api-explanations/snapshots/{snapshot_id}/cancel")
def cancel_api_explanation_snapshot(snapshot_id: str):
    try:
        snapshot = get_explanation_snapshot_store().cancel(snapshot_id)
    except KeyError as error:
        raise HTTPException(404, "解释快照不存在") from error
    except SnapshotStateError as error:
        raise HTTPException(409, str(error)) from error
    return {"snapshot": _snapshot_payload(snapshot)}


@app.delete("/api/api-explanations/snapshots/{snapshot_id}")
def delete_api_explanation_snapshot(
    snapshot_id: str, confirm_current: bool = Query(False)
):
    try:
        get_explanation_snapshot_store().delete(
            snapshot_id, confirm_current=confirm_current
        )
    except KeyError as error:
        raise HTTPException(404, "解释快照不存在") from error
    except SnapshotStateError as error:
        raise HTTPException(409, str(error)) from error
    return {"ok": True, "deleted": snapshot_id}


@app.post("/api/chat")
def ask_repository(request: ChatRequest):
    """Plan and execute constrained repository queries, recording every attempt."""
    question = request.question.strip()
    if not question:
        raise HTTPException(400, "Question must not be empty")
    if not request.snapshot_id and _request_dependencies.get().get("chat_service"):
        return get_chat_service().ask(request.repo, question)
    if not request.snapshot_id:
        raise HTTPException(400, "snapshot_id is required")
    try:
        return get_snapshot_chat_service().ask(request.snapshot_id, question)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/audit-logs")
def list_assistant_audit_logs(repo: str = Query(""), limit: int = Query(50, ge=1, le=200)):
    return {"logs": get_audit_store().list(repo, limit)}


@app.get("/api/metrics/snapshots", include_in_schema=False)
def snapshot_metrics():
    return get_snapshot_runtime().store.metrics()


@app.post("/api/ui-test-targets")
def create_ui_test_target(request: UiTargetRequest):
    try:
        return get_ui_recording_service().add_target(
            request.repo, request.name, request.base_url, request.allowed_origins
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/ui-test-targets")
def list_ui_test_targets(repo: str = Query(...)):
    return {"targets": get_ui_recording_service().store.list_targets(repo)}


@app.post("/api/ui-recordings/start")
def start_ui_recording(request: UiRecordingRequest):
    try:
        return get_ui_recording_service().start(
            request.repo, request.target_id, request.name, request.start_url
        )
    except (ValueError, WebBridgeError) as error:
        raise HTTPException(400, str(error)) from error


@app.post("/api/ui-recordings/{recording_id}/collect")
def collect_ui_recording(recording_id: int):
    try:
        return get_ui_recording_service().collect(recording_id)
    except (ValueError, WebBridgeError) as error:
        raise HTTPException(400, str(error)) from error


@app.post("/api/ui-recordings/{recording_id}/stop")
def stop_ui_recording(recording_id: int):
    try:
        return get_ui_recording_service().stop(recording_id)
    except (ValueError, WebBridgeError) as error:
        raise HTTPException(400, str(error)) from error


@app.post("/api/ui-recordings/{recording_id}/checkpoints")
def add_ui_recording_checkpoint(recording_id: int, request: UiCheckpointRequest):
    try:
        return get_ui_recording_service().add_checkpoint(
            recording_id, request.action, request.target, request.payload, request.page_url
        )
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/ui-recordings")
def list_ui_recordings(repo: str = Query(...)):
    return {"recordings": get_ui_recording_service().store.list_recordings(repo)}


@app.post("/api/ui-recordings/{recording_id}/run")
def run_ui_recording(recording_id: int):
    try:
        return get_ui_recording_service().replay(recording_id)
    except (ValueError, WebBridgeError) as error:
        raise HTTPException(400, str(error)) from error


class TraceBuildRequest(BaseModel):
    repo: str = Field(min_length=1, description="Local git repository path")


def _trace_store():
    from .traceability.store import TraceStore

    return TraceStore(data_dir() / "traceability.db")


@app.post("/api/traceability/build")
def build_traceability(request: TraceBuildRequest):
    from .traceability.build import build_graph
    from .traceability.git_history import TraceGitError

    try:
        graph = build_graph(request.repo)
    except (ValueError, TraceGitError) as error:
        raise HTTPException(400, str(error)) from error
    store = _trace_store()
    try:
        store.save(graph)
    finally:
        store.close()
    return {"built": True, "repo": graph.repo, "summary": graph.as_dict()["summary"]}


@app.get("/api/traceability")
def get_traceability(repo: str = Query(..., min_length=1), include_relations: bool = False):
    store = _trace_store()
    try:
        data = store.get(repo)
        if data is None:
            return {
                "built": False,
                "repo": {"path": str(Path(repo).expanduser().resolve())},
                "summary": {
                    "commits": 0,
                    "requirements": 0,
                    "issues": 0,
                    "tests": 0,
                    "relations": 0,
                },
                "commits": [],
                "requirements": [],
                "issues": [],
                "tests": [],
            }
        if include_relations:
            data["relations"] = store.relations(data["repo"]["id"], limit=5000)
    finally:
        store.close()
    return data


app.add_exception_handler(HTTPException, _topology_http_exception_handler)
app.add_exception_handler(RequestValidationError, _topology_validation_exception_handler)
_route_app = app


@asynccontextmanager
async def _lifespan(application):
    global _audit_store, _ui_test_store, _adr_store, _adr_service, _adr_scheduler
    global _backtest_service, _backtest_scheduler
    global _explanation_snapshot_store, _term_store
    global _api_explanation_batch_scheduler
    runtime = application.state.dependencies.get("snapshot_runtime")
    if runtime is None and application.state.use_default_snapshot_runtime:
        runtime = get_snapshot_runtime()
    if runtime is not None:
        runtime.start()
    batch_scheduler = application.state.dependencies.get("api_explanation_batch_scheduler")
    if batch_scheduler is None and application.state.use_default_snapshot_runtime:
        batch_scheduler = get_api_explanation_batch_scheduler()
    if batch_scheduler is not None and hasattr(batch_scheduler, "start"):
        batch_scheduler.start()
    adr_scheduler = application.state.dependencies.get("adr_scheduler")
    if adr_scheduler is None and application.state.use_default_snapshot_runtime:
        adr_scheduler = get_adr_scheduler()
    if adr_scheduler is not None and hasattr(adr_scheduler, "start"):
        adr_scheduler.start()
    backtest_scheduler = application.state.dependencies.get("backtest_scheduler")
    if backtest_scheduler is None and application.state.use_default_snapshot_runtime:
        backtest_scheduler = get_backtest_scheduler()
    if backtest_scheduler is not None and hasattr(backtest_scheduler, "start"):
        backtest_scheduler.start()
    yield
    owned_batch_scheduler = batch_scheduler is _api_explanation_batch_scheduler
    if batch_scheduler is not None and hasattr(batch_scheduler, "close"):
        batch_scheduler.close()
    if owned_batch_scheduler:
        _api_explanation_batch_scheduler = None
    elif application.state.dependencies.get("api_explanation_batch_scheduler") is None and _api_explanation_batch_scheduler is not None:
        _api_explanation_batch_scheduler.close()
        _api_explanation_batch_scheduler = None
    owned_adr_scheduler = adr_scheduler is _adr_scheduler
    if adr_scheduler is not None and hasattr(adr_scheduler, "close"):
        adr_scheduler.close()
    if owned_adr_scheduler:
        _adr_scheduler = None
    owned_backtest_scheduler = backtest_scheduler is _backtest_scheduler
    if backtest_scheduler is not None and hasattr(backtest_scheduler, "close"):
        backtest_scheduler.close()
    if owned_backtest_scheduler:
        _backtest_scheduler = None
    if _backtest_service is not None:
        _backtest_service = None
    if _adr_service is not None:
        _adr_service = None
    if _adr_store is not None:
        _adr_store.close()
        _adr_store = None
    if runtime is not None:
        runtime.close()
    for store in list(_stores.values()):
        store.close()
    _stores.clear()
    if _audit_store is not None:
        _audit_store.close()
        _audit_store = None
    if _ui_test_store is not None:
        _ui_test_store.close()
        _ui_test_store = None
    if _explanation_snapshot_store is not None:
        _explanation_snapshot_store.close()
        _explanation_snapshot_store = None
    if _term_store is not None:
        _term_store.close()
        _term_store = None
    from .semantic.client import close_shared_llm_clients

    close_shared_llm_clients()


def create_app(dependencies: dict | None = None) -> FastAPI:
    """Create an isolated delivery adapter with injectable dependencies."""
    created = FastAPI(title="CodeEvolution API", lifespan=_lifespan)
    created.state.dependencies = dependencies or {}
    created.state.use_default_snapshot_runtime = dependencies is None
    created.add_middleware(
        CORSMiddleware,
        allow_origins=created.state.dependencies.get("cors_origins", ["*"]),
        allow_methods=["*"],
        allow_headers=["*"],
    )
    created.add_exception_handler(HTTPException, _topology_http_exception_handler)
    created.add_exception_handler(RequestValidationError, _topology_validation_exception_handler)

    @created.middleware("http")
    async def bind_dependencies(request, call_next):
        token = _request_dependencies.set(request.app.state.dependencies)
        try:
            return await call_next(request)
        finally:
            _request_dependencies.reset(token)

    for route in _route_app.router.routes:
        if getattr(route, "path", "").startswith("/api/"):
            created.router.routes.append(route)
    return created


app = create_app()


def serve(host: str = "0.0.0.0", port: int = 8765):
    """Start the web API server. Uses registry for multi-repo support."""
    import uvicorn

    source_web_dir = Path(__file__).parent.parent / "web" / "dist"
    packaged_web_dir = Path(__file__).parent / "web_dist"
    web_dir = source_web_dir if source_web_dir.exists() else packaged_web_dir
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="static")
    else:

        @app.get("/")
        def root():
            return {"message": "CodeEvolution API running. Frontend not built."}

    uvicorn.run(app, host=host, port=port, log_level="info")
