"""Graph search capability tool (domain-scoped).

Two surfaces, one coroutine:

* **Agent-facing** (the only one the LLM sees via ``args_schema``):
  natural-language ``query`` → schema-grounded NL→Cypher pipeline
  (spec 019). Raw Cypher is not exposed here — an LLM hand-rolling
  ``(e:Employee {name: ...})`` against a schema whose identifier is
  ``fullName`` silently returned zero rows in prod, so the back-door
  was closed for agent callers.

* **Ops/test-facing** (accessible via ``tool.coroutine`` or direct
  import of the closure target): ``cypher_query`` is still honoured
  for hand-tuned queries, but every raw Cypher now runs through
  :func:`_validate_cypher_against_schema` and is rejected with a
  precise violation message when labels / relationship types /
  properties don't match the live schema.

Neo4j fulltext retrieval is intentionally unsupported: graph access
is treated purely as relationship reasoning over Cypher.
"""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ....context.request_context import get_current_user_id
from ....core.http_client import KnowledgeBaseClient
from ....core.instance_metadata import get_metadata_store
from ....core.types import Failure, RetrievalResult, Success
from ....generation.llm import LLMGenerator
from ...neo4j_search import neo4j_cypher_search
from .._formatting import format_confidence_tag
from .._wallclock import get_substep_timings, substep, with_wallclock

logger = structlog.get_logger()

# Matches the AKB graph-search upper bound (1–100, server default 20).
# We intentionally default to the server cap: high-fanout multi-hop
# traversals regularly return 30-80 rows and the previous value of 10
# silently clipped recall. Callers that want fewer rows still pass an
# explicit ``limit`` on the tool invocation.
_DEFAULT_LIMIT = 100
# Single, generous safety-net budget for the rendered schema. The
# whole schema — every label, every relationship type, every property
# — is rendered verbatim and only trimmed if the output would exceed
# this byte budget (which would itself indicate a pathologically large
# schema). No per-item or per-property caps: silent truncation was the
# root cause of the planner hallucinating "name" on Employee instead
# of the correct "fullName", so we prefer a larger prompt over a
# missing-field planner. Override via ``RA_GRAPH_SCHEMA_BUDGET`` when
# a smaller model context forces it.
_DEFAULT_SCHEMA_TEXT_BUDGET = 50_000


def _resolve_schema_text_budget() -> int:
    """Return the rendered-schema character budget.

    Honours ``RA_GRAPH_SCHEMA_BUDGET`` so operators can tune it without
    a code change; falls back to ``_DEFAULT_SCHEMA_TEXT_BUDGET``.
    """
    raw = os.environ.get("RA_GRAPH_SCHEMA_BUDGET", "").strip()
    if not raw:
        return _DEFAULT_SCHEMA_TEXT_BUDGET
    try:
        value = int(raw)
    except ValueError:
        return _DEFAULT_SCHEMA_TEXT_BUDGET
    return value if value > 0 else _DEFAULT_SCHEMA_TEXT_BUDGET


# Maximum hop-depth the validator accepts from planner-generated Cypher.
# Production traffic reviewed over 6 months peaks at ~5 hops; anything
# larger is almost always a planner mistake ("find everyone transitively
# connected to X"). Override via ``RA_GRAPH_MAX_HOP_DEPTH``.
_DEFAULT_MAX_HOP_DEPTH = 5
_max_hop_depth_warned = False


def _resolve_max_hop_depth() -> int:
    """Return the configured max hop-depth.

    Honours ``RA_GRAPH_MAX_HOP_DEPTH``; invalid values (non-integer or
    ``<= 0``) fall back to :data:`_DEFAULT_MAX_HOP_DEPTH` and emit one
    warning per process at first resolution.
    """
    global _max_hop_depth_warned
    raw = os.environ.get("RA_GRAPH_MAX_HOP_DEPTH", "").strip()
    if not raw:
        return _DEFAULT_MAX_HOP_DEPTH
    try:
        value = int(raw)
    except ValueError:
        if not _max_hop_depth_warned:
            logger.warning(
                "graph_max_hop_depth_invalid",
                raw=raw,
                fallback=_DEFAULT_MAX_HOP_DEPTH,
            )
            _max_hop_depth_warned = True
        return _DEFAULT_MAX_HOP_DEPTH
    if value < 1:
        if not _max_hop_depth_warned:
            logger.warning(
                "graph_max_hop_depth_invalid",
                raw=raw,
                fallback=_DEFAULT_MAX_HOP_DEPTH,
            )
            _max_hop_depth_warned = True
        return _DEFAULT_MAX_HOP_DEPTH
    return value


# Sized to fit a strict + fuzzy + label-scoped trio (plus headroom) in
# one plan. The planner LLM call is O(1) per turn; each extra candidate
# is one Neo4j read.
_DEFAULT_MAX_CYPHER_CANDIDATES = 6
_DEFAULT_SUFFICIENCY_THRESHOLD = 0.65
# Mutating Cypher keywords. Checked as whole words after comment and
# string-literal stripping so that comment-split variants (``CRE/**/ATE``),
# keywords embedded in search terms, and escaped identifiers cannot bypass
# the pre-flight read-only gate.
_FORBIDDEN_CYPHER_KEYWORDS = (
    "create",
    "merge",
    "set",
    "delete",
    "detach",
    "remove",
    "drop",
    "use",
    "load",
)
_FORBIDDEN_KEYWORD_RE = re.compile(
    r"\b(" + "|".join(_FORBIDDEN_CYPHER_KEYWORDS) + r")\b",
    re.IGNORECASE,
)
# ``CALL { ... }`` subqueries or any ``CALL <proc>`` form (including
# ``call apoc.*``) are blocked outright. The planner never emits CALL for
# read-only traversal; add a narrow allowlist if a future feature needs
# a specific read procedure.
_CALL_CLAUSE_RE = re.compile(r"\bcall\b", re.IGNORECASE)
# Comments are stripped with an empty replacement (no space) so that
# ``CRE/**/ATE`` re-fuses into ``CREATE`` for the keyword check. Line
# comments optionally consume their trailing newline for the same reason:
# ``DEL//...\nETE`` must not survive as ``DEL\nETE``.
_BLOCK_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT_RE = re.compile(r"//[^\n]*\n?")

_generator: LLMGenerator | None = None


class GraphSearchInput(BaseModel):
    """LLM-facing input schema for the domain graph capability.

    The raw ``cypher_query`` escape hatch is deliberately absent: agents
    must go through the NL→Cypher planner so every generated query is
    validated against the live schema. Ops callers that need direct
    Cypher invoke ``tool.coroutine(cypher_query=..., ...)`` directly.
    """

    query: str = Field(
        default="",
        description="Natural language graph question converted to read-only Cypher.",
    )
    limit: int = Field(
        default=_DEFAULT_LIMIT,
        description="Maximum number of graph results to return.",
    )


class SchemaReference(BaseModel):
    """A single (label, property) or chain reference used by a generated query.

    ``label`` + ``property`` enumerate a node/property pair the query
    accesses. ``chain`` is an optional list of ``(from_label, rel_type,
    to_label)`` triples describing a multi-hop traversal — when set, it
    is validated against the schema's connectable-chains enumeration.
    Both forms may appear in the same ``CypherPlan.references_used``
    list.
    """

    label: str = Field(description="A node label that appears in the schema.")
    property: str | None = Field(
        default=None,
        description=(
            "A property of that label that the queries access. Omit when "
            "no property of this label is referenced."
        ),
    )
    chain: list[tuple[str, str, str]] | None = Field(
        default=None,
        description=(
            "Optional chain self-declaration: ordered list of "
            "(from_label, rel_type, to_label) triples describing a "
            "multi-hop traversal. Validated against the schema's "
            "connectable-chains enumeration."
        ),
    )


class CypherDraft(BaseModel):
    """Structured NL->Cypher output."""

    cypher_query: str = Field(description="Single read-only Cypher query.")
    confidence: float = Field(default=0.0, description="Confidence score between 0 and 1.")
    notes: str = Field(
        default="",
        description="Short explanation of why this Cypher answers the question.",
    )
    references_used: list[SchemaReference] = Field(
        default_factory=list,
        description=(
            "Self-check: every (label, property) pair the query accesses. "
            "Validated against the schema before execution."
        ),
    )


class CypherPlan(BaseModel):
    """Structured NL->Cypher multi-candidate plan."""

    queries: list[str] = Field(
        default_factory=list,
        description=(
            "Two to six read-only Cypher queries ordered by expected value. "
            "Entity-name questions require at least one case-insensitive "
            "fuzzy candidate alongside any strict-equality candidate."
        ),
    )
    references_used: list[SchemaReference] = Field(
        default_factory=list,
        description=(
            "Self-check: enumerate every (label, property) pair referenced "
            "across all queries. The system validates this list against the "
            "schema before executing — incomplete or hallucinated references "
            "trigger an immediate replan."
        ),
    )
    notes: str = Field(
        default="",
        description="Brief rationale for candidate choices.",
    )
    initial_candidate_count: int = Field(
        default=2,
        description=(
            "How many top candidates to execute initially (1-3); the rest are kept as fallbacks."
        ),
    )


def _get_generator() -> LLMGenerator:
    """Lazy singleton for structured NL->Cypher generation."""
    global _generator
    if _generator is None:
        _generator = LLMGenerator()
    return _generator


def _normalize_cypher(raw: str) -> str:
    """Normalize LLM output to a bare Cypher statement."""
    text = raw.strip()
    if text.startswith("```"):
        text = text.removeprefix("```cypher").removeprefix("```")
        if text.endswith("```"):
            text = text[:-3]
    return text.strip().rstrip(";")


def _is_read_only_cypher(cypher_query: str) -> tuple[bool, str]:
    """Pre-flight read-only gate for Cypher sent to AKB.

    Defense-in-depth over AKB's authoritative server-side check. Comments
    and string literals are stripped before keyword matching so that
    comment-split mutations (``CRE/**/ATE``) and keywords legitimately
    embedded in search strings cannot bypass or trip the gate. Multi-
    statement queries (semicolons between statements) and ``CALL`` clauses
    — including ``CALL { ... }`` write subqueries — are rejected outright.
    """
    if not cypher_query or not cypher_query.strip():
        return False, "Cypher query is empty."
    without_block = _BLOCK_COMMENT_RE.sub("", cypher_query)
    without_line = _LINE_COMMENT_RE.sub("", without_block)
    without_strings = _strip_string_literals(without_line)
    # Reject semicolon-separated multi-statements. A trailing semicolon is
    # stripped by ``_sanitize_cypher_output``; anything remaining here is a
    # breakout attempt.
    if ";" in without_strings.rstrip().rstrip(";"):
        return False, "Cypher contains forbidden token: ';'"
    # ``CALL`` is checked before the keyword scan so that CALL subqueries
    # surface as the more informative "call" violation rather than hiding
    # behind an inner ``create`` / ``delete`` match.
    if _CALL_CLAUSE_RE.search(without_strings):
        return False, "Cypher contains forbidden token: 'call'"
    match = _FORBIDDEN_KEYWORD_RE.search(without_strings)
    if match is not None:
        return False, f"Cypher contains forbidden token: {match.group(1).lower()!r}"
    return True, ""


