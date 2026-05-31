# Spec 005: Retrieval Metadata Enrichment — Surfacing Context Signals to the LLM

**Status**: Implemented and verified (v2)
**Created**: 2026-04-09
**Last Updated**: 2026-04-10
**Depends on**: AKB PR #21520 (merged — node confidence scoring in Neo4j)
**Triggered by**: Christian's page-number correlation issue (2026-04-09)
**Validated**: Golden suite 15/15 pass after implementation (2026-04-10)

---

## 1. Problem Statement

The LRA retrieval pipeline stores rich metadata per result — page numbers, section
headings, document categories, confidence scores, element types, date references —
but **almost none of it reaches the LLM**. Tool formatters currently show only
`Score`, `Source`, and (for vector) `DocumentTitle`. Everything else is carried
through the pipeline but dropped at the last mile: the text the LLM actually
reasons over.

This causes concrete failures:

| Symptom | Root Cause | User Impact |
|---------|-----------|-------------|
| "Who is shown on page 3?" → vague answer | `page_number` not in LLM context | Cannot correlate content to pages |
| LLM treats authoritative org-chart data same as LLM-extracted topics | `confidence_score` not visible | No reliability awareness |
| "What section discusses X?" → no structural reference | `section_heading` not surfaced | Cannot locate content in documents |
| Answers don't reference document validity periods | `valid_from`/`valid_to` hidden | Stale data treated as current |

### Current State (Before)

**Vector search** tool output the LLM sees:
```
[1] ID: chunk-789 Score: 0.8500 Source: weaviate DataSource: emagine DocumentTitle: Annual Report
The company achieved revenue growth of 15% year over year...
```

**Graph search** tool output the LLM sees:
```
[1] ID: emp-123 Score: 0.9200 Source: neo4j
fullName: Marcel Lehmann | department: Engineering | role: VP Engineering
```

**SQL search** tool output the LLM sees:
```
SQL Query: SELECT avg_rate FROM rates WHERE ...
Resolution: template_matched
Confidence: 0.95
Row Count: 3

Results:
| role_name | country_code | avg_rate |
|-----------|-------------|----------|
| Java Dev  | DE          | 85.00    |
```

**RAG path** (`generation/llm.py :: _format_context`) the LLM sees:
```
[1] (relevance: 0.85)
The company achieved revenue growth of 15%...
```

In every case, available metadata (`page_number`, `section_heading`,
`confidence_score`, `document_category`, `primary_element_type`,
`valid_from`/`valid_to`, `date_references`) is present on
`RetrievalResult.metadata` but **never formatted** into the text the LLM reasons
over.

---

## 2. Design Principles

1. **Separation of Concerns** — Metadata extraction, metadata selection, and
   formatting are distinct responsibilities handled by distinct modules. Source-
   specific extraction logic lives in source-specific modules; shared formatting
   lives in a shared module.

2. **Source-appropriate signals** — Vector results carry document/chunk metadata
   (pages, sections, categories). Graph results carry entity metadata (confidence
   tiers, relationship context). SQL results carry query metadata (resolution
   method, confidence). Each gets a tailored enrichment, not a one-size-fits-all.

3. **Dynamic allowlist, not hardcoded fields** — The metadata tag builder iterates
   a declared allowlist tuple. Adding a new field means adding one entry to the
   tuple — no formatter logic changes. This makes the system extensible without
   touching formatting code.

4. **Graceful absence** — Every field is optional. When metadata is missing
   (`None`, empty string, empty list), the field is silently omitted. No
   placeholder text, no "N/A". The LLM never sees noise from absent fields.

5. **Compact representation** — Metadata is appended as pipe-separated tags on a
   single line below the header, not interleaved into content. This keeps content
   readable and metadata scannable. Tag format: `Key: value`.

6. **Zero-overhead when nothing is available** — If no metadata fields are
   populated for a result, no metadata line is emitted. The output looks exactly
   as it does today.

7. **No new LLM calls** — This is purely a formatting/prompt change. No
   additional inference, no new graph nodes, no new tools.

8. **LLM-as-interpreter** — Metadata is presented as soft signals. The system
   prompt explains what each signal means and how to use it, but never forces
   hard decisions. The LLM synthesizes signals contextually.

---

## 3. Architecture

### 3.1 Module Responsibility Map

