"""LLM-powered knowledge extraction via OpenAI.

Phase 3 — requires LLM for semantic understanding:

  1. Error scenarios       — catalog error types and triggering conditions
  2. State machine         — detect state enums and their transition graph
  3. Architecture decisions — extract design rationale from comments/docs

All models are accessed through OpenAI-compatible API.
Set OPENAI_API_KEY in the environment.
Model can be overridden via CODEEVOLUTION_LLM_MODEL.
"""

from .semantic.client import build_llm_client
from .semantic.config import get_llm_config
from .semantic.json_parser import parse_json
from .semantic.models import ErrorScenario, StateMachineDef

# ── Configuration ──────────────────────────────────────────────────────


def _get_llm_config() -> dict | None:
    """Check if any LLM provider is configured."""
    return get_llm_config()


def is_available() -> bool:
    return _get_llm_config() is not None


# ── LLM client ─────────────────────────────────────────────────────────


def _call_llm(
    prompt: str,
    max_tokens: int = 800,
    temperature: float = 0.2,
) -> str | None:
    """Call LLM via OpenAI. Returns response text or None."""
    config = _get_llm_config()
    if not config:
        return None

    return build_llm_client(config).complete(prompt, max_tokens, temperature)


def _parse_json(content: str | None) -> dict | None:
    """Robust JSON extraction from LLM response."""
    return parse_json(content)


# ── 1. Error scenarios ─────────────────────────────────────────────────


def extract_error_scenarios(
    func_name: str,
    source_snippet: str,
    file_path: str = "",
) -> list[ErrorScenario]:
    """Extract error handling patterns from source code.

    Identifies what errors can occur, under what conditions, and how
    they are handled.
    """
    config = _get_llm_config()
    if not config:
        return []

    prompt = f"""You analyze code to catalog error scenarios for operations and testing teams.

Analyze this function and extract ALL error scenarios:

Function: {func_name}
File: {file_path}

Source code:
```
{source_snippet[:3000]}
```

For each error scenario found, output JSON:
{{
  "scenarios": [
    {{
      "error_type": "Name of the error/exception (e.g., 'ValidationError', 'OrderNotFound', 'PaymentFailed')",
      "trigger_condition": "What conditions trigger this error?",
      "handling": "throw|return error|log and continue|retry|delegate to caller",
      "user_facing": true/false — is this error message visible to end users?
    }}
  ]
}}

Include ALL error paths: throw/raise statements, error return values, HTTP error responses, try-catch blocks.

JSON:"""

    response = _call_llm(prompt, max_tokens=600, temperature=0.1)
    data = _parse_json(response)
    if not data:
        return []

    scenarios = data.get("scenarios", [])
    if isinstance(scenarios, str):
        return []

    return [
        ErrorScenario(
            function_name=func_name,
            error_type=s.get("error_type", "UnknownError"),
            trigger_condition=s.get("trigger_condition", ""),
            handling=s.get("handling", "throw"),
            user_facing=s.get("user_facing", False),
        )
        for s in scenarios
    ]


# ── 2. State machine ───────────────────────────────────────────────────


def detect_state_machine(
    entity_name: str,
    enum_name: str,
    enum_members: list[str],
    transition_functions: list[dict],
) -> StateMachineDef | None:
    """Detect a state machine from an enum and its usage context.

    Args:
        entity_name: The business entity (e.g., "Order")
        enum_name: The enum type name (e.g., "OrderStatus")
        enum_members: List of enum values (e.g., ["PENDING", "PAID", "SHIPPED"])
        transition_functions: Functions that reference this enum, with snippets.
            [{name, snippet, relevant_lines}]
    """
    config = _get_llm_config()
    if not config:
        return None

    func_context = "\n".join(
        f"- {f['name']}: {f.get('relevant_lines', '')[:200]}" for f in transition_functions[:8]
    )

    prompt = f"""You analyze code to extract state machines for product and testing teams.

Entity: {entity_name}
Status enum: {enum_name} = [{", ".join(enum_members)}]

Functions that use this enum:
{func_context}

Analyze the code patterns and identify the state machine:
1. What are the valid states?
2. What are the valid transitions between states?
3. What triggers each transition (e.g., "user clicks 'Pay'", "admin approves")?
4. What guard conditions exist (e.g., "only if payment is confirmed")?
5. What is the initial state? What are terminal states?

Output JSON:
{{
  "entity": "{entity_name}",
  "states": ["state1", "state2", ...],
  "initial_state": "initial state name",
  "terminal_states": ["terminal state names"],
  "transitions": [
    {{
      "from": "source state",
      "to": "target state",
      "trigger": "what causes this transition (in business terms)",
      "guard_condition": "any guard condition or empty string"
    }}
  ]
}}

If you cannot reliably determine the state machine from the provided context, return:
{{"entity": "{entity_name}", "states": [], "initial_state": "", "terminal_states": [], "transitions": []}}

JSON:"""

    response = _call_llm(prompt, max_tokens=600, temperature=0.2)
    data = _parse_json(response)
    if not data or not data.get("states"):
        return None

    return StateMachineDef(
        entity=data.get("entity", entity_name),
        states=data.get("states", []),
        initial_state=data.get("initial_state", ""),
        terminal_states=data.get("terminal_states", []),
        transitions=data.get("transitions", []),
    )