# Property-name heuristics for annotating the rendered schema. Pattern
# matching is purely on the property *name* — schemas often omit type
# information, so we cannot rely on it. Order matters: each property is
# assigned the first matching role.
_PROPERTY_ROLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("name", re.compile(r"name|title|label|display", re.IGNORECASE)),
    ("id", re.compile(r"^id$|.*_id$|.*Id$|^uuid$|.*Uuid$|^key$", re.IGNORECASE)),
    ("contact", re.compile(r"email|phone|url|website", re.IGNORECASE)),
    ("timestamp", re.compile(r"_at$|At$|date|time|created|updated", re.IGNORECASE)),
    (
        "numeric",
        re.compile(
            r"count|amount|value|score|number|qty|quantity|size|total|headcount",
            re.IGNORECASE,
        ),
    ),
)


def _classify_property_role(prop_name: str) -> str:
    """Heuristically tag a property by its likely semantic role."""
    for role, pattern in _PROPERTY_ROLE_PATTERNS:
        if pattern.search(prop_name):
            return role
    return "other"


def _annotate_label_properties(prop_names: list[str]) -> str:
    """Render a label's properties grouped by inferred role.

    The grouping makes "if you want to filter by name, use *this* key"
    a one-glance read for the planner. Properties not matching any
    heuristic fall into ``other:`` and are still listed.
    """
    grouped: dict[str, list[str]] = {}
    for name in prop_names:
        grouped.setdefault(_classify_property_role(name), []).append(name)
    parts: list[str] = []
    # Stable ordering so prompts are deterministic across requests.
    for role in ("name", "id", "contact", "numeric", "timestamp", "other"):
        if role in grouped:
            parts.append(f"{role}={', '.join(grouped[role])}")
    return " | ".join(parts)


def _build_schema_context(graph_schema: dict[str, Any], *, chains: tuple[Chain, ...] = ()) -> str:
    """Render the live schema with role-annotated properties.

    Every label, relationship type and property in ``graph_schema`` is
    rendered verbatim — no per-item or per-property caps. The only
    limit is a single generous total-character budget
    (``_resolve_schema_text_budget``) applied *last* as a safety net;
    when it fires the helper logs a warning and emits an explicit
    ``[truncated]`` marker so the planner's output is never silently
    grounded on a partial schema.
    """
    if not isinstance(graph_schema, dict):
        graph_schema = {}
    node_labels = graph_schema.get("node_labels", []) or []
    rel_types = graph_schema.get("relationship_types", []) or []

    node_lines: list[str] = []
    for node in node_labels:
        if not isinstance(node, dict):
            continue
        label = str(node.get("label", "")).strip()
        if not label:
            continue
        props = node.get("properties", []) or []
        prop_names = [
            str(p.get("name", "")).strip()
            for p in props
            if isinstance(p, dict) and str(p.get("name", "")).strip()
        ]
        if prop_names:
            node_lines.append(f"- {label} | {_annotate_label_properties(prop_names)}")
        else:
            node_lines.append(f"- {label} | (no properties)")

    rel_lines: list[str] = []
    for rel in rel_types:
        if not isinstance(rel, dict):
            continue
        rel_type = str(rel.get("type", "")).strip()
        if not rel_type:
            continue
        start = str(rel.get("from_label", rel.get("source_label", ""))).strip() or "?"
        end = str(rel.get("to_label", rel.get("target_label", ""))).strip() or "?"
        props = rel.get("properties", []) or []
        prop_names = [
            str(p.get("name", "")).strip()
            for p in props
            if isinstance(p, dict) and str(p.get("name", "")).strip()
        ]
        if prop_names:
            rel_lines.append(f"- ({start})-[:{rel_type}]->({end}) props={', '.join(prop_names)}")
        else:
            rel_lines.append(f"- ({start})-[:{rel_type}]->({end})")

    text = (
        "Node labels (use ONLY these labels and properties):\n"
        + ("\n".join(node_lines) if node_lines else "- (none)")
        + "\n\nRelationship types:\n"
        + ("\n".join(rel_lines) if rel_lines else "- (none)")
    )

    rendered_chains: list[str] = []
    if chains:
        cap = _resolve_max_hop_depth()
        rendered_chains = [_format_chain(c) for c in chains]
        chain_block_header = f"\n\nConnectable Chains (depth <= {cap}):\n"
        chain_lines = [f"- {line}" for line in rendered_chains]
        chain_block = chain_block_header + "\n".join(chain_lines)
        text = text + chain_block

    budget = _resolve_schema_text_budget()
    if chains and len(text) > budget:
        # Degradation rule: drop chains longest-first (they are the
        # least-common, most-expensive-to-render entries) until the
        # text fits, then emit a marker so the planner knows some
        # chains were omitted. Flat labels / rel types are never
        # dropped — they are the minimum ground truth.
        sorted_for_drop = sorted(
            range(len(chains)),
            key=lambda i: (-chains[i].total_max_hops, i),
        )
        kept_mask = [True] * len(chains)
        dropped = 0
        base_without_chain_block = text.split("\nConnectable Chains")[0]
        cap_local = _resolve_max_hop_depth()
        rendered_chains_local = list(rendered_chains)
        for idx in sorted_for_drop:
            if kept_mask[idx]:
                kept_mask[idx] = False
                dropped += 1
            kept_lines = [
                f"- {rendered_chains_local[j]}"
                for j in range(len(rendered_chains_local))
                if kept_mask[j]
            ]
            marker = f"\n[truncated: {dropped} chains omitted]"
            candidate = (
                base_without_chain_block
                + f"\n\nConnectable Chains (depth <= {cap_local}):\n"
                + ("\n".join(kept_lines) if kept_lines else "")
                + marker
            )
            if len(candidate) <= budget:
                text = candidate
                break
        else:
            marker = (
                f"\n[truncated: {dropped} chains omitted; raise RA_GRAPH_SCHEMA_BUDGET to see more]"
            )
            text = base_without_chain_block + marker
        logger.warning(
            "graph_schema_chain_block_truncated",
            chains_total=len(chains),
            chains_dropped=dropped,
            budget=budget,
        )
    if len(text) > budget:
        logger.warning(
            "graph_schema_context_truncated",
            full_length=len(text),
            budget=budget,
            label_count=len(node_lines),
            rel_count=len(rel_lines),
        )
        # Marker prevents the planner from silently trusting a
        # half-rendered schema section as complete.
        marker = "\n[truncated: schema exceeds render budget — raise RA_GRAPH_SCHEMA_BUDGET]"
        text = text[: budget - len(marker)] + marker
    return text


def _build_few_shot_examples(
    graph_schema: dict[str, Any],
    *,
    max_examples: int = 2,
    chains: tuple[Chain, ...] = (),
) -> str:
    """Emit copyable Cypher templates derived from the live schema.

    LLMs imitate concrete examples more reliably than they obey abstract
    rules. We pick up to ``max_examples`` labels that have a name-like
    property (``fullName``, ``name``, ``title``, ...) and emit one
    fuzzy-match query per label, using that label's actual property.
    Returns an empty string when no name-like property is present.
    """
    if not isinstance(graph_schema, dict):
        return ""
    examples: list[str] = []
    for node in graph_schema.get("node_labels", []) or []:
        if len(examples) >= max_examples:
            break
        if not isinstance(node, dict):
            continue
        label = str(node.get("label", "")).strip()
        if not label:
            continue
        name_prop: str | None = None
        for prop in node.get("properties", []) or []:
            if not isinstance(prop, dict):
                continue
            pname = str(prop.get("name", "")).strip()
            if pname and _classify_property_role(pname) == "name":
                name_prop = pname
                break
        if not name_prop:
            continue
        alias = label[0].lower() if label[0].isalpha() else "n"
        examples.append(
            f"# Find a {label} by name (case-insensitive fuzzy match):\n"
            f"MATCH ({alias}:{label}) "
            f"WHERE toLower({alias}.{name_prop}) CONTAINS toLower($term) "
            f"RETURN {alias} LIMIT 5"
        )
    # Multi-hop example: pick the shortest chain whose endpoints both
    # have a name-like property so the template stays executable.
    if chains:
        name_props_by_label: dict[str, str] = {}
        for node in graph_schema.get("node_labels", []) or []:
            if not isinstance(node, dict):
                continue
            label = str(node.get("label", "")).strip()
            for prop in node.get("properties", []) or []:
                if not isinstance(prop, dict):
                    continue
                pname = str(prop.get("name", "")).strip()
                if pname and _classify_property_role(pname) == "name":
                    name_props_by_label[label] = pname
                    break
        for chain in chains:
            if len(chain.hops) < 2:
                continue
            start_prop = name_props_by_label.get(chain.start_label)
            end_prop = name_props_by_label.get(chain.end_label)
            if not (start_prop and end_prop):
                continue
            start_var = chain.start_label[0].lower() if chain.start_label else "s"
            end_var = chain.end_label[0].lower() if chain.end_label else "e"
            if start_var == end_var:
                end_var = end_var + "2"
            traversal_parts: list[str] = [f"({start_var}:{chain.start_label})"]
            for idx, hop in enumerate(chain.hops):
                next_label = chain.labels[idx + 1] if idx + 1 < len(chain.labels) else "?"
                if idx == len(chain.hops) - 1:
                    next_token = f"({end_var}:{next_label})"
                else:
                    next_token = f"(:{next_label})"
                arrow = f"-[:{hop.rel_type}]->"
                if hop.direction == "reverse":
                    arrow = f"<-[:{hop.rel_type}]-"
                traversal_parts.append(f"{arrow}{next_token}")
            traversal = "".join(traversal_parts)
            examples.append(
                f"# Multi-hop: {chain.start_label} → {chain.end_label} "
                f"via {' → '.join(h.rel_type for h in chain.hops)}:\n"
                f"MATCH ({start_var}:{chain.start_label}) "
                f"WHERE toLower({start_var}.{start_prop}) CONTAINS toLower($term) "
                f"MATCH {traversal} "
                f"RETURN {end_var}.{end_prop} LIMIT $limit"
            )
            break
    if not examples:
        return ""
    return "Example queries (templates derived from your schema — adapt them):\n" + "\n\n".join(
        examples
    )


# --- Schema-aware Cypher validation -----------------------------------------
#
# The planner is instructed to use only labels, relationship types and
# property names that appear in the schema, but LLMs occasionally
# hallucinate keys (e.g. ``e.name`` on an ``Employee`` whose name field
# is actually ``fullName``). The helpers below build a structured index
# of the live schema and statically check planner-generated Cypher
# against it. Violations are advisory: callers re-rank candidates so
# clean ones run first and feed any violations into the repair prompt
# as actionable hints.


@dataclass(frozen=True)
class HopPattern:
    """A single parsed Cypher traversal segment.

    Produced by :func:`_iter_hop_patterns` from the extended regex pack.
    """

    rel_type: str
    direction: Literal["forward", "reverse", "undirected"]
    min_hops: int
    max_hops: int
    is_variable_length: bool