```
RetrievalResult (core/types.py)
 ├── .confidence_score property  ← NEW: centralized extraction
 │
 ├── Used by:
 │
 ├── tools/definitions/_metadata.py          ← EXISTING: document title helpers
 │   ├── extract_document_title()            (existing, unchanged)
 │   ├── extract_document_id()               (existing, unchanged)
 │   └── extract_vector_metadata_tags()      ← NEW: vector/chunk metadata builder
 │
 ├── tools/definitions/_formatting.py        ← NEW MODULE: shared formatting
 │   ├── format_confidence_tag()             ← shared by vector + graph
 │   └── format_metadata_line()              ← joins tags into pipe-delimited line
 │
 ├── tools/definitions/retrieval/domain_search.py
 │   └── _format_results_as_numbered_text()  ← MODIFIED: adds metadata line
 │
 ├── tools/definitions/graph/graph_search.py
 │   └── _format_results()                   ← MODIFIED: adds confidence tag
 │
 └── generation/llm.py
     └── _format_context()                   ← MODIFIED: adds metadata line (RAG path)
```

### 3.2 Why Separate Modules?

| Responsibility | Module | Rationale |
|---------------|--------|-----------|
| Confidence extraction from nested metadata | `core/types.py` (property on `RetrievalResult`) | Single source of truth; both graph and vector paths use the same extraction logic regardless of where `confidence_score` is nested (`raw_columns` vs top-level) |
| Document/chunk metadata extraction | `tools/definitions/_metadata.py` | Already owns title/ID extraction; natural home for chunk-level signals (page, section, category) |
| Shared formatting primitives | `tools/definitions/_formatting.py` | Both vector and graph formatters need confidence tag formatting; DRY without coupling them to each other |
| Vector tool output formatting | `domain_search.py` | Owns the numbered citation format for vector results |
| Graph tool output formatting | `graph_search.py` | Owns the schema-annotated format for graph results |
| RAG context formatting | `generation/llm.py` | Owns the legacy RAG path (non-agent, direct generation) |

### 3.3 Data Flow (After)

**Vector search path**:
```
AKB response
 → weaviate_search.py: builds RetrievalResult with full metadata dict
 → domain_search.py: _format_results_as_numbered_text()
   → _metadata.extract_document_title(r.metadata)          # existing
   → _metadata.extract_vector_metadata_tags(r.metadata)    # NEW
   → _formatting.format_confidence_tag(r)                  # NEW (shared)
   → _formatting.format_metadata_line(tags)                # NEW (shared)
   → emit header + metadata line + content
 → ToolMessage.content → LLM sees enriched text
```

**Graph search path**:
```
AKB response
 → neo4j_search.py: builds RetrievalResult with raw_columns in metadata
 → graph_search.py: _format_results()
   → _formatting.format_confidence_tag(item)               # NEW (shared)
   → emit header with confidence + content
 → ToolMessage.content → LLM sees confidence-enriched text
```

**SQL search path** (unchanged — already includes confidence):
```
AKB response → sql_retrieval.py: _format_response()
 → already emits "Confidence: {value}" and "Resolution: {method}"
 → no changes needed
```

**RAG path** (non-agent direct generation):
```
RetrievalResult list
 → llm.py: _format_context()
   → _metadata.extract_vector_metadata_tags(item.metadata) # NEW
   → _formatting.format_confidence_tag(item)               # NEW
   → emit [i] (relevance: X.XX) + metadata line + content
```

---

## 4. Detailed Design

### 4.1 `RetrievalResult.confidence_score` Property

**File**: `src/retrieval_agent/core/types.py`

Centralizes confidence extraction for both graph and vector paths. Graph results
store confidence inside `metadata["raw_columns"]["confidence_score"]`. Vector
results store it at `metadata["confidence_score"]`.

```python
@property
def confidence_score(self) -> float | None:
    """Extract confidence_score from metadata if present and valid.

    Checks raw_columns (graph path) first, then top-level metadata
    (vector path). Returns None when absent or out of range.
    """
    raw = self.metadata.get("raw_columns", {})
    cs = raw.get("confidence_score") if isinstance(raw, dict) else None
    if cs is None:
        cs = self.metadata.get("confidence_score")
    if isinstance(cs, (int, float)) and 0.0 <= float(cs) <= 1.0:
        return float(cs)
    return None
```

**Design choice**: Property, not a stored field. Confidence may come from
different nesting levels depending on source. A property abstracts this away
from all consumers.

### 4.2 Vector Metadata Tags — Allowlist Architecture

**File**: `src/retrieval_agent/tools/definitions/_metadata.py`

The allowlist is a tuple of `(metadata_key, display_label, value_formatter)` triples.
Adding a new field means appending one tuple entry. No formatting logic changes.