# ── 3. Architecture decisions ──────────────────────────────────────────


def extract_architecture_notes(
    func_name: str,
    source_snippet: str,
    docstring: str | None,
    file_path: str = "",
) -> dict | None:
    """Extract architecture-level notes from comments and code patterns.

    Identifies design patterns, architectural decisions, and rationale
    embedded in docstrings and inline comments.
    """
    config = _get_llm_config()
    if not config:
        return None

    # Prioritize docstrings + comments; only include first 100 lines of code
    code_lines = source_snippet.split("\n")
    comments_and_docs = [
        l for l in code_lines if l.strip().startswith(("//", "#", "/*", "*", '"""', "'''"))
    ]
    # Also include first meaningful code lines for context
    non_comment_lines = [l for l in code_lines if not l.strip().startswith(("//", "#", "/*", "*"))][
        :30
    ]

    context = "\n".join(comments_and_docs[:30] + ["---"] + non_comment_lines)

    prompt = f"""You analyze code to extract architectural decisions for architects and developers.

Function: {func_name}
File: {file_path}
{"Docstring: " + docstring if docstring else ""}

Comments, docstrings, and surrounding code:
```
{context[:2500]}
```

Identify:
1. Design patterns used (e.g., "Factory pattern", "Strategy pattern", "Observer")
2. Architecture decisions visible in the code (e.g., "uses async I/O for non-blocking", "in-memory cache with TTL", "event-driven architecture")
3. Trade-offs or technical debt markers (e.g., "TODO: replace with...", "HACK:", "FIXME:", performance notes)

Output JSON:
{{
  "design_patterns": ["pattern name", ...],
  "architecture_notes": "1-2 paragraph summary of notable architecture decisions",
  "trade_offs": ["notable trade-off or tech-debt marker", ...]
}}

If nothing notable is found, return empty arrays and "No notable architecture decisions found.".

JSON:"""

    response = _call_llm(prompt, max_tokens=500, temperature=0.2)
    return _parse_json(response)


# ── Public interface explanation ──────────────────────────────────────


def public_interface_prompt(
    *,
    qualified_name: str,
    kind: str,
    module: str,
    signature: str,
    docstring: str,
    source: str,
    members: list[str] | None = None,
) -> str:
    """Prompt shared by the interface-explanation service and direct callers."""
    member_text = "\n".join(f"- {item}" for item in (members or [])[:30]) or "- none"
    return f"""You document the public contract of an SDK/library for product managers and developers.

Public interface:
- Name: {qualified_name}
- Kind: {kind}
- Module: {module}
- Signature: {signature or "(not available)"}
- Docstring: {docstring or "(none)"}

Public methods:
{member_text}

Source (absolute line numbers are shown before each line):
```
{source[:8000]}
```

Return JSON only:
{{
  "feature_explanation": "What this public entry does, in 1-3 sentences.",
  "business_description": "Which business capability it serves and when a caller uses it.",
  "business_rules": [
    {{
      "rule": "A constraint, validation, authorization, workflow, calculation or consistency rule enforced by this code.",
      "rule_type": "validation|authorization|workflow|calculation|consistency|contract",
      "condition": "The guard/condition, or empty.",
      "failure_mode": "What happens when violated, or empty.",
      "evidence_lines": [12]
    }}
  ]
}}

Rules:
1. Only state facts supported by the source; do not invent behavior.
2. evidence_lines must be absolute source line numbers shown in the snippet.
3. Skip null checks, type checks and framework boilerplate.
4. If there are no business rules, return an empty list.
5. Output valid JSON, no Markdown.

JSON:"""