@dataclass(frozen=True)
class Chain:
    """An ordered sequence of :class:`HopPattern`s with known endpoints.

    Derived by BFS over :attr:`_SchemaIndex.rel_endpoints` up to
    ``RA_GRAPH_MAX_HOP_DEPTH``. ``labels`` captures the full label path
    (length == ``len(hops) + 1``) so rendering stays a pure projection
    with no schema lookups. Derived totals are computed eagerly so
    callers can sort/filter without re-walking ``hops``.
    """

    start_label: str
    end_label: str
    hops: tuple[HopPattern, ...]
    labels: tuple[str, ...]
    total_min_hops: int
    total_max_hops: int

    @classmethod
    def from_hops(
        cls,
        start_label: str,
        end_label: str,
        hops: tuple[HopPattern, ...],
        *,
        labels: tuple[str, ...] | None = None,
    ) -> Chain:
        resolved_labels = labels if labels is not None else (start_label, end_label)
        return cls(
            start_label=start_label,
            end_label=end_label,
            hops=hops,
            labels=resolved_labels,
            total_min_hops=sum(h.min_hops for h in hops),
            total_max_hops=sum(h.max_hops for h in hops),
        )


@dataclass(frozen=True)
class _SchemaIndex:
    """Structured view of the live graph schema for static validation.

    ``rel_endpoints`` stores the set of ``(from_label, rel_type,
    to_label)`` triples declared in the schema. It lets the validator
    flag reversed or mis-endpointed patterns (e.g. writing
    ``(d:Department)-[:REPORTS_TO]->(e:Employee)`` when the schema
    says REPORTS_TO goes the other way).

    ``chains`` caches the BFS enumeration of connectable entity chains;
    the planner prompt renders it so multi-hop questions can land a
    correct traversal on the first attempt instead of relying on the
    repair loop.
    """

    labels: frozenset[str]
    rel_types: frozenset[str]
    properties_per_label: dict[str, frozenset[str]]
    all_properties: frozenset[str]
    rel_endpoints: frozenset[tuple[str, str, str]]
    chains: tuple[Chain, ...] = field(default=())

    @property
    def is_empty(self) -> bool:
        return not (self.labels or self.rel_types or self.all_properties)


def _build_schema_index(graph_schema: dict[str, Any]) -> _SchemaIndex:
    """Index ``graph_schema`` for fast lookup during candidate validation."""
    labels: set[str] = set()
    rel_types: set[str] = set()
    properties_per_label: dict[str, frozenset[str]] = {}
    all_properties: set[str] = set()
    rel_endpoints: set[tuple[str, str, str]] = set()

    if isinstance(graph_schema, dict):
        for node in graph_schema.get("node_labels") or []:
            if not isinstance(node, dict):
                continue
            label = str(node.get("label", "")).strip()
            if not label:
                continue
            labels.add(label)
            props = {
                str(p.get("name", "")).strip()
                for p in (node.get("properties") or [])
                if isinstance(p, dict) and str(p.get("name", "")).strip()
            }
            properties_per_label[label] = frozenset(props)
            all_properties |= props
        for rel in graph_schema.get("relationship_types") or []:
            if not isinstance(rel, dict):
                continue
            rt = str(rel.get("type", "")).strip()
            if not rt:
                continue
            rel_types.add(rt)
            start = str(rel.get("from_label", rel.get("source_label", ""))).strip()
            end = str(rel.get("to_label", rel.get("target_label", ""))).strip()
            if start and end:
                rel_endpoints.add((start, rt, end))

    endpoints_frozen = frozenset(rel_endpoints)
    chains = _enumerate_chains(endpoints_frozen, max_depth=_resolve_max_hop_depth())
    return _SchemaIndex(
        labels=frozenset(labels),
        rel_types=frozenset(rel_types),
        properties_per_label=properties_per_label,
        all_properties=frozenset(all_properties),
        rel_endpoints=endpoints_frozen,
        chains=chains,
    )


# Hub-and-spoke schemas fan out as O(rel_types ^ depth); cap both the
# per-level frontier and the total chain count so enumeration cost stays
# bounded regardless of schema shape. The text-budget truncation already
# drops longest-first downstream — these caps only prevent the build
# itself from going quadratic.
_MAX_CHAIN_FRONTIER_PER_LEVEL = 1000
_MAX_TOTAL_CHAINS = 5000


def _enumerate_chains(
    rel_endpoints: frozenset[tuple[str, str, str]], *, max_depth: int
) -> tuple[Chain, ...]:
    """BFS enumerate every chain of length 1..max_depth over ``rel_endpoints``.

    Cycle prevention: extending with a triple adjacent to itself (same
    ``(from, rel, to)`` as the previous hop) is skipped; back-edges to
    the chain start via a *different* rel_type are kept. Enumeration is
    bounded by :data:`_MAX_CHAIN_FRONTIER_PER_LEVEL` and
    :data:`_MAX_TOTAL_CHAINS` so pathological schemas cannot blow up
    schema-context build time. Output is a deterministically sorted
    tuple so prompt caching stays stable.
    """
    if not rel_endpoints or max_depth < 1:
        return ()

    def _make_hop(rel_type: str) -> HopPattern:
        return HopPattern(
            rel_type=rel_type,
            direction="forward",
            min_hops=1,
            max_hops=1,
            is_variable_length=False,
        )

    frontier: list[Chain] = [
        Chain.from_hops(
            start_label=start,
            end_label=end,
            hops=(_make_hop(rel_type),),
            labels=(start, end),
        )
        for start, rel_type, end in sorted(rel_endpoints)
    ]
    all_chains: list[Chain] = list(frontier)
    by_start: dict[str, list[tuple[str, str]]] = {}
    for start, rel_type, end in rel_endpoints:
        by_start.setdefault(start, []).append((rel_type, end))

    depth = 1
    truncated = False
    while depth < max_depth and frontier:
        next_frontier: list[Chain] = []
        for chain in frontier:
            extensions = by_start.get(chain.end_label, [])
            last_hop = chain.hops[-1]
            for rel_type, next_label in extensions:
                # Skip the degenerate same-(from, rel, to) adjacency:
                # variable-length syntax is the idiomatic form for
                # repeated identical edges, so we do not enumerate them
                # as separate fixed chains.
                if rel_type == last_hop.rel_type and next_label == chain.end_label:
                    continue
                extended_hops = chain.hops + (_make_hop(rel_type),)
                extended_labels = chain.labels + (next_label,)
                next_frontier.append(
                    Chain.from_hops(
                        start_label=chain.start_label,
                        end_label=next_label,
                        hops=extended_hops,
                        labels=extended_labels,
                    )
                )
            if len(next_frontier) >= _MAX_CHAIN_FRONTIER_PER_LEVEL:
                truncated = True
                break
        if len(next_frontier) > _MAX_CHAIN_FRONTIER_PER_LEVEL:
            truncated = True
            next_frontier = next_frontier[:_MAX_CHAIN_FRONTIER_PER_LEVEL]
        all_chains.extend(next_frontier)
        if len(all_chains) >= _MAX_TOTAL_CHAINS:
            truncated = True
            all_chains = all_chains[:_MAX_TOTAL_CHAINS]
            break
        frontier = next_frontier
        depth += 1

    if truncated:
        logger.warning(
            "graph_schema_chain_enum_truncated",
            total_chains=len(all_chains),
            max_depth_reached=depth,
            frontier_cap=_MAX_CHAIN_FRONTIER_PER_LEVEL,
            total_cap=_MAX_TOTAL_CHAINS,
        )

    # Deterministic ordering: shortest first, then alphabetical on
    # start / end / rel_type sequence.
    return tuple(
        sorted(
            all_chains,
            key=lambda c: (
                c.total_min_hops,
                c.start_label,
                c.end_label,
                tuple(h.rel_type for h in c.hops),
            ),
        )
    )


def _format_chain(chain: Chain) -> str:
    """Render a :class:`Chain` as ``(Label)-[:REL]->(Label)`` text."""
    if not chain.hops:
        return f"({chain.start_label})"
    labels = chain.labels
    if len(labels) != len(chain.hops) + 1:
        # Defensive fallback: synthesise a minimal path when the label
        # sequence is malformed. Shouldn't happen for chains produced
        # by :func:`_enumerate_chains`.
        labels = (chain.start_label,) + ("?",) * (len(chain.hops) - 1) + (chain.end_label,)
    parts: list[str] = [f"({labels[0]})"]
    for idx, hop in enumerate(chain.hops):
        arrow = f"-[:{hop.rel_type}]->"
        if hop.direction == "reverse":
            arrow = f"<-[:{hop.rel_type}]-"
        parts.append(f"{arrow}({labels[idx + 1]})")
    return "".join(parts)


# Cypher pattern extractors. Conservative regexes — they intentionally
# under-match rather than risk false positives that would reject valid
# queries.
_NODE_PATTERN_RE = re.compile(r"\(\s*(\w+)((?:\s*:\s*\w+)+)")
# Capture `[alias:TYPE*bounds]`. `TYPE` is optional so callers can
# detect variable-length segments that forgot the type (e.g. `[*1..3]`)
# and flag them with a precise message.
_REL_PATTERN_RE = re.compile(
    r"\[\s*\w*\s*:\s*(\w+)(\s*\*\s*(?:\d+(?:\s*\.\.\s*\d*)?|\.\.\s*\d+)?)?",
)
# Variable-length without a type — used to flag `missing_rel_type`.
_REL_UNTYPED_VARLEN_RE = re.compile(r"\[\s*\w*\s*\*\s*(?:\d+(?:\s*\.\.\s*\d*)?|\.\.\s*\d+)?\s*\]")
_PROP_ACCESS_RE = re.compile(r"(?<![.\w])(\w+)\.(\w+)")
# Inline property map on a labelled node pattern: ``(e:Employee {name: 'X'})``.
# Captures the alias, the colon-delimited label chain, and the raw map body.
# The form ``{name: ...}`` is the silent-miss variant the ``e.propName``
# regex cannot catch — it's what tripped the Lars Bloch trace on prod.
_NODE_INLINE_MAP_RE = re.compile(r"\(\s*(\w*)\s*((?::\s*\w+\s*)+)\{([^}{]*)\}")
# Map key tokens inside the braces. Matches ``key:`` at the start of the
# body or after any comma, tolerating whitespace.
_INLINE_MAP_KEY_RE = re.compile(r"(?:^|,)\s*(\w+)\s*:")
_STRING_LITERAL_RE = re.compile(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"")
# Full relationship-pattern extractor: captures the left alias, the
# relationship type, the optional variable-length bounds, an optional
# arrow-head token, and the right alias. ``(\w+)`` for each side lets
# us map aliases back to their declared labels via ``alias_to_labels``.
# Directionality is encoded in whether the arrow is ``->`` (forward),
# ``<-`` (reverse), or undirected.
_REL_FULL_PATTERN_RE = re.compile(
    r"\(\s*(\w+)[^)]*\)\s*"  # left node: alias ...
    r"(<)?-\s*\[\s*\w*\s*:\s*(\w+)"  # `[alias:TYPE`
    r"(\s*\*\s*(?:\d+(?:\s*\.\.\s*\d*)?|\.\.\s*\d+)?)?"  # optional `*bounds`
    r"[^\]]*\]\s*-(>)?\s*"  # `]->`
    # Lookahead on the right node so chained patterns
    # (e.g. ``(a)-[:R]->(b)-[:R]->(c)``) all match — a consuming match
    # would skip every other segment.
    r"(?=\(\s*(\w+))",
    re.IGNORECASE,
)