```python
_VECTOR_METADATA_ALLOWLIST: tuple[tuple[str, str, Callable | None], ...] = (
    ("page_number",         "Page",        None),
    ("section_heading",     "Section",     None),
    ("document_category",   "Category",    None),
    ("primary_element_type","ElementType", None),
    ("valid_from",          "ValidFrom",   None),
    ("valid_to",            "ValidTo",     _skip_empty_string),
    ("date_references",     "DateRefs",    _format_date_refs),
)


def extract_vector_metadata_tags(metadata: dict[str, Any]) -> list[str]:
    """Build metadata tags from available chunk-level fields.

    Iterates the allowlist and emits 'Label: value' for each present,
    non-empty field. Returns an empty list when nothing is available.
    """
    tags: list[str] = []
    for key, label, formatter in _VECTOR_METADATA_ALLOWLIST:
        raw = metadata.get(key)
        if raw is None:
            continue
        if formatter is not None:
            value = formatter(raw)
            if value is None:
                continue
        else:
            value = str(raw).strip()
            if not value:
                continue
        tags.append(f"{label}: {value}")
    return tags
```

**Value formatters** handle edge cases per field type:

```python
def _skip_empty_string(value: Any) -> str | None:
    """Return None for empty strings (valid_to is often '')."""
    s = str(value).strip()
    return s if s else None


def _format_date_refs(value: Any) -> str | None:
    """Format date_references list compactly."""
    if not isinstance(value, list) or not value:
        return None
    return ", ".join(str(d) for d in value[:5])
```

### 4.3 Shared Formatting Primitives

**File**: `src/retrieval_agent/tools/definitions/_formatting.py` (NEW)

```python
"""Shared formatting primitives for tool output metadata enrichment."""

from ...core.types import RetrievalResult


def format_confidence_tag(result: RetrievalResult) -> str | None:
    """Format confidence score as a display tag, or None if absent."""
    cs = result.confidence_score
    if cs is None:
        return None
    return f"Confidence: {cs:.2f}"


def format_metadata_line(tags: list[str]) -> str:
    """Join metadata tags into a single pipe-delimited line.

    Returns empty string when no tags are available, ensuring zero
    visual overhead when metadata is absent.
    """
    if not tags:
        return ""
    return "    " + " | ".join(tags)
```

**Design choice**: The 4-space indent on the metadata line visually subordinates
it to the header. It's metadata *about* the result, not part of the result ID/score
header that frontends parse.

### 4.4 Vector Formatter Changes

**File**: `src/retrieval_agent/tools/definitions/retrieval/domain_search.py`

```python
from .._formatting import format_confidence_tag, format_metadata_line
from .._metadata import extract_document_title, extract_vector_metadata_tags

def _format_results_as_numbered_text(...) -> str:
    # ...
    for i, r in enumerate(results, 1):
        content = r.content
        if len(content) > max_chars_per_chunk:
            content = content[:max_chars_per_chunk] + f"\n[… truncated ...]"

        header = f"[{i}] ID: {r.id} Score: {r.score:.4f} Source: {r.source} DataSource: {domain_id}"

        # Document title (existing behavior)
        if isinstance(r.metadata, dict):
            document_title = extract_document_title(r.metadata)
            if document_title:
                header += f" DocumentTitle: {document_title}"

        # Metadata enrichment
        tags: list[str] = []
        confidence_tag = format_confidence_tag(r)
        if confidence_tag:
            tags.append(confidence_tag)
        if isinstance(r.metadata, dict):
            tags.extend(extract_vector_metadata_tags(r.metadata))

        meta_line = format_metadata_line(tags)
        if meta_line:
            blocks.append(f"{header}\n{meta_line}\n{content}")
        else:
            blocks.append(f"{header}\n{content}")
    # ...
```

### 4.5 Graph Formatter Changes

**File**: `src/retrieval_agent/tools/definitions/graph/graph_search.py`

Graph results don't carry page/section/category metadata — they're entity
nodes, not document chunks. Only `confidence_score` applies.

```python
from .._formatting import format_confidence_tag

def _format_results(...) -> str:
    # ...
    for i, item in enumerate(results, 1):
        header = f"[{i}] ID: {item.id} Score: {item.score:.4f} Source: {item.source}"
        confidence_tag = format_confidence_tag(item)
        if confidence_tag:
            header += f" {confidence_tag}"
        lines.append(f"{header}\n{item.content}")
        lines.append("")
    # ...
```

### 4.6 RAG Path Formatter Changes

**File**: `src/retrieval_agent/generation/llm.py`

The legacy `_format_context()` method (used by the non-agent direct generation
path) also benefits from metadata enrichment.