def complete_json(prompt: str, max_tokens: int = 1400) -> dict | None:
    """Call the configured model and parse a JSON object response."""
    response = _call_llm(prompt, max_tokens=max_tokens, temperature=0.1)
    data = _parse_json(response)
    return data if isinstance(data, dict) else None


def explain_public_interface(
    *,
    qualified_name: str,
    kind: str,
    module: str,
    signature: str,
    docstring: str,
    source: str,
    members: list[str] | None = None,
) -> dict | None:
    """Explain one public interface entry (feature, description, rules)."""
    if not _get_llm_config():
        return None
    data = complete_json(
        public_interface_prompt(
            qualified_name=qualified_name,
            kind=kind,
            module=module,
            signature=signature,
            docstring=docstring,
            source=source,
            members=members,
        )
    )
    if data is None:
        return None
    rules = data.get("business_rules")
    if not isinstance(rules, list):
        rules = []
    return {
        "feature_explanation": str(data.get("feature_explanation") or "").strip(),
        "business_description": str(data.get("business_description") or "").strip(),
        "business_rules": [item for item in rules if isinstance(item, dict)],
    }

def merge_rule_pair(atom_a: dict, atom_b: dict) -> dict | None:
    """Suggest one canonical rule from two near-duplicate atoms.

    The model must cite both ``atom_id`` values; the caller rejects a response
    that does not, so a merge can never silently drop provenance.
    """
    if not _get_llm_config():
        return None
    prompt = f"""Merge two near-duplicate business rules into one canonical rule.

Rule A ({atom_a.get('atom_id')}):
- text: {atom_a.get('text')}
- type: {atom_a.get('rule_type')}
- condition: {atom_a.get('condition') or '(none)'}
- failure_mode: {atom_a.get('failure_mode') or '(none)'}

Rule B ({atom_b.get('atom_id')}):
- text: {atom_b.get('text')}
- type: {atom_b.get('rule_type')}
- condition: {atom_b.get('condition') or '(none)'}
- failure_mode: {atom_b.get('failure_mode') or '(none)'}

Return JSON only:
{{
  "merged_text": "One rule that preserves both meanings, or an empty string if they are not mergeable.",
  "rule_type": "validation|authorization|workflow|calculation|consistency|contract|business",
  "condition": "merged guard/condition, or empty.",
  "failure_mode": "merged failure behavior, or empty.",
  "source_atom_ids": ["{atom_a.get('atom_id')}", "{atom_b.get('atom_id')}"],
  "rationale": "Why they are the same rule."
}}

Rules:
1. Do not add facts that are absent from both rules.
2. If they differ in meaning (e.g. opposite conditions), set merged_text to "" and explain.
3. source_atom_ids must contain both input ids.
4. Output valid JSON, no Markdown.

JSON:"""
    data = complete_json(prompt, max_tokens=700)
    return data if isinstance(data, dict) else None


def synthesize_service_rules(rules: list[dict]) -> dict | None:
    """Synthesize service-level rules from existing rule atoms.

    Every output rule must cite one or more input ``atom_id`` values; the
    caller rejects a rule that does not, so service-level statements can never
    lose provenance.
    """
    if not _get_llm_config():
        return None
    import json as _json

    payload = [
        {
            "atom_id": item.get("atom_id"),
            "text": item.get("text"),
            "rule_type": item.get("rule_type"),
            "groups": item.get("groups") or [],
        }
        for item in rules
    ]
    prompt = f"""You are synthesizing the business rules of one service from its grouped interface rules.

Input rule atoms (JSON):
{_json.dumps(payload, ensure_ascii=False)}

Return JSON only:
{{
  "service_rules": [
    {{
      "statement": "A service-level invariant or capability rule.",
      "rule_type": "validation|authorization|workflow|calculation|consistency|contract|business",
      "kind": "invariant|capability",
      "groups": ["group keys this rule applies to"],
      "source_rule_ids": ["atom_id", "atom_id"],
      "rationale": "Why these atoms support this statement."
    }}
  ],
  "uncertainties": ["What could not be concluded from the input."]
}}

Rules:
1. Use only facts present in the input atoms; do not invent constraints.
2. Every service rule must cite at least one existing atom_id in source_rule_ids.
3. Prefer invariants that appear across multiple groups; keep group-specific rules as capability rules.
4. Merge duplicates but preserve all supporting atom ids.
5. Output valid JSON, no Markdown.

JSON:"""
    data = complete_json(prompt, max_tokens=1600)
    return data if isinstance(data, dict) else None