def _parse_hop_bounds(raw: str | None, *, cap: int) -> tuple[int, int]:
    """Translate the `*bounds` fragment of a relationship pattern.

    ``None`` → fixed single hop ``(1, 1)``. ``""`` (just ``*``) →
    unbounded ``(1, cap)``. ``"n"`` → exact length ``(n, n)``.
    ``"m..n"`` → range ``(m, n)``. ``"..n"`` → upper-only ``(1, n)``.
    ``"m.."`` → lower-only ``(m, cap)``. Whitespace tolerated.
    """
    if raw is None:
        return 1, 1
    body = raw.strip()
    if body.startswith("*"):
        body = body[1:].strip()
    if not body:
        return 1, cap
    if ".." in body:
        lo_raw, _, hi_raw = body.partition("..")
        lo_raw = lo_raw.strip()
        hi_raw = hi_raw.strip()
        lo = int(lo_raw) if lo_raw else 1
        hi = int(hi_raw) if hi_raw else cap
        return lo, hi
    # Exact length.
    n = int(body)
    return n, n


def _iter_hop_patterns(
    cypher_no_strings: str, *, cap: int
) -> Iterator[tuple[HopPattern, re.Match[str]]]:
    """Yield a ``HopPattern`` for every typed relationship segment.

    Directionality follows the same convention as the validator:
    ``->`` is forward, ``<-`` is reverse, no arrow is undirected. The
    second tuple element is the raw regex match so callers can map
    aliases back to their declared labels.
    """
    for match in _REL_FULL_PATTERN_RE.finditer(cypher_no_strings):
        left_arrow = match.group(2)
        rel_type = match.group(3)
        bounds_raw = match.group(4)
        right_arrow = match.group(5)
        if not rel_type:
            continue
        try:
            min_hops, max_hops = _parse_hop_bounds(bounds_raw, cap=cap)
        except ValueError:
            continue
        if left_arrow and not right_arrow:
            direction: Literal["forward", "reverse", "undirected"] = "reverse"
        elif right_arrow and not left_arrow:
            direction = "forward"
        else:
            direction = "undirected"
        is_varlen = bool(bounds_raw and bounds_raw.strip().startswith("*"))
        yield (
            HopPattern(
                rel_type=rel_type,
                direction=direction,
                min_hops=min_hops,
                max_hops=max_hops,
                is_variable_length=is_varlen,
            ),
            match,
        )


def _strip_string_literals(cypher: str) -> str:
    """Replace string literals with empty strings so their contents do not
    confuse the property-access regex (e.g. ``'a.b@c.com'``)."""
    return _STRING_LITERAL_RE.sub("''", cypher)


def _validate_references_against_schema(
    references: list[SchemaReference], index: _SchemaIndex
) -> list[str]:
    """Validate the planner's self-declared (label, property) references.

    Cheaper and stricter than parsing Cypher: the planner enumerated
    exactly what it intended to use, so any mismatch is unambiguous. An
    empty list of references is treated as "no self-declaration" and
    returns no errors — the Cypher-text validator covers that case.
    """
    if index.is_empty or not references:
        return []
    errors: list[str] = []
    seen: set[tuple[str, str | None]] = set()
    seen_chains: set[tuple[tuple[str, str, str], ...]] = set()
    known_chain_endpoints = {
        (c.start_label, c.end_label, tuple(h.rel_type for h in c.hops)) for c in index.chains
    }
    for ref in references:
        label = (ref.label or "").strip()
        prop = (ref.property or "").strip() or None
        chain = tuple((str(a), str(b), str(c)) for a, b, c in (ref.chain or []))
        if chain:
            if chain in seen_chains:
                continue
            seen_chains.add(chain)
            if not index.chains:
                # No enumerated chains: fall back to segment-wise checks.
                for a, b, c in chain:
                    if a not in index.labels or c not in index.labels:
                        errors.append(
                            f"Self-declared chain segment '({a})-[:{b}]->({c})' "
                            f"names a label that is not in the schema."
                        )
                        break
                    if b not in index.rel_types:
                        errors.append(
                            f"Self-declared chain segment '({a})-[:{b}]->({c})' "
                            f"names a relationship type that is not in the schema."
                        )
                        break
                continue
            start_label = chain[0][0]
            end_label = chain[-1][2]
            rel_sequence = tuple(b for _a, b, _c in chain)
            key_chain = (start_label, end_label, rel_sequence)
            if key_chain not in known_chain_endpoints:
                rendered = "->".join(f"({a})-[:{b}]->({c})" for a, b, c in chain)
                errors.append(
                    f"Self-declared chain '{rendered}' is not a connectable "
                    "chain in the schema. Pick one from the Connectable "
                    "Chains block or express the traversal as a sequence of "
                    "single-hop steps that each appear in the schema."
                )
            continue
        if not label:
            continue
        key = (label, prop)
        if key in seen:
            continue
        seen.add(key)
        if label not in index.labels:
            sample = sorted(index.labels)[:5]
            errors.append(
                f"Self-declared reference uses unknown label '{label}'. "
                f"Available labels include: {sample}."
            )
            continue
        if prop is None:
            continue
        valid_props = index.properties_per_label.get(label, frozenset())
        if prop not in valid_props:
            available = sorted(valid_props)[:8]
            errors.append(
                f"Self-declared reference '{label}.{prop}' is not in the "
                f"schema. Available properties on '{label}': {available}."
            )
    return errors


def _validate_cypher_against_schema(
    cypher: str,
    index: _SchemaIndex,
    *,
    max_hop_depth: int = _DEFAULT_MAX_HOP_DEPTH,
) -> list[str]:
    """Return human-readable schema violations found in ``cypher``.

    Conservative validator: only flags references whose context is
    unambiguous (alias declared with a label, explicit relationship
    type). Untyped patterns and unrecognised left-hand identifiers are
    accepted to avoid false positives. The output is advisory — callers
    decide whether to drop, deprioritise, or merely log offending
    candidates.

    ``max_hop_depth`` enforces ``RA_GRAPH_MAX_HOP_DEPTH`` on
    variable-length segments: patterns whose upper bound exceeds the
    cap produce a precise violation instead of running an unbounded
    traversal against the backing graph.
    """
    if index.is_empty:
        return []

    cypher_no_strings = _strip_string_literals(cypher)
    errors: list[str] = []

    alias_to_labels: dict[str, set[str]] = {}
    for m in _NODE_PATTERN_RE.finditer(cypher_no_strings):
        alias = m.group(1)
        labels_for_alias = {tok.strip() for tok in m.group(2).split(":") if tok.strip()}
        alias_to_labels.setdefault(alias, set()).update(labels_for_alias)

    if index.labels:
        seen_label_errors: set[tuple[str, str]] = set()
        for alias, lbls in alias_to_labels.items():
            for lbl in lbls:
                if lbl in index.labels:
                    continue
                key = (alias, lbl)
                if key in seen_label_errors:
                    continue
                seen_label_errors.add(key)
                sample = sorted(index.labels)[:5]
                errors.append(
                    f"Unknown node label '{lbl}' (alias '{alias}'). "
                    f"Available labels include: {sample}."
                )

    # Variable-length without a relationship type: `-[*1..3]->`. Detect
    # these before the rel-type loop because the typed matcher would
    # silently skip them.
    seen_untyped_varlen: set[str] = set()
    for m in _REL_UNTYPED_VARLEN_RE.finditer(cypher_no_strings):
        snippet = m.group(0)
        if snippet in seen_untyped_varlen:
            continue
        seen_untyped_varlen.add(snippet)
        errors.append(
            f"Variable-length pattern '{snippet}' has no relationship type. "
            "Add a typed relationship (e.g. ':REL') to keep traversals bounded."
        )

    if index.rel_types:
        seen_rel_errors: set[str] = set()
        for m in _REL_PATTERN_RE.finditer(cypher_no_strings):
            rt = m.group(1)
            if not rt or rt in index.rel_types or rt in seen_rel_errors:
                continue
            seen_rel_errors.add(rt)
            sample = sorted(index.rel_types)[:5]
            varlen_fragment = m.group(2)
            if varlen_fragment:
                pattern_snippet = f"[:{rt}{varlen_fragment.strip()}]"
                errors.append(
                    f"Unknown relationship type '{rt}' (variable-length "
                    f"pattern '{pattern_snippet}'). "
                    f"Available types include: {sample}."
                )
            else:
                errors.append(
                    f"Unknown relationship type '{rt}'. Available types include: {sample}."
                )

    # Hop-cap and bounds checks via the unified HopPattern iterator.
    # Runs even when ``rel_endpoints`` is empty so pure depth issues
    # are still caught.
    seen_cap_errors: set[tuple[str, int]] = set()
    seen_inverted: set[tuple[str, int, int]] = set()
    total_max_hops_sum = 0
    for hop, _match in _iter_hop_patterns(cypher_no_strings, cap=max_hop_depth):
        total_max_hops_sum += hop.max_hops
        if hop.is_variable_length and hop.min_hops > hop.max_hops:
            key_inv = (hop.rel_type, hop.min_hops, hop.max_hops)
            if key_inv not in seen_inverted:
                seen_inverted.add(key_inv)
                errors.append(
                    f"Variable-length bounds '{hop.min_hops}..{hop.max_hops}' "
                    f"for ':{hop.rel_type}' are inverted. Fix the pattern."
                )
            continue
        if hop.max_hops > max_hop_depth:
            key_cap = (hop.rel_type, hop.max_hops)
            if key_cap not in seen_cap_errors:
                seen_cap_errors.add(key_cap)
                errors.append(
                    f"Variable-length pattern requests up to {hop.max_hops} "
                    f"hops of ':{hop.rel_type}', exceeding the configured cap "
                    f"of {max_hop_depth}. Narrow the upper bound or break the "
                    "traversal into steps."
                )
    # Sum-of-fixed-hops cap: when the query chains several fixed hops
    # whose individual bounds are fine but the total exceeds the cap.
    if total_max_hops_sum > max_hop_depth and not seen_cap_errors:
        errors.append(
            f"Traversal requests {total_max_hops_sum} total hops, exceeding "
            f"the configured cap of {max_hop_depth}. Shorten the chain or "
            "raise the RA_GRAPH_MAX_HOP_DEPTH env cap (not recommended above 10)."
        )

    # Relationship direction + endpoint labels. Only flags when BOTH
    # aliases resolve to labels (so untyped traversals stay silent),
    # the relationship type is known, and the resolved (from, rel, to)
    # triple does not exist in either direction. Conservative but
    # catches reversed / mis-endpointed patterns the type-only check
    # misses.
    if index.rel_endpoints:
        seen_endpoint_errors: set[tuple[str, str, str]] = set()
        for m in _REL_FULL_PATTERN_RE.finditer(cypher_no_strings):
            left_alias = m.group(1)
            left_arrow = m.group(2)
            rt = m.group(3)
            right_arrow = m.group(5)
            right_alias = m.group(6)
            if rt not in index.rel_types:
                continue  # already reported as unknown rel type
            left_labels = alias_to_labels.get(left_alias, set()) & index.labels
            right_labels = alias_to_labels.get(right_alias, set()) & index.labels
            if not left_labels or not right_labels:
                continue  # either side is untyped; stay conservative
            directed_right = bool(right_arrow) and not left_arrow
            directed_left = bool(left_arrow) and not right_arrow
            for l_lbl in left_labels:
                for r_lbl in right_labels:
                    forward = (l_lbl, rt, r_lbl) in index.rel_endpoints
                    reverse = (r_lbl, rt, l_lbl) in index.rel_endpoints
                    if directed_right:
                        ok = forward
                    elif directed_left:
                        ok = reverse
                    else:
                        ok = forward or reverse
                    if ok:
                        continue
                    key = (l_lbl, rt, r_lbl)
                    if key in seen_endpoint_errors:
                        continue
                    seen_endpoint_errors.add(key)
                    allowed = sorted(
                        f"({s})-[:{rt}]->({e})" for s, r, e in index.rel_endpoints if r == rt
                    )[:4]
                    errors.append(
                        f"Relationship '({l_lbl})-[:{rt}]->({r_lbl})' is not "
                        f"declared in the schema (direction and endpoint labels "
                        f"are checked). Allowed patterns for ':{rt}': {allowed}."
                    )

    seen_prop_errors: set[tuple[str, str]] = set()
    for m in _PROP_ACCESS_RE.finditer(cypher_no_strings):
        alias, prop = m.group(1), m.group(2)
        if alias in alias_to_labels:
            scoped_labels = [
                lbl for lbl in alias_to_labels[alias] if lbl in index.properties_per_label
            ]
            if not scoped_labels:
                continue
            if any(prop in index.properties_per_label[lbl] for lbl in scoped_labels):
                continue
            primary = scoped_labels[0]
            key = (primary, prop)
            if key in seen_prop_errors:
                continue
            seen_prop_errors.add(key)
            available = sorted(index.properties_per_label[primary])[:8]
            errors.append(
                f"Property '{prop}' is not defined on label '{primary}'. "
                f"Available properties on '{primary}': {available}."
            )
        else:
            # Untyped alias: only flag when the property does not exist
            # on ANY label in the schema. Catches truly hallucinated
            # property names without false-positive risk (we never know
            # which label the planner intended for an untyped pattern).
            if (
                index.all_properties
                and prop not in index.all_properties
                and (alias, prop) not in seen_prop_errors
            ):
                seen_prop_errors.add((alias, prop))
                errors.append(
                    f"Property '{prop}' does not appear on any label in "
                    f"the schema (used on untyped alias '{alias}'). "
                    f"Add a label scope so the property can be checked."
                )

    # Inline node-map properties: ``(e:Employee {name: 'X'})``. The
    # ``e.propName`` regex above never sees these because the ``.``
    # access form is absent. Scope checking is stricter here: the label
    # chain on the node pattern is authoritative, so unknown keys on a
    # known label are always flagged (no ``all_properties`` fallback).
    for m in _NODE_INLINE_MAP_RE.finditer(cypher_no_strings):
        label_tokens = {tok.strip() for tok in m.group(2).split(":") if tok.strip()}
        known_labels = [lbl for lbl in label_tokens if lbl in index.properties_per_label]
        map_body = m.group(3)
        for prop in _INLINE_MAP_KEY_RE.findall(map_body):
            if known_labels:
                if any(prop in index.properties_per_label[lbl] for lbl in known_labels):
                    continue
                primary = known_labels[0]
                key = (primary, prop)
                if key in seen_prop_errors:
                    continue
                seen_prop_errors.add(key)
                available = sorted(index.properties_per_label[primary])[:8]
                errors.append(
                    f"Property '{prop}' is not defined on label '{primary}' "
                    f"(inline map on '({primary})'). "
                    f"Available properties on '{primary}': {available}."
                )
            elif (
                index.all_properties
                and prop not in index.all_properties
                and ("__inline_map__", prop) not in seen_prop_errors
            ):
                seen_prop_errors.add(("__inline_map__", prop))
                errors.append(
                    f"Property '{prop}' (inline map) does not appear on "
                    f"any label in the schema. Add a label scope so the "
                    f"property can be checked."
                )

    return errors