```python
from ..tools.definitions._metadata import extract_vector_metadata_tags
from ..tools.definitions._formatting import format_confidence_tag, format_metadata_line

def _format_context(self, context: list[RetrievalResult | dict[str, Any]]) -> str:
    # ...
    for i, item in enumerate(context, 1):
        if isinstance(item, dict):
            score = item.get("score", 0.0)
            content = item.get("content", "")
            metadata = item.get("metadata", {})
        else:
            score = item.score
            content = item.content
            metadata = item.metadata if isinstance(item.metadata, dict) else {}

        header = f"[{i}] (relevance: {score:.2f})"

        tags: list[str] = []
        if not isinstance(item, dict):
            ct = format_confidence_tag(item)
            if ct:
                tags.append(ct)
        tags.extend(extract_vector_metadata_tags(metadata) if metadata else [])

        meta_line = format_metadata_line(tags)
        if meta_line:
            items.append(f"{header}\n{meta_line}\n{content}")
        else:
            items.append(f"{header}\n{content}")

    return "\n\n".join(items)
```

### 4.7 System Prompt Enrichment

**File**: `src/retrieval_agent/graph/nodes/agent.py`

A new `<retrieval_metadata>` block is appended to the system prompt, explaining
what each metadata signal means and how the LLM should use it. This is injected
via `_build_system_prompt` into the `tool_guide` string.

```xml
<retrieval_metadata>
Search results may include metadata tags below the header line. Use these signals
to provide more precise, trustworthy, and context-rich answers.

**Confidence** (0.0–1.0) — How reliable the source data is:
- 1.0 = authoritative (structured data, org charts, rate databases)
- 0.7–0.9 = high confidence (clear information, minor ambiguity)
- 0.5–0.7 = moderate (LLM-extracted, some interpretation needed)
- below 0.5 = low (significant interpretation or weak evidence)
When multiple results address the same question, prefer higher-confidence sources.
If you must use low-confidence data, mention the uncertainty. Do NOT refuse to
answer based on confidence alone — it is a soft signal, not a filter.

**Page** — The page number in the source document where this content appears.
Use it to tell the user exactly where to find information: "This is discussed on
page 3 of the Annual Report [1]." When a user asks about a specific page, match
against this field.

**Section** — The section heading this content falls under in the source document.
Use it for structural references: "In the 'Risk Assessment' section of the policy
document [2]..." Helps the user navigate the original document.

**Category** — The document category (e.g., "policy", "report", "contract").
Use it to qualify the source type: "According to the company's policy documents [1]..."

**ElementType** — The type of content element (e.g., Title, NarrativeText, Table,
ListItem, Image). Use it to understand content structure — a Table result may need
different synthesis than a NarrativeText paragraph.

**ValidFrom / ValidTo** — The validity period of the source document. When present,
check if the information is current. Mention temporal context: "Based on the 2024
rate card (valid from 2024-01-01) [1]..." If multiple results have different validity
periods, prefer the most recent.

**DateRefs** — Specific dates mentioned in the content. Helps with temporal queries:
"when did X happen?" — cross-reference these dates with the user's question.

When metadata is absent for a result, it simply means the information wasn't
captured during document processing. Do not infer anything from absence.
</retrieval_metadata>
```

**Token cost**: ~350 tokens. This is a one-time cost per request, amortized across
all tool calls. Negligible relative to a typical 8K–32K context window.

**Placement**: Appended inside `_build_system_prompt()` as part of the `tool_guide`
string, after the tool catalog and before `doc_scope`/`persona`:

```python
# In _build_system_prompt():
retrieval_meta_guide = _build_retrieval_metadata_guide()

return AGENT_SYSTEM_PROMPT.format(
    app_context=app_ctx_str,
    tool_guide=(
        domain_identity
        + tool_guide
        + retrieval_meta_guide   # ← NEW
        + planner_guidance
        + doc_scope
        + persona
    ),
    max_rounds=MAX_TOOL_ITERATIONS,
)
```

Where `_build_retrieval_metadata_guide()` returns the XML block above as a static
string. It's a separate function (not inline) so it can be tested and so the system
prompt construction remains readable.

---

## 5. Complete Metadata Inventory

### 5.1 Vector/Chunk Results — What AKB Stores and What We Surface