async def _generate_cypher_query(
    *,
    question: str,
    schema_context: str,
    previous_error: str = "",
    previous_cypher: str = "",
    few_shot: str = "",
    schema_index: _SchemaIndex | None = None,
    max_hop_depth: int = _DEFAULT_MAX_HOP_DEPTH,
) -> tuple[str, str]:
    """Generate read-only Cypher from a natural language question.

    Shares the planner's schema-in-system-prompt, few-shot examples and
    ``references_used`` self-check with the multi-candidate path so the
    repair pass cannot silently regress to a pre-validator state. When
    the first draft fails static validation the function re-prompts
    once with the violations as a direct repair hint.
    """
    generator = _get_generator()
    base_system = (
        "You generate SAFE, READ-ONLY Cypher queries for Neo4j.\n"
        "Rules:\n"
        "- Return a single query only.\n"
        "- Use MATCH/OPTIONAL MATCH/WHERE/RETURN/WITH/ORDER BY/LIMIT only.\n"
        "- Use single-hop OR multi-hop traversals when needed to answer the question.\n"
        "- Never use CREATE, MERGE, SET, DELETE, REMOVE, DROP, APOC writes, or LOAD CSV.\n"
        "- Prefer relationship traversal and property filters; avoid fulltext procedures.\n"
        "- Keep query concise and deterministic.\n"
        "Schema grounding (mandatory):\n"
        "- The schema in this system message is the ground truth. Use ONLY "
        "labels, relationship types and property names that appear in it.\n"
        "- Self-check: populate `references_used` with every (label, "
        "property) pair the query accesses — the system validates it "
        "against the schema before execution."
    )
    sections = [base_system, "Schema:\n" + schema_context]
    if few_shot:
        sections.append(few_shot)
    system_prompt = "\n\n".join(sections)

    async def _draft(hint: str) -> CypherDraft:
        retry_context = ""
        if previous_error or hint:
            retry_context = "\nPrevious execution failed."
            if previous_cypher:
                retry_context += f"\nPrevious query:\n{previous_cypher}"
            merged_error = " | ".join(x for x in (previous_error, hint) if x)
            if merged_error:
                retry_context += f"\nError:\n{merged_error}"
            retry_context += "\nFix the query while preserving read-only constraints."
        user_prompt = (
            f"Question:\n{question}\n"
            f"{retry_context}\n\n"
            "If the question spans multiple entities, select a chain from "
            "the `Connectable Chains` block in the system prompt and "
            "express the whole traversal in this single query.\n"
            "Return JSON with fields: cypher_query, confidence, notes, "
            "references_used."
        )
        return await generator.generate_structured(
            response_model=CypherDraft,
            prompt=user_prompt,
            system_prompt=system_prompt,
            temperature=0.0,
            max_tokens=None,
            max_retries=2,
        )

    draft = await _draft(hint="")
    cypher = _normalize_cypher(draft.cypher_query)
    ok, reason = _is_read_only_cypher(cypher)
    if not ok:
        raise ValueError(reason)

    if schema_index is not None and not schema_index.is_empty:
        violations = _validate_references_against_schema(
            list(draft.references_used), schema_index
        ) + _validate_cypher_against_schema(cypher, schema_index, max_hop_depth=max_hop_depth)
        if violations:
            logger.info(
                "graph_repair_candidate_flagged",
                violations=violations[:4],
            )
            draft = await _draft(
                hint="Schema violations in previous draft: " + " | ".join(violations)[:600]
            )
            cypher = _normalize_cypher(draft.cypher_query)
            ok, reason = _is_read_only_cypher(cypher)
            if not ok:
                raise ValueError(reason)
    return cypher, draft.notes


_PLANNER_BASE_RULES = (
    "You generate SAFE, READ-ONLY Cypher queries for Neo4j.\n"
    "General rules:\n"
    "- Return 2 to 6 candidate queries ordered by expected value.\n"
    "- Use MATCH/OPTIONAL MATCH/WHERE/RETURN/WITH/ORDER BY/LIMIT only.\n"
    "- Never use CREATE, MERGE, SET, DELETE, REMOVE, DROP, APOC writes, or LOAD CSV.\n"
    "- Prefer relationship traversal and property filters; avoid fulltext procedures.\n"
    "- Keep queries concise and deterministic.\n"
    "Schema grounding (mandatory):\n"
    "- The schema in this system message is the ground truth. Use ONLY "
    "labels, relationship types and property names that appear in it; "
    "do not invent keys. Each label lists its properties grouped by "
    "role (`name=...`, `id=...`, `numeric=...`, etc.) — match by role "
    "to pick the right key.\n"
    "- Apply a label filter whenever the question clearly refers to a "
    "specific kind of entity in the schema. Avoid bare `MATCH (n)` "
    "when a label fits.\n"
    "- Self-check: populate `references_used` with every (label, "
    "property) pair your queries access. If you would otherwise leave "
    "it empty, your queries are almost certainly wrong — re-read the "
    "schema and try again.\n"
    "Entity-lookup robustness (mandatory when the question names a "
    "person, team, product or other proper-noun entity):\n"
    "- At least one candidate must use a case-insensitive fuzzy match "
    "against the relevant text property "
    "(`toLower(<n>.<prop>) CONTAINS toLower('<term>')` "
    "or `<n>.<prop> =~ '(?i).*<term>.*'`).\n"
    "- Strict equality on a name is allowed as one candidate but never "
    "as the only one — user input may differ in casing, spelling or "
    "middle names.\n"
    "- For multi-token names, include at least one candidate that "
    "matches on the distinctive token alone.\n"
    "Multi-hop traversal (mandatory when the question spans multiple "
    "entities):\n"
    "- When a question spans multiple entities, pick a chain from the "
    "`Connectable Chains` block and express the traversal in a single "
    "Cypher query. Use variable-length syntax (`*1..N`) for repeated "
    "same-type hops. Never emit a chain that is not in that block."
)


def _build_planner_system_prompt(schema_context: str, few_shot: str) -> str:
    """Compose the planner system prompt: rules + schema (contract) + examples.

    The schema lives in the system prompt rather than the user message
    because it is a *constraint*, not part of the request — LLMs follow
    constraints in system prompts more reliably.
    """
    sections = [_PLANNER_BASE_RULES, "Schema:\n" + schema_context]
    if few_shot:
        sections.append(few_shot)
    return "\n\n".join(sections)