| Field | Type | AKB Source | Stored in RetrievalResult.metadata? | Surfaced to LLM? | Why Surface / Skip |
|-------|------|-----------|--------------------------------------|-------------------|--------------------|
| `page_number` | `int \| null` | Chunk analysis | Yes | **Yes (NEW)** | Direct user ask: "what's on page 3?" |
| `section_heading` | `str \| null` | Semantic chunker | Yes | **Yes (NEW)** | Structural navigation: "in the Risk section" |
| `document_category` | `str \| null` | Processor | Yes | **Yes (NEW)** | Source qualification: "per the policy docs" |
| `primary_element_type` | `str \| null` | Element resolver | Yes | **Yes (NEW)** | Content interpretation: Table vs NarrativeText |
| `document_title` | `str \| null` | Backfill lookup | Yes | Yes (existing) | Citation readability |
| `confidence_score` | `float \| null` | Search layer | Yes | **Yes (NEW)** | Reliability awareness (spec 005 core) |
| `valid_from` | `str \| null` | Processor | Yes | **Yes (NEW)** | Temporal freshness signals |
| `valid_to` | `str \| null` | Processor | Yes | **Yes (NEW)** | Document expiry awareness |
| `date_references` | `list[str]` | Date extractor | Yes | **Yes (NEW)** | Temporal query matching |
| `quality_score` | `float` | Quality scorer | Yes | **No** | Internal QA metric — confusing to LLM, not actionable |
| `coherence_score` | `float` | Quality scorer | Yes | **No** | Internal processing artifact |
| `information_density` | `float` | Quality scorer | Yes | **No** | Internal processing artifact |
| `is_low_quality` | `bool` | Quality scorer | Yes | **No** | Would cause LLM to discard results; quality filtering is retrieval's job |
| `quality_issues` | `list[str]` | Quality scorer | Yes | **No** | Internal diagnostics |
| `has_boundary_issues` | `bool` | Quality scorer | Yes | **No** | Internal diagnostics |
| `char_length` | `int` | Chunking | Yes | **No** | Bookkeeping; LLM can see actual content length |
| `token_count` | `int` | Chunking | Yes | **No** | Bookkeeping |
| `chunk_index` | `int` | Chunking | Yes | **No** | Ordering metadata; not meaningful to LLM |
| `offset_start`/`end` | `int \| null` | Chunking | Yes | **No** | Character offsets — internal processing |
| `key_terms` | `list[str]` | Extractor | Yes | **No** | Already present in content text; redundant |
| `section_breadcrumb` | `str \| null` | Semantic chunker | Yes | **No** | Redundant with `section_heading`; breadcrumbs are verbose |
| `source_elements` | `list[dict]` | Element resolver | Yes | **No** | Large nested blob; not human-readable |
| `language` | `str \| null` | Intended | Yes | **No** | Always `None` in current code — never populated |

### 5.2 Graph/Entity Results — What Neo4j Returns and What We Surface

| Field | Type | Source | Stored? | Surfaced? | Why |
|-------|------|--------|---------|-----------|-----|
| `confidence_score` | `float \| null` | Node property | In `raw_columns` | **Yes (NEW)** | Core spec 005 — authoritative vs LLM-extracted |
| `raw_columns` | `dict` | Cypher result | Yes | No (content is formatted from it) | Already rendered as content text |
| `document_id` | `str` | Node metadata | Yes | No | Internal reference, not meaningful to user |
| `chunk_index` | `int \| null` | Node metadata | Yes | No | May not apply to graph entities |

### 5.3 SQL Results — Already Enriched

SQL tool output already includes `Resolution`, `Confidence`, and `Row Count` via
`_format_response()` in `sql_retrieval.py`. **No changes needed.**

---

## 6. How Each Metadata Signal Helps the LLM

This section documents the concrete scenarios where each signal changes the
LLM's response quality. Even fields that seem marginal today may prove valuable
as the knowledge base grows.

### 6.1 `page_number` — Document Navigation

**Scenario**: "Who is shown on page 3 of the presentation?"
**Without**: LLM has content but cannot confirm which page it's from. Gives
a hedged answer: "Based on the document, Andreas appears to be mentioned..."
**With**: LLM sees `Page: 3` on the matching result and says: "On page 3 of
the presentation, Andreas Fischer is shown as the new VP of Engineering [1]."

**Scenario**: "Summarize pages 5-8 of the annual report."
**Without**: LLM retrieves semantically similar content but cannot verify page
boundaries. May include content from pages 2-4.
**With**: LLM filters results by `Page: 5` through `Page: 8` and provides a
scoped summary with accurate page references.

### 6.2 `section_heading` — Structural Context

**Scenario**: "What does the risk assessment section say about cybersecurity?"
**Without**: LLM finds relevant chunks but doesn't know which section they're from.
May return content from the "Overview" section that mentions risk in passing.
**With**: LLM sees `Section: Risk Assessment` and `Section: Overview` and
prioritizes the correct section in its answer.

**Scenario**: Multi-document synthesis.
**Without**: LLM mixes paragraphs from different sections without structural context.
**With**: LLM can say "The executive summary [1] highlights growth, while the
financial analysis section [3] provides detailed figures."

### 6.3 `confidence_score` — Reliability Awareness

**Scenario**: Graph entity from org chart (confidence 1.0) vs LLM-extracted topic (0.5).
**Without**: LLM treats both as equally reliable.
**With**: LLM says "Marcel Lehmann is VP Engineering (from authoritative org data) [1].
The Cloud Migration initiative is also mentioned, though this is based on document
analysis [2]."

**Scenario**: Conflicting information from different confidence tiers.
**Without**: LLM arbitrarily picks one.
**With**: LLM acknowledges the conflict and suggests the higher-confidence source
is more likely correct.

### 6.4 `document_category` — Source Qualification

**Scenario**: "What is our leave policy?"
**Without**: LLM returns matches from policy docs, meeting notes, and emails equally.
**With**: LLM can prioritize `Category: policy` results and frame the answer:
"According to company policy documents [1], annual leave is..."

### 6.5 `primary_element_type` — Content Structure Awareness

**Scenario**: Result contains a table vs narrative text.
**Without**: LLM doesn't know the content came from a table and may not preserve
its tabular structure in the response.
**With**: LLM sees `ElementType: Table` and preserves the structured format.

### 6.6 `valid_from` / `valid_to` — Temporal Freshness

**Scenario**: Two rate cards — 2023 and 2025.
**Without**: LLM may cite the 2023 rate card without temporal context.
**With**: LLM sees `ValidFrom: 2025-01-01` and `ValidFrom: 2023-01-01` and
presents the 2025 rates as current, noting the older card for historical context.

### 6.7 `date_references` — Temporal Query Matching

**Scenario**: "What happened in Q3 2025?"
**Without**: LLM relies on semantic similarity only; "Q3 2025" may not be
a strong embedding match.
**With**: LLM sees `DateRefs: 2025-07-15, 2025-09-30` and can confirm the
content is temporally relevant.

---

## 7. Example: Before vs After

### Vector Search Tool Output

**Before**:
```
[1] ID: chunk-789 Score: 0.8500 Source: weaviate DataSource: emagine DocumentTitle: Annual Report 2025
The company achieved revenue growth of 15% year over year...

[2] ID: chunk-456 Score: 0.7200 Source: weaviate DataSource: emagine DocumentTitle: Board Presentation Q4
Andreas Fischer was appointed as VP Engineering effective January 2025...
```

**After**:
```
[1] ID: chunk-789 Score: 0.8500 Source: weaviate DataSource: emagine DocumentTitle: Annual Report 2025
    Confidence: 0.90 | Page: 12 | Section: Financial Highlights | Category: report
The company achieved revenue growth of 15% year over year...

[2] ID: chunk-456 Score: 0.7200 Source: weaviate DataSource: emagine DocumentTitle: Board Presentation Q4
    Confidence: 0.85 | Page: 3 | Section: Leadership Changes | Category: presentation | DateRefs: 2025-01-15
Andreas Fischer was appointed as VP Engineering effective January 2025...
```

The LLM can now:
- Tell the user "This is on page 3 of the Board Presentation [2]"
- Reference the specific section: "In the Leadership Changes section [2]..."
- Note confidence levels when hedging claims
- Reference the specific date

### Graph Search Tool Output

**Before**:
```
[1] ID: emp-123 Score: 0.9200 Source: neo4j
fullName: Marcel Lehmann | department: Engineering | role: VP Engineering

[2] ID: topic-456 Score: 0.7800 Source: neo4j
name: Cloud Migration | description: Company-wide cloud infrastructure initiative
```

**After**:
```
[1] ID: emp-123 Score: 0.9200 Source: neo4j Confidence: 1.00
fullName: Marcel Lehmann | department: Engineering | role: VP Engineering

[2] ID: topic-456 Score: 0.7800 Source: neo4j Confidence: 0.62
name: Cloud Migration | description: Company-wide cloud infrastructure initiative
```

The LLM can now distinguish authoritative org data from LLM-extracted topics.

### RAG Path (Direct Generation)

**Before**:
```
[1] (relevance: 0.85)
The company achieved revenue growth of 15%...
```

**After**:
```
[1] (relevance: 0.85)
    Confidence: 0.90 | Page: 12 | Section: Financial Highlights
The company achieved revenue growth of 15%...
```

---

## 8. Files Changed