async def _generate_cypher_candidates(
    *,
    question: str,
    schema_context: str,
    few_shot: str = "",
) -> tuple[list[str], str, int, list[SchemaReference]]:
    """Generate read-only Cypher candidates for ``question``.

    Returns the cleaned candidates, planner notes, the initial-execution
    count, and the planner's self-declared schema references. The plan
    must cover both strict and fuzzy lookups so a slightly-off spelling
    or a wrong assumption about property keys does not produce a silent
    empty result.
    """
    generator = _get_generator()
    system_prompt = _build_planner_system_prompt(schema_context, few_shot)
    prompt = (
        f"Question:\n{question}\n\n"
        "Return JSON with fields: queries, references_used, notes, "
        "initial_candidate_count.\n"
        "`queries` must contain 2-6 Cypher statements that together cover "
        "strict, fuzzy (case-insensitive CONTAINS) and label-scoped variants "
        "where appropriate. `initial_candidate_count` should be 2-3; the "
        "remainder are held as fallbacks. `references_used` must list every "
        "(label, property) pair your queries access — this is checked "
        "against the schema before execution."
    )
    plan = await generator.generate_structured(
        response_model=CypherPlan,
        prompt=prompt,
        system_prompt=system_prompt,
        temperature=0.0,
        max_tokens=None,
        max_retries=2,
    )

    cleaned: list[str] = []
    for q in plan.queries[:_DEFAULT_MAX_CYPHER_CANDIDATES]:
        normalized = _normalize_cypher(q)
        ok, reason = _is_read_only_cypher(normalized)
        if ok and normalized:
            cleaned.append(normalized)
        else:
            logger.warning(
                "graph_nl_to_cypher_candidate_rejected",
                reason=reason,
                candidate=q[:200],
            )
    if not cleaned:
        raise ValueError("No valid read-only Cypher candidates generated")
    initial = max(1, min(int(plan.initial_candidate_count or 1), len(cleaned)))
    return cleaned, plan.notes, initial, list(plan.references_used)


def _merge_ranked_results(results: list[RetrievalResult], top_k: int) -> list[RetrievalResult]:
    """Dedupe and rank merged retrieval results from multiple candidates."""
    merged: dict[str, RetrievalResult] = {}
    for item in results:
        key = item.id or item.content[:120]
        existing = merged.get(key)
        if existing is None or item.score > existing.score:
            merged[key] = item
    ranked = sorted(merged.values(), key=lambda r: r.score, reverse=True)
    return ranked[:top_k]


def _score_sufficiency(results: list[RetrievalResult], question: str) -> float:
    """Cheap heuristic sufficiency score from 0.0-1.0.

    Keeps latency low by avoiding additional LLM calls for scoring.
    """
    if not results:
        return 0.0

    score = 0.0
    top_score = max((r.score for r in results), default=0.0)
    score += min(top_score, 1.0) * 0.45
    score += min(len(results), 3) / 3 * 0.35

    question_terms = {t for t in question.lower().split() if len(t) > 3 and t.isalpha()}
    combined_content = " ".join(r.content.lower() for r in results[:3])
    if question_terms:
        overlap = sum(1 for t in question_terms if t in combined_content) / len(question_terms)
        score += min(overlap, 1.0) * 0.2

    return max(0.0, min(score, 1.0))


# Generic English stopwords used by the probe-term extractor. Kept
# domain-agnostic so the heuristic generalises beyond any single graph.
_PROBE_STOPWORDS: frozenset[str] = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "of",
        "for",
        "to",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "as",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "being",
        "have",
        "has",
        "had",
        "do",
        "does",
        "did",
        "can",
        "could",
        "should",
        "would",
        "will",
        "about",
        "into",
        "over",
        "after",
        "before",
        "please",
        "tell",
        "show",
        "find",
        "search",
        "get",
        "give",
        "know",
        "what",
        "why",
        "how",
        "who",
        "whom",
        "when",
        "where",
        "which",
    }
)

# Schema-driven heuristic for "this property holds a human-readable
# identifier". Matches the canonical naming conventions (``name``,
# ``fullName``, ``title``, ``displayName``, ``label``, ``...Name``) so
# the probe stays grounded in the live schema rather than a hardcoded
# property list.
_NAME_LIKE_PROPERTY_RE = re.compile(r"name|title|label|display", re.IGNORECASE)


def _collect_name_like_properties(graph_schema: dict[str, Any]) -> list[str]:
    """Pick name-like property keys from the live schema, deduplicated."""
    if not isinstance(graph_schema, dict):
        return []
    seen: set[str] = set()
    picks: list[str] = []
    for node in graph_schema.get("node_labels", []) or []:
        if not isinstance(node, dict):
            continue
        for prop in node.get("properties", []) or []:
            if not isinstance(prop, dict):
                continue
            name = str(prop.get("name", "")).strip()
            if name and _NAME_LIKE_PROPERTY_RE.search(name) and name not in seen:
                seen.add(name)
                picks.append(name)
    return picks


def _extract_probe_terms(question: str, *, max_terms: int = 3) -> list[str]:
    """Pick distinctive tokens from ``question`` for a fuzzy entity probe.

    Prefers Title-Case proper nouns; falls back to long non-stopword
    tokens. Returns ``[]`` when nothing distinctive is found so callers
    can skip the probe entirely.
    """
    raw_tokens = [t.strip(".,;:!?\"'()[]") for t in question.split()]
    seen: set[str] = set()
    picks: list[str] = []

    def _add(token: str) -> None:
        key = token.lower()
        if key and key not in seen:
            seen.add(key)
            picks.append(token)

    for t in raw_tokens:
        if len(t) >= 2 and t[:1].isupper() and t.lower() not in _PROBE_STOPWORDS:
            _add(t)
    if len(picks) < max_terms:
        for t in raw_tokens:
            if len(t) >= 4 and t.lower() not in _PROBE_STOPWORDS:
                _add(t)
                if len(picks) >= max_terms:
                    break
    return picks[:max_terms]


# Defense-in-depth for the only code path that still string-interpolates
# user-derived text into Cypher. ``name_properties`` originates from the
# live schema (trusted); we still validate the identifier shape before
# back-ticking. Terms must be strictly alphanumeric (plus a few safe
# punctuation marks); anything containing quote variants, backticks,
# comment markers, braces, or semicolons is dropped rather than
# sanitized, removing every known breakout surface.
_PROBE_PROPERTY_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PROBE_TERM_ALLOWED_RE = re.compile(r"^[A-Za-z0-9\u00C0-\u024F\- ]{1,64}$")
_PROBE_LABEL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_probe_terms(raw_terms: list[str]) -> list[str]:
    """Reject any term that could break out of a single-quoted literal."""
    safe: list[str] = []
    for term in raw_terms:
        if not term:
            continue
        if not _PROBE_TERM_ALLOWED_RE.fullmatch(term):
            continue
        safe.append(term.lower())
    return safe


def _safe_probe_properties(name_properties: list[str]) -> list[str]:
    """Keep only property keys that are bare Cypher identifiers."""
    return [prop for prop in name_properties if _PROBE_PROPERTY_NAME_RE.fullmatch(prop)]


def _safe_probe_labels(labels: list[str]) -> list[str]:
    """Keep only node labels that are bare Cypher identifiers."""
    return [lbl for lbl in labels if _PROBE_LABEL_RE.fullmatch(lbl)]


async def _entity_resolution_probe(
    *,
    question: str,
    client: KnowledgeBaseClient,
    name_properties: list[str],
    labels: list[str] | None = None,
    limit: int = 5,
) -> list[RetrievalResult]:
    """Case-insensitive fuzzy scan across schema-derived name properties.

    Diagnostic-only: surfaces candidate entities whose name-like fields
    contain any distinctive token of ``question``, so the agent can
    offer "did you mean X?" instead of declaring the entity absent.
    Property keys and labels are taken from the live schema (via
    :func:`_collect_name_like_properties` and :attr:`_SchemaIndex.labels`)
    and pass an identifier-shape whitelist before interpolation. Terms
    come from the user question and are whitelist-validated, not
    sanitized — a character outside the allowed set drops the term
    rather than attempting to escape it. When ``labels`` is provided,
    the scan is scoped to those labels to avoid label-less full scans
    on large graphs. Fails silently so a probe miss cannot convert a
    benign empty-result path into a failure.
    """
    safe_terms = _safe_probe_terms(_extract_probe_terms(question))
    safe_props = _safe_probe_properties(name_properties)
    if not safe_terms or not safe_props:
        return []
    term_literals = ", ".join(f"'{t}'" for t in safe_terms)
    prop_checks = " OR ".join(
        f"(n.`{prop}` IS NOT NULL AND toLower(toString(n.`{prop}`)) CONTAINS t)"
        for prop in safe_props
    )
    safe_labels = _safe_probe_labels(labels or [])
    if safe_labels:
        # Constrain MATCH to the known label set so the scan uses any
        # available label index instead of traversing every node in the
        # graph. Labels are rendered as an OR-chain of ``(n:Label)`` match
        # clauses because Cypher has no ``MATCH (n) WHERE any(l IN ...)``
        # short-circuit over label tests.
        label_clause = " OR ".join(f"n:{lbl}" for lbl in safe_labels)
        match_clause = f"MATCH (n) WHERE ({label_clause}) AND ({prop_checks})"
    else:
        match_clause = f"MATCH (n) WHERE {prop_checks}"
    cypher = (
        f"WITH [{term_literals}] AS terms "
        "UNWIND terms AS t "
        f"{match_clause} "
        "WITH DISTINCT n "
        "RETURN n "
        f"LIMIT {int(limit)}"
    )
    try:
        result = await neo4j_cypher_search(
            cypher_query=cypher,
            client=client,
            limit=limit,
        )
    except Exception as exc:  # noqa: BLE001 - diagnostic, must never raise
        logger.debug(
            "graph_nl_to_cypher_entity_probe_failed",
            error=str(exc),
            terms=safe_terms,
        )
        return []
    if isinstance(result, Success):
        return result.value
    if isinstance(result, Failure):
        # Auth / upstream-5xx failures deserve louder ops signal than a
        # routine empty-match; treat the error-string shape as the only
        # signal we have about the failure class.
        error_text = str(result.error)
        lowered = error_text.lower()
        elevated = (
            "http 401" in lowered
            or "http 403" in lowered
            or any(f"http 5{code}" in lowered for code in ("00", "01", "02", "03", "04"))
            or "unauthorized" in lowered
            or "forbidden" in lowered
        )
        log_fn = logger.warning if elevated else logger.debug
        log_fn(
            "graph_nl_to_cypher_entity_probe_failed",
            error=error_text,
            terms=safe_terms,
        )
    return []


async def _execute_candidates(
    *,
    candidates: list[str],
    client: KnowledgeBaseClient,
    limit: int,
) -> tuple[list[RetrievalResult], list[str]]:
    """Execute candidate Cypher queries in parallel and collect rows/errors."""
    tasks = [neo4j_cypher_search(cypher_query=q, client=client, limit=limit) for q in candidates]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    merged_rows: list[RetrievalResult] = []
    errors: list[str] = []
    for idx, res in enumerate(results):
        candidate_query = candidates[idx]
        if isinstance(res, Success):
            merged_rows.extend(res.value)
        elif isinstance(res, Failure):
            errors.append(f"{candidate_query} -> {res.error}")
        elif isinstance(res, Exception):
            errors.append(f"{candidate_query} -> {type(res).__name__}: {res}")
    return merged_rows, errors