| File | Change | Lines (est.) |
|------|--------|-------------|
| `src/retrieval_agent/core/types.py` | Add `confidence_score` property to `RetrievalResult` | ~10 |
| `src/retrieval_agent/tools/definitions/_metadata.py` | Add `extract_vector_metadata_tags()`, `_VECTOR_METADATA_ALLOWLIST`, value formatters | ~50 |
| `src/retrieval_agent/tools/definitions/_formatting.py` | **New file**: `format_confidence_tag()`, `format_metadata_line()` | ~25 |
| `src/retrieval_agent/tools/definitions/retrieval/domain_search.py` | Modify `_format_results_as_numbered_text()` to add metadata line | ~15 |
| `src/retrieval_agent/tools/definitions/graph/graph_search.py` | Modify `_format_results()` to add confidence tag | ~5 |
| `src/retrieval_agent/generation/llm.py` | Modify `_format_context()` to add metadata line | ~15 |
| `src/retrieval_agent/graph/nodes/agent.py` | Add `_build_retrieval_metadata_guide()` and integrate into `_build_system_prompt()` | ~40 |

**Total**: ~160 lines across 7 files (1 new module, 6 modifications).
No new dependencies.

---

## 9. What This Does NOT Do

1. **No hard filtering by metadata** — Results are never dropped based on
   `page_number`, `confidence_score`, or any metadata field. Filtering is the
   retrieval layer's responsibility.

2. **No composite scoring** — We don't compute `relevance × confidence` or
   create weighted rankings. The LLM is better at contextual judgment than
   formulas.

3. **No changes to RRF fusion** — Reciprocal Rank Fusion operates on rank
   position, not metadata. Metadata doesn't affect fusion ordering.

4. **No metadata-based re-ordering** — Results stay in RRF/relevance order.
   Metadata is *additional context*, not a sorting signal.

5. **No new API parameters** — The LRA API doesn't expose metadata filters.
   The agent uses metadata internally for reasoning.

6. **No changes to AKB** — All metadata is already stored and returned by AKB.
   This spec only changes how LRA formats it for the LLM.

7. **No SQL search changes** — SQL formatter already includes `Confidence` and
   `Resolution`. It uses a different format (structured key-value) that's already
   well-suited to its tabular output.

8. **No frontend parsing changes** — The `[1] ID: ... Score: ... Source: ...`
   header format is unchanged. Metadata appears on a separate indented line that
   existing `parseDomainSources` regex doesn't need to parse.

---

## 10. Testing Strategy

### Unit Tests

**`RetrievalResult.confidence_score` property** (core/types.py):
- Returns `float` from `metadata["confidence_score"]` (vector path)
- Returns `float` from `metadata["raw_columns"]["confidence_score"]` (graph path)
- Returns `None` when absent
- Returns `None` for out-of-range (negative, >1.0)
- Returns `None` for non-numeric (strings, booleans)
- Prefers `raw_columns` path when both exist

**`extract_vector_metadata_tags()`** (_metadata.py):
- Returns `["Page: 3"]` when only `page_number` is set
- Returns multiple tags when several fields populated
- Returns empty list when metadata is empty or all-None
- Skips `valid_to` when it's an empty string
- Formats `date_references` compactly (comma-joined, max 5)
- Ignores unknown keys not in allowlist

**`format_confidence_tag()`** (_formatting.py):
- Returns `"Confidence: 0.85"` for valid confidence
- Returns `None` when confidence absent

**`format_metadata_line()`** (_formatting.py):
- Returns `"    Confidence: 0.90 | Page: 3"` for two tags
- Returns `""` for empty tags list

**Vector `_format_results_as_numbered_text()`** (domain_search.py):
- Output includes metadata line when fields are populated
- Output omits metadata line when all fields are None
- Metadata line is indented with 4 spaces
- DocumentTitle remains on header line (backward compat)
- Tags are pipe-delimited

**Graph `_format_results()`** (graph_search.py):
- Output includes `Confidence: X.XX` on header when present
- Output omits when absent
- No vector-specific tags (page, section) appear

### Integration Test (Manual)

- Start LRA with real AKB containing indexed documents
- Execute vector search → verify metadata tags appear in tool output
- Execute graph search → verify confidence tag appears
- Ask "what's on page X?" → verify LLM references the page number in response

---

## 11. Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| LLM over-anchors on confidence, refusing low-confidence data | Low | Medium | Prompt explicitly says "do NOT refuse based on confidence alone" |
| Metadata line adds visual noise | Very Low | Low | Indented, pipe-delimited, compact; skipped when empty |
| `page_number` is often `None` (depends on analysis pipeline) | Medium | Low | Graceful absence — no noise when missing |
| `section_heading` varies by chunker (semantic vs hybrid) | Medium | None | Treated as optional; LLM adapts |
| Token cost of metadata prompt clause | None | None | ~350 tokens (~1% of typical context) |
| Frontend regex breaks on new format | None | None | Header line format unchanged; metadata on separate line |
| `valid_to` is often empty string `""` | Medium | None | `_skip_empty_string` formatter handles this |

---

## 12. Future Enhancements (Not In Scope)

1. **Page-number filtering in retrieval** — Adding `page_number` as a Weaviate
   filter so "what's on page 3?" queries can filter at retrieval time rather
   than relying on the LLM to match post-retrieval. Requires AKB schema changes
   to promote `page_number` from JSON blob to a top-level Weaviate property.

2. **Confidence-aware source preference in agent planning** — The agent could
   plan to query authoritative sources first. Requires agent planning changes.

3. **Metadata in frontend citations** — Glass Box frontend showing page numbers
   and section headings in source cards. Requires frontend schema updates.

4. **`section_breadcrumb` as a fallback** — When `section_heading` is absent,
   could fall back to `section_breadcrumb`. Deferred because breadcrumbs are
   verbose and rarely populated in the hybrid chunker.

5. **`source_elements` summarization** — Could summarize element types present
   in a chunk (e.g., "3 paragraphs, 1 table"). Deferred because the nested
   structure is complex and benefit is marginal.

6. **Dynamic allowlist from configuration** — Moving `_VECTOR_METADATA_ALLOWLIST`
   to `configs/tools.yaml` so operators can toggle metadata fields without code
   changes. Deferred (YAGNI) — the tuple is easy to modify in code.

7. **Confidence decay for stale data** — Time-based confidence reduction. AKB-
   side change, not LRA.

---

## 13. Implementation Order

All implementation steps completed 2026-04-10. Golden suite validates 15/15.

1. [x] Add `confidence_score` property to `RetrievalResult` in `core/types.py`
2. [x] Create `tools/definitions/_formatting.py` with shared primitives
3. [x] Add `extract_vector_metadata_tags()` to `tools/definitions/_metadata.py`
4. [x] Modify `_format_results_as_numbered_text()` in `domain_search.py`
5. [x] Modify `_format_results()` in `graph_search.py`
6. [x] Modify `_format_context()` in `generation/llm.py` (lazy imports to avoid circular dependency)
7. [x] Add `_build_retrieval_metadata_guide()` and integrate into `agent.py`
8. [ ] Write unit tests (pending)
9. [x] Manual E2E verification with live data — golden suite 15/15

**Implementation note**: Step 6 required lazy imports in `_format_context()` to break
a circular import chain: `llm.py → _formatting.py → (via __init__.py) → graph_search.py → llm.py`.
The fix uses function-level imports instead of module-level imports for `_formatting`
and `_metadata` within `_format_context()`. This is a standard Python pattern for
breaking import cycles without restructuring the module hierarchy.

---

## 14. Design Decision Log

| Decision | Rationale | Alternatives Considered |
|----------|-----------|------------------------|
| Property on `RetrievalResult` for confidence, not a stored field | Abstracts nested lookup; single source of truth for both graph/vector paths | Separate helper function (rejected: less discoverable, duplicated call sites) |
| Allowlist tuple, not a dict or config file | Ordered (display order matters), typed (formatters per field), minimal overhead | Dict (no ordering), YAML config (YAGNI — over-engineering for 7 fields) |
| Metadata on indented line, not inline in header | Keeps header parseable by existing frontend regex; visually clear hierarchy | Inline tags (rejected: breaks `parseDomainSources`); JSON blob (rejected: not human-readable for LLM) |
| Separate `_formatting.py` module | SoC — formatting primitives shared by multiple consumers; prevents circular imports between _metadata and domain_search/graph_search | Inline in each formatter (rejected: DRY violation); on RetrievalResult (rejected: mixes data model with presentation) |
| Vector and graph get different metadata | Fundamentally different data: chunks have pages/sections; entities have confidence tiers. Forcing the same shape onto both would be either noisy (empty graph fields) or lossy (missing chunk fields) | Single unified allowlist (rejected: too many empty fields per source) |
| SQL formatter unchanged | Already includes Confidence and Resolution in the right format | Unifying with vector format (rejected: SQL output is tabular, not numbered chunks) |
| ~350 token prompt clause | Marginal cost for high-value guidance; amortized across all tool calls per request | Shorter prompt (rejected: insufficient guidance for proper use); per-tool prompt injection (rejected: scattered, harder to maintain) |