_FUZZY_MATCH_NOTE = (
    "Entity-resolution note: the query's name(s) were not found verbatim. "
    "The rows below are the closest fuzzy matches from name-like properties "
    "in the live graph schema and are the most likely candidates for what "
    'the user meant. Use them to offer a "did you mean X?" correction in '
    "your answer rather than declaring the entity absent."
)


def _format_results(
    results: list[RetrievalResult],
    *,
    mode: str,
    labels: list[str],
    rel_types: list[str],
    fuzzy_matched: bool = False,
) -> str:
    """Format graph results as numbered text with schema hint.

    ``fuzzy_matched=True`` prepends a one-line note so the downstream
    agent can narrate the match as provisional rather than exact.
    """
    if not results:
        return "No graph results found."

    label_hint = ", ".join(labels[:8]) if labels else "unknown"
    rel_hint = ", ".join(rel_types[:8]) if rel_types else "unknown"
    lines: list[str] = []
    if fuzzy_matched:
        lines.append(_FUZZY_MATCH_NOTE)
        lines.append("")
    lines.extend(
        [
            f"Graph mode: {mode}",
            f"Schema snapshot: labels=[{label_hint}] relationships=[{rel_hint}]",
            "",
        ]
    )
    for i, item in enumerate(results, 1):
        header = f"[{i}] ID: {item.id} Score: {item.score:.4f} Source: {item.source}"
        ct = format_confidence_tag(item)
        if ct:
            header += f" {ct}"
        lines.append(f"{header}\n{item.content}")
        lines.append("")
    return "\n".join(lines).strip()


_HOP_CAP_KEYWORD = "exceeding the configured cap"
_hop_cap_seen: set[str] = set()


def _emit_hop_cap_violations(
    candidate_violations: list[list[str]],
    candidates: list[str],
    *,
    cap: int,
) -> None:
    """Log one WARNING per distinct query whose validator hit the cap.

    Subsequent turns re-use the process-level cache so noisy replans
    stay quiet; the first occurrence per *distinct* Cypher text still
    gets a structured log line to correlate with the retry loop.
    """
    for cypher, errs in zip(candidates, candidate_violations, strict=True):
        if not any(_HOP_CAP_KEYWORD in msg for msg in errs):
            continue
        fingerprint = cypher.strip()
        if fingerprint in _hop_cap_seen:
            continue
        _hop_cap_seen.add(fingerprint)
        logger.warning(
            "graph_search_hop_cap_exceeded",
            cypher_snippet=cypher[:200],
            cap=cap,
        )


# Clause boundaries that reset the running per-MATCH hop tally. A ``MATCH`` or
# ``OPTIONAL MATCH`` opens a traversal region; everything from the next keyword
# below onward is either a different traversal region or a projection/filter
# context where patterns (e.g. inside ``length(...)`` or ``WHERE`` predicates)
# must not be summed with the primary traversal.
_MATCH_CLAUSE_OPENER_RE = re.compile(
    r"\b(?:OPTIONAL\s+MATCH|MATCH)\b",
    re.IGNORECASE,
)
_MATCH_CLAUSE_TERMINATOR_RE = re.compile(
    r"\b(?:OPTIONAL\s+MATCH|MATCH|WHERE|RETURN|WITH|CALL|UNWIND|MERGE|CREATE|DELETE|SET|REMOVE|ORDER\s+BY|LIMIT|SKIP)\b",
    re.IGNORECASE,
)


def _iter_match_clause_spans(cypher_no_strings: str) -> Iterator[tuple[int, int]]:
    """Yield ``(start, end)`` character spans for every MATCH/OPTIONAL MATCH clause.

    The span starts right after the clause opener keyword and ends at the
    next clause keyword (``WHERE`` / ``RETURN`` / ``WITH`` / ``MATCH`` / ...)
    or end-of-string. Patterns inside ``RETURN length((...)...)`` or
    ``WHERE`` predicates therefore fall outside every span and are excluded
    from the hop-count tally.
    """
    for opener in _MATCH_CLAUSE_OPENER_RE.finditer(cypher_no_strings):
        start = opener.end()
        terminator = _MATCH_CLAUSE_TERMINATOR_RE.search(cypher_no_strings, start)
        end = terminator.start() if terminator else len(cypher_no_strings)
        if end > start:
            yield start, end


def _extract_executed_hop_metrics(cypher: str, *, cap: int) -> tuple[int, bool]:
    """Return (hop_count_max, used_variable_length) for ``cypher``.

    Semantics: ``hop_count_max`` is the longest logical path length a
    single matched row can span. We compute it per ``MATCH`` /
    ``OPTIONAL MATCH`` clause by summing ``max_hops`` across each
    relationship segment that actually belongs to a traversal, then
    take the max across clauses. Patterns that appear inside ``RETURN``
    projections (e.g. ``length((a)-[:R*1..5]->(b))``) or ``WHERE``
    predicates are intentionally excluded so they don't double-count
    the primary traversal.

    Falls back to a whole-query scan when no MATCH clause is found
    (e.g. raw ``OPTIONAL MATCH`` fragments in tests) so callers that
    pass a single pattern still get a sensible count.
    """
    if not cypher:
        return 1, False
    cypher_no_strings = _strip_string_literals(cypher)
    used_varlen = False
    any_hop = False
    clause_spans = list(_iter_match_clause_spans(cypher_no_strings))

    def _scan(segment: str) -> int:
        nonlocal used_varlen, any_hop
        local_total = 0
        for hop, _m in _iter_hop_patterns(segment, cap=cap):
            any_hop = True
            local_total += hop.max_hops
            if hop.is_variable_length:
                used_varlen = True
        return local_total

    if clause_spans:
        hop_count_max = 0
        for start, end in clause_spans:
            hop_count_max = max(hop_count_max, _scan(cypher_no_strings[start:end]))
    else:
        hop_count_max = _scan(cypher_no_strings)

    return (max(1, hop_count_max) if any_hop else 1, used_varlen)


_AKB_TRUNCATION_WARNING_PREFIXES: tuple[str, ...] = (
    "partial_result",
    "slow_query",
    "row_limit_reached",
)
_EXPLICIT_LIMIT_RE = re.compile(r"\blimit\s+(?:\$\w+|\d+)\b", re.IGNORECASE)
# Aggregation / existence shapes that legitimately return exactly N rows
# for reasons unrelated to truncation. When present, a ``rows ==
# requested_limit`` match is treated as a deliberate cardinality answer
# rather than a clipped result, so the advisory envelope stays quiet.
_AGGREGATION_RE = re.compile(
    r"\b(count|sum|avg|min|max|collect|stddev|percentile_disc|percentile_cont)\s*\(",
    re.IGNORECASE,
)
_EXISTS_SUBQUERY_RE = re.compile(r"\bexists\s*[({]", re.IGNORECASE)


def _detect_truncation(
    response_payload: dict[str, Any] | None,
    *,
    rows: list[Any],
    requested_limit: int,
    executed_cypher: str,
) -> tuple[bool, str | None]:
    """Decide whether the executed query clipped recall.

    AKB-declared truncation (warnings / metadata flags) always wins
    because the backend has privileged information. The row-count
    fallback is gated on the Cypher shape: a ``rows == requested_limit``
    match only flags truncation when the query carries an explicit
    ``LIMIT`` clause *and* contains no aggregation / ``EXISTS``
    subqueries, so exact-cardinality queries (``count(*)``, existence
    checks, targeted lookups that naturally return N rows) are not
    mis-reported as truncated.
    """
    if isinstance(response_payload, dict):
        warnings_raw = response_payload.get("warnings")
        if isinstance(warnings_raw, list):
            for item in warnings_raw:
                if not isinstance(item, str):
                    continue
                head = item.split(":", 1)[0].strip()
                if head in _AKB_TRUNCATION_WARNING_PREFIXES:
                    return True, "akb_warning"
        metadata_block = response_payload.get("metadata")
        if isinstance(metadata_block, dict) and len(rows) >= requested_limit:
            if metadata_block.get("partial") is True:
                return True, "row_limit"
            if metadata_block.get("more_available") is True:
                return True, "row_limit"
            if metadata_block.get("next_skip"):
                return True, "row_limit"

    if requested_limit <= 0 or len(rows) != requested_limit:
        return False, None
    cypher_no_strings = _strip_string_literals(executed_cypher or "")
    has_explicit_limit = bool(_EXPLICIT_LIMIT_RE.search(cypher_no_strings))
    has_aggregation = bool(
        _AGGREGATION_RE.search(cypher_no_strings) or _EXISTS_SUBQUERY_RE.search(cypher_no_strings)
    )
    if has_explicit_limit and not has_aggregation:
        return True, "row_limit"
    return False, None


def create_graph_search_tool(
    base_url: str,
    description: str,
    *,
    tool_name: str = "graph_search",
    sufficiency_threshold: float = _DEFAULT_SUFFICIENCY_THRESHOLD,
    max_candidates: int = _DEFAULT_MAX_CYPHER_CANDIDATES,
) -> StructuredTool:
    """Create a domain-scoped graph tool.

    Args:
        base_url: AKB base URL.
        description: Tool description shown to the LLM.
        tool_name: Registered tool/function name.
        sufficiency_threshold: Threshold (0-1) for adaptive candidate escalation.
        max_candidates: Maximum planner candidates to execute (bounded).
    """
    effective_threshold = max(0.0, min(float(sufficiency_threshold), 1.0))
    effective_max_candidates = max(1, min(int(max_candidates), _DEFAULT_MAX_CYPHER_CANDIDATES))

    async def _graph_search(
        query: str = "",
        cypher_query: str = "",
        limit: int = _DEFAULT_LIMIT,
    ) -> str:
        mode = "cypher" if cypher_query.strip() else "nl_to_cypher"
        user_id = get_current_user_id() or None
        client = KnowledgeBaseClient(base_url=base_url, user_id=user_id)

        store = get_metadata_store()
        labels = store.get_graph_labels(base_url) if store.is_initialized else []
        rel_types = store.get_graph_rel_types(base_url) if store.is_initialized else []
        graph_schema = store.get_static_graph(base_url) if store.is_initialized else {}
        schema_index = _build_schema_index(graph_schema)
        schema_context = _build_schema_context(graph_schema, chains=schema_index.chains)
        few_shot_examples = _build_few_shot_examples(graph_schema, chains=schema_index.chains)
        max_hop_depth = _resolve_max_hop_depth()
        executed_cypher: str = ""
        final_rows: list[RetrievalResult] = []
        final_response_payload: dict[str, Any] | None = None
        declared_chains: list[str] = []
        repair_attempted = False

        try:
            if mode == "cypher":
                normalized_cypher = _normalize_cypher(cypher_query)
                ok, reason = _is_read_only_cypher(normalized_cypher)
                if not ok:
                    return f"Graph search blocked unsafe Cypher query: {reason}"
                # Strict schema validation for direct Cypher. Unlike the
                # NL→Cypher path — where violations are advisory hints to
                # the repair loop — there is no LLM here to recover from
                # a silent 0-row miss, so we reject up front with a
                # precise violation list. The empty-schema short-circuit
                # below already skips this when the schema hasn't loaded.
                if not schema_index.is_empty:
                    cypher_violations = _validate_cypher_against_schema(
                        normalized_cypher,
                        schema_index,
                        max_hop_depth=max_hop_depth,
                    )
                    if cypher_violations:
                        logger.warning(
                            "graph_cypher_mode_schema_violations",
                            violations=cypher_violations[:5],
                            cypher=normalized_cypher[:200],
                        )
                        return (
                            "Graph search rejected the Cypher query "
                            "for schema violations:\n"
                            + "\n".join(f"  - {v}" for v in cypher_violations[:5])
                            + "\n\nRewrite the Cypher against the live "
                            "schema, or use the natural-language `query` "
                            "argument so the planner builds a "
                            "schema-grounded Cypher for you."
                        )
                executed_cypher = normalized_cypher
                with substep("cypher_mode_execution"):
                    result = await neo4j_cypher_search(
                        cypher_query=normalized_cypher,
                        client=client,
                        limit=limit,
                    )
            else:
                if not query.strip():
                    return (
                        "Graph query is empty. Provide a natural-language "
                        "`query` describing the graph question you want "
                        "answered."
                    )
                # Short-circuit NL->Cypher when the live schema is empty.
                # Without labels/relationships the planner returns a
                # sentinel Cypher ("No schema provided...") that the
                # executor happily ships; the agent then treats the
                # 1-row sentinel as a successful lookup and skips every
                # rescue path. Better to fail loudly and let the agent
                # fall back to the vector tool or ask for clarification.
                if schema_index.is_empty:
                    logger.warning(
                        "graph_search_empty_schema_skipped",
                        base_url=base_url[:60],
                        query=query[:120],
                        store_initialized=store.is_initialized,
                        graph_keys=sorted(graph_schema.keys())
                        if isinstance(graph_schema, dict)
                        else [],
                    )
                    return (
                        "Graph search is temporarily unavailable: the "
                        "knowledge-base schema has not been loaded "
                        "(no labels or relationships are known). Ask the "
                        "vector or perplexity tools instead, or retry "
                        "after the schema endpoint recovers."
                    )
                try:
                    with substep("nl_to_cypher_generation"):
                        (
                            generated_candidates,
                            notes,
                            planner_initial_count,
                            planner_references,
                        ) = await _generate_cypher_candidates(
                            question=query,
                            schema_context=schema_context,
                            few_shot=few_shot_examples,
                        )
                except Exception as exc:
                    logger.warning(
                        "graph_nl_to_cypher_generation_failed",
                        error=str(exc),
                        query=query[:120],
                    )
                    return f"Graph search failed (nl_to_cypher_generation): {exc}"

                generated_candidates = generated_candidates[:effective_max_candidates]

                # Schema validation. Two complementary checks:
                # 1. The planner's self-declared `references_used` —
                #    cheap, strict, catches enumerated mistakes.
                # 2. Regex parse of each Cypher candidate — catches
                #    references the planner forgot to enumerate.
                # Violations don't drop a candidate (validators are
                # conservative); they re-rank clean candidates ahead of
                # flagged ones and feed the repair hint when execution
                # ultimately yields nothing.
                with substep("schema_validation"):
                    reference_violations = _validate_references_against_schema(
                        planner_references, schema_index
                    )
                    candidate_violations: list[list[str]] = [
                        _validate_cypher_against_schema(
                            c, schema_index, max_hop_depth=max_hop_depth
                        )
                        for c in generated_candidates
                    ]
                _emit_hop_cap_violations(
                    candidate_violations, generated_candidates, cap=max_hop_depth
                )
                total_flagged = sum(1 for v in candidate_violations if v)
                if reference_violations or total_flagged:
                    logger.info(
                        "graph_nl_to_cypher_schema_validation",
                        candidates=len(generated_candidates),
                        flagged=total_flagged,
                        reference_violations=reference_violations[:4],
                        sample_violations=[
                            msg for errs in candidate_violations if errs for msg in errs[:2]
                        ][:6],
                    )
                if total_flagged:
                    order = sorted(
                        range(len(generated_candidates)),
                        key=lambda i: (1 if candidate_violations[i] else 0, i),
                    )
                    generated_candidates = [generated_candidates[i] for i in order]
                    candidate_violations = [candidate_violations[i] for i in order]

                initial_count = max(1, min(planner_initial_count, len(generated_candidates)))
                initial_candidates = generated_candidates[:initial_count]
                fallback_candidates = generated_candidates[initial_count:]
                executed_cypher = initial_candidates[0] if initial_candidates else ""

                with substep("initial_execution"):
                    merged_rows, errors = await _execute_candidates(
                        candidates=initial_candidates,
                        client=client,
                        limit=limit,
                    )
                sufficiency = _score_sufficiency(merged_rows, query)
                logger.info(
                    "graph_nl_to_cypher_sufficiency",
                    planner_initial_count=planner_initial_count,
                    initial_candidates=len(initial_candidates),
                    fallback_candidates=len(fallback_candidates),
                    configured_max_candidates=effective_max_candidates,
                    result_count=len(merged_rows),
                    sufficiency=round(sufficiency, 3),
                    threshold=round(effective_threshold, 3),
                )

                # Adaptive escalation: run remaining planned candidates only if needed.
                if sufficiency < effective_threshold and fallback_candidates:
                    with substep("fallback_execution"):
                        extra_rows, extra_errors = await _execute_candidates(
                            candidates=fallback_candidates,
                            client=client,
                            limit=limit,
                        )
                    merged_rows.extend(extra_rows)
                    errors.extend(extra_errors)
                    sufficiency = _score_sufficiency(merged_rows, query)

                # Repair path: trigger on any empty result, not only on
                # execution errors — a clean "0 rows" usually means a
                # schema-key mismatch or over-strict equality, both of
                # which the planner can fix on a second pass. Prefer
                # schema-validation violations as the hint when present:
                # they are the most actionable signal.
                if not merged_rows:
                    schema_violations = list(reference_violations) + [
                        msg for errs in candidate_violations for msg in errs
                    ]
                    if schema_violations:
                        repair_hint = (
                            "Schema violations in previous candidates: "
                            + " | ".join(schema_violations)[:600]
                        )
                    elif errors:
                        repair_hint = "; ".join(errors[:2])
                    else:
                        repair_hint = (
                            "Previous candidates returned 0 rows with no errors. "
                            "Likely a schema-key mismatch or over-strict equality. "
                            "Rewrite with (a) a label scope, (b) schema-confirmed "
                            "property names, and (c) a case-insensitive CONTAINS / "
                            "regex on the distinctive token(s) of the user input."
                        )
                    repair_attempted = True
                    try:
                        with substep("repair_generation"):
                            repaired_cypher, _ = await _generate_cypher_query(
                                question=query,
                                schema_context=schema_context,
                                previous_error=repair_hint,
                                previous_cypher=generated_candidates[0],
                                few_shot=few_shot_examples,
                                schema_index=schema_index,
                                max_hop_depth=max_hop_depth,
                            )
                        executed_cypher = repaired_cypher
                        with substep("repair_execution"):
                            repaired_rows, repaired_errors = await _execute_candidates(
                                candidates=[repaired_cypher],
                                client=client,
                                limit=limit,
                            )
                        merged_rows.extend(repaired_rows)
                        errors.extend(repaired_errors)
                        logger.info(
                            "graph_nl_to_cypher_repair_attempted",
                            triggered_by="empty_results" if not errors else "execution_errors",
                            repaired_rows=len(repaired_rows),
                            repaired_errors=len(repaired_errors),
                        )
                    except Exception as exc:
                        logger.warning(
                            "graph_nl_to_cypher_repair_generation_failed",
                            error=str(exc),
                            query=query[:120],
                        )

                # Last-chance probe: when planner + repair both yield
                # nothing, look for any node whose schema-derived
                # name-like property contains a distinctive token from
                # the question. Diagnostic, bounded, fail-silent.
                fuzzy_matched = False
                if not merged_rows:
                    name_properties = _collect_name_like_properties(graph_schema)
                    with substep("entity_probe"):
                        probe_rows = await _entity_resolution_probe(
                            question=query,
                            client=client,
                            name_properties=name_properties,
                            labels=sorted(schema_index.labels) if schema_index else None,
                            limit=5,
                        )
                    if probe_rows:
                        merged_rows.extend(probe_rows)
                        fuzzy_matched = True
                        logger.info(
                            "graph_nl_to_cypher_entity_probe_hit",
                            matches=len(probe_rows),
                        )

                for ref in planner_references:
                    if ref.chain:
                        rendered_chain = "->".join(f"({a})-[:{b}]->({c})" for a, b, c in ref.chain)
                        declared_chains.append(rendered_chain)

                if merged_rows:
                    ranked = _merge_ranked_results(merged_rows, top_k=limit)
                    final_rows = ranked
                    return _format_results(
                        ranked,
                        mode="nl_to_cypher",
                        labels=labels,
                        rel_types=rel_types,
                        fuzzy_matched=fuzzy_matched,
                    )

                candidate_preview = " | ".join(generated_candidates)
                error_preview = "; ".join(errors[:2]) if errors else "(none)"
                return (
                    "No graph results found.\n"
                    f"Generated candidates: {candidate_preview}\n"
                    f"Generator notes: {notes or '(none)'}\n"
                    f"Sufficiency score: {round(sufficiency, 3)}\n"
                    f"Execution errors: {error_preview}"
                )

            if isinstance(result, Failure):
                return f"Graph search failed ({mode}): {result.error}"
            if isinstance(result, Success):
                final_rows = list(result.value)
                return _format_results(
                    result.value,
                    mode=mode,
                    labels=labels,
                    rel_types=rel_types,
                )
            return "Graph search returned an unexpected response."
        finally:
            hop_count_max, used_variable_length = _extract_executed_hop_metrics(
                executed_cypher, cap=max_hop_depth
            )
            truncated, truncation_reason = _detect_truncation(
                final_response_payload,
                rows=list(final_rows),
                requested_limit=limit,
                executed_cypher=executed_cypher,
            )
            logger.info(
                "graph_search_complete",
                mode=mode,
                rows=len(final_rows),
                executed_cypher=executed_cypher[:200],
                hop_count_max=hop_count_max,
                used_variable_length=used_variable_length,
                truncated=truncated,
                truncation_reason=truncation_reason,
                declared_chains=declared_chains[:8],
                repair_attempted=repair_attempted,
                limit=limit,
                substep_timings_ms=get_substep_timings(),
            )
            await client.close()

    async def _graph_search_guarded(
        query: str = "",
        cypher_query: str = "",
        limit: int = _DEFAULT_LIMIT,
    ) -> str:
        """Wall-clock-bounded entry point. See ``_wallclock.with_wallclock``."""
        return await with_wallclock(
            lambda: _graph_search(
                query=query,
                cypher_query=cypher_query,
                limit=limit,
            ),
            tool_name=tool_name,
            log_extra={
                "mode": "cypher" if cypher_query.strip() else "nl_to_cypher",
                "query": (query or "")[:80],
            },
        )

    return StructuredTool.from_function(
        coroutine=_graph_search_guarded,
        name=tool_name,
        description=description,
        args_schema=GraphSearchInput,
    )
