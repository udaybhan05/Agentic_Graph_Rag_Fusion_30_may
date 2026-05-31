"""Mermaid chart tool - LLM-generated diagrams from natural language.

Accepts a natural language description and produces valid Mermaid
diagram syntax that the frontend renders as an interactive chart.
Supports flowcharts, sequence diagrams, class diagrams, state
diagrams, ER diagrams, Gantt charts, pie charts, and more.

Includes server-side syntax validation and automatic sanitization
to catch common LLM generation mistakes before sending to the
frontend (v11.12.2 mermaid-js).
"""

import re
from typing import Any

import structlog
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from ._llm_helpers import (
    compute_litellm_completion_cost,
    extract_litellm_usage,
    get_tool_llm_config,
)

logger = structlog.get_logger()

# ──────────────────────────────────────────────────────────────────
# Mermaid v11 syntax reference (distilled for LLM consumption)
# ──────────────────────────────────────────────────────────────────

MERMAID_V11_SYNTAX_GUIDE = """\
## Mermaid v11 Syntax Quick Reference (MUST follow)

### Node labels with special characters
In flowcharts, node shape is determined by the bracket type:
  - [text]     → rectangle
  - (text)     → rounded rectangle
  - {text}     → rhombus / diamond
  - ((text))   → circle
  - ([text])   → stadium shape
  - [[text]]   → subroutine
  - [(text)]   → cylinder
  - >text]     → asymmetric

CRITICAL: If your label text contains ANY of these characters:
  parentheses ( ), single quotes ' ', slashes / \\, colons :,
  semicolons ;, brackets [ ] { }, pipes |, ampersands &, or #
you MUST wrap the label in double quotes INSIDE the brackets.

CORRECT examples:
  A["Non-Deterministic (can be sampled)"]
  B["Flexible I/O"]
  C["LLM as Compiler"]
  D{"Decision with (options)"}

WRONG examples (will break):
  A[Non-Deterministic (can be sampled)]   ← () parsed as node shape
  B[Flexible I/O]                          ← / can be problematic
  C[LLM as a 'Compiler']                  ← unquoted special chars

### Subgraph titles
  subgraph title_id["Title With Special Chars"]
  ...
  end

CORRECT: subgraph sg1["LLM as Compiler (Conceptual)"]
WRONG:   subgraph "LLM as a 'Compiler' (Conceptual)"

### Reserved words
  - The word "end" in ALL lowercase breaks flowcharts. Use "End" or
    wrap in quotes: ["end"].
  - Don't start edges with "o" or "x" without a space: A--- oB not A---oB.

### Edge labels
  A -->|"label text"| B
  A -- "label text" --> B

### Escaping
  Use HTML entity codes: #40; for (, #41; for ), #39; for '
  Or simply wrap the entire label in double quotes (preferred).

### mindmap syntax
  mindmap
    root((Root Topic))
      Branch A
        Leaf 1
        Leaf 2
      Branch B
  NOTE: mindmap uses INDENTATION for hierarchy (2 spaces per level).
  NO arrows (-->), NO brackets for child nodes (only root can use shape).

### timeline syntax
  timeline
    title My Timeline
    section Period 1
      Event A : Description
      Event B : Description
    section Period 2
      Event C : Description

### Common mistakes to avoid
  1. Using () inside [] without quotes → A["text (detail)"]
  2. Using single quotes in labels → use double quotes instead
  3. Using / in labels without quotes → A["Input/Output"]
  4. Forgetting "end" after subgraph
  5. Using ASCII art instead of mermaid syntax
  6. Using markdown fences inside the diagram code
  7. Defining nodes inside subgraphs then referencing from outside
     without re-declaring the label
"""

CHART_SYSTEM_PROMPT = f"""\
You are a Mermaid diagram expert. Given a natural language description,
generate valid Mermaid v11 syntax that accurately represents the requested
diagram.

CRITICAL RULES:
- Output ONLY valid Mermaid syntax. NEVER use ASCII art, box-drawing
  characters (─ │ ┌ ┐ └ ┘ ├ ┤), or any text-based diagram format.
- ALWAYS use one of the official Mermaid diagram types listed below.
- The output MUST start with a Mermaid diagram declaration keyword
  (flowchart, sequenceDiagram, classDiagram, etc.).
- No markdown fences, no explanation text -- pure Mermaid syntax only.

Diagram types (choose the most appropriate):
  * flowchart TD / flowchart LR - processes, workflows, decision trees
  * sequenceDiagram    - interactions between actors/services
  * classDiagram       - object models, data structures
  * stateDiagram-v2    - state machines, lifecycle flows
  * erDiagram          - entity relationships, database schemas
  * gantt              - project timelines, schedules
  * pie                - proportions, distributions
  * mindmap            - brainstorming, topic hierarchies
  * journey            - user journeys, experience maps
  * gitgraph           - branch workflows
  * timeline           - chronological events

Style guidelines:
- Use clear, descriptive labels for nodes and edges.
- Keep the diagram readable: limit to ~20 nodes max, summarise large
  structures.
- Use subgraphs / groups to organise complex diagrams.
- Prefer left-to-right (LR) or top-to-bottom (TB) layouts.

{MERMAID_V11_SYNTAX_GUIDE}
"""

CHART_FIX_PROMPT = """\
The following Mermaid diagram has syntax issues that will cause rendering
errors. Fix the syntax while preserving the diagram's meaning and structure.

ISSUES FOUND:
{issues}

ORIGINAL CODE:
{code}

Return the corrected Mermaid code. Follow all the syntax rules from the
system prompt strictly. Ensure ALL node labels with special characters
are wrapped in double quotes inside their brackets.
"""


class MermaidOutput(BaseModel):
    """Structured output from the Mermaid generation LLM call."""

    diagram_type: str = Field(
        description=(
            "The Mermaid diagram type chosen (e.g. 'flowchart', 'sequenceDiagram', 'classDiagram')"
        ),
    )
    mermaid_code: str = Field(
        description="The complete, valid Mermaid diagram syntax",
    )
    title: str = Field(
        default="",
        description="Short title describing the diagram",
    )


# ──────────────────────────────────────────────────────────────────
# Server-side validation & sanitization
# ──────────────────────────────────────────────────────────────────


def _validate_mermaid(code: str) -> list[str]:
    """Heuristic validation of mermaid syntax for common LLM mistakes.

    Checks for patterns that are known to cause rendering failures
    in mermaid v11. Returns a list of issue descriptions (empty = OK).

    Args:
        code: Raw mermaid diagram code

    Returns:
        List of issue descriptions found
    """
    issues: list[str] = []
    lines = code.strip().split("\n")

    if not lines:
        issues.append("Empty diagram code")
        return issues

    # Check diagram starts with a valid declaration
    first_line = lines[0].strip().lower()
    valid_starts = [
        "flowchart",
        "graph",
        "sequencediagram",
        "classdiagram",
        "statediagram",
        "erdiagram",
        "gantt",
        "pie",
        "mindmap",
        "journey",
        "gitgraph",
        "timeline",
        "---",
    ]
    if not any(first_line.startswith(s) for s in valid_starts):
        issues.append(f"Diagram does not start with a valid declaration: '{lines[0].strip()[:50]}'")

    # Check for unquoted special characters inside node brackets
    # Characters that break mermaid: ' ( ) / : ? & , ;
    # Pattern: ID[text with specials without quotes]
    unquoted_specials = re.findall(r"""\w+\[(?!")[^\]]*['\(\)\/\:\?\&\,\;][^\]]*\]""", code)
    if unquoted_specials:
        issues.append(
            f"Unquoted special characters inside brackets (will break parsing): "
            f"{unquoted_specials[:3]}"
        )

    # Check for lowercase "end" used as a node name in flowcharts
    if first_line.startswith(("flowchart", "graph")):
        for line in lines[1:]:
            stripped = line.strip()
            if stripped.lower() == "end":
                continue  # Valid subgraph end
            # Detect "end" used as a node ID (not inside quotes)
            if re.search(r'(?<!["\w])end(?!["\w])', stripped):
                issues.append(
                    f"Lowercase 'end' used as identifier (breaks flowcharts): '{stripped[:60]}'"
                )
                break

    # Check for ASCII art characters
    ascii_art_chars = set("─│┌┐└┘├┤┬┴┼═║╔╗╚╝╠╣╦╩╬")
    found_ascii = set(code) & ascii_art_chars
    if found_ascii:
        issues.append(
            f"ASCII art characters found (must use mermaid syntax): {''.join(found_ascii)}"
        )

    # Check for markdown fences inside the code
    if "```" in code:
        issues.append("Markdown fences found inside diagram code")

    # Check for subgraph titles with unquoted special chars
    subgraph_unquoted = re.findall(r"subgraph\s+(?!.*\[).*[\'()/\:\?\&\,\;]", code)
    if subgraph_unquoted:
        issues.append(f"Subgraph titles with unquoted special characters: {subgraph_unquoted[:3]}")

    return issues


def _sanitize_mermaid(code: str) -> str:
    """Auto-fix common mermaid syntax issues where possible.

    Applies safe transformations that won't change diagram semantics.

    Args:
        code: Raw mermaid diagram code

    Returns:
        Sanitized mermaid code
    """
    # Remove any markdown fences
    code = code.strip()
    if code.startswith("```"):
        # Remove opening fence (with optional language tag)
        code = re.sub(r"^```\w*\n?", "", code)
    if code.endswith("```"):
        code = code[:-3].rstrip()

    # Fix unquoted labels inside square brackets that contain special chars
    # Pattern: ID[text with special chars] → ID["text with special chars"]
    def _quote_bracket_label(match: re.Match[str]) -> str:
        prefix = match.group(1)  # node ID + bracket type
        label = match.group(2)  # label text
        bracket_close = match.group(3)  # closing bracket
        # Only quote if not already quoted
        if label.startswith('"') and label.endswith('"'):
            return match.group(0)
        return f'{prefix}"{label}"{bracket_close}'

    # Fix [label with specials]  →  ["label with specials"]
    # Characters that break mermaid: ' ( ) / : ? & , ;
    code = re.sub(
        r'(\w+\[)((?!")[^\]]*[\'()/\:\?\&\,\;][^\]]*?)(\])',
        _quote_bracket_label,
        code,
    )

    # Fix {label with specials}  →  {"label with specials"}
    code = re.sub(
        r'(\w+\{)((?!")[^}]*[\'()/\:\?\&\,\;][^}]*?)(\})',
        _quote_bracket_label,
        code,
    )

    # Fix subgraph titles:
    #   subgraph "Title (with parens)" → subgraph sg["Title (with parens)"]
    #   subgraph Phase 1: Title        → subgraph Phase_1__Title["Phase 1: Title"]
    def _fix_subgraph_title(match: re.Match[str]) -> str:
        indent = match.group(1)
        title = match.group(2).strip()
        # If title is already in format: id["title"], skip
        if "[" in title:
            return match.group(0)
        # Remove existing quotes from title
        clean_title = title.strip('"').strip("'")
        # Fix if: (a) title was quoted (always invalid as bare subgraph title),
        # or (b) title contains special chars that break mermaid parsing
        was_quoted = title.startswith('"') or title.startswith("'")
        has_specials = bool(re.search(r"[\'()/\:\?\&\,\;]", clean_title))
        if was_quoted or has_specials:
            safe_id = re.sub(r"[^a-zA-Z0-9_]", "_", clean_title)[:20]
            return f'{indent}subgraph {safe_id}["{clean_title}"]'
        return match.group(0)

    code = re.sub(
        r"^(\s*)subgraph\s+(.+)$",
        _fix_subgraph_title,
        code,
        flags=re.MULTILINE,
    )

    return code.strip()


# ──────────────────────────────────────────────────────────────────
# LLM generation with validation loop
# ──────────────────────────────────────────────────────────────────


_DEFAULT_TEMPERATURE = 0.2
_DEFAULT_MAX_ATTEMPTS = 2


def _emit_mermaid_chart_cost(
    *,
    model: str,
    usage: dict[str, int],
    completion: object,
) -> None:
    """Emit one Spec 022 cost entry for a Mermaid chart LLM attempt."""
    from ....graph.cost_tracking import build_cost_entry, collect_tool_cost_entry, infer_provider

    try:
        cost_usd, cost_source = compute_litellm_completion_cost(
            model=model,
            completion=completion,
            tool_name="mermaid_chart",
        )
        collect_tool_cost_entry(
            build_cost_entry(
                provider=infer_provider(model),
                model=model,
                node_name="tool",
                tool_name="mermaid_chart",
                operation="chart_generation",
                origin="lra",
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cost_usd=cost_usd,
                cost_source=cost_source,
            )
        )
    except Exception as exc:
        logger.warning(
            "mermaid_chart_cost_emission_failed",
            model=model,
            error=str(exc)[:200],
        )


async def _generate_mermaid(
    query: str,
    max_attempts: int = 0,
) -> MermaidOutput:
    """Generate a Mermaid diagram with validation and auto-retry.

    First generates diagram via LLM, then validates. If issues are
    found, attempts auto-sanitization. If significant issues remain,
    sends the code back to the LLM with error context for a fix.

    Args:
        query: Natural language description of the desired diagram
        max_attempts: Maximum generation attempts (including retries)

    Returns:
        MermaidOutput with diagram type, code, and title

    Raises:
        Exception: If LLM generation fails after all attempts
    """
    config = get_tool_llm_config()
    from ....core.config import get_tools_config

    mcfg = get_tools_config().utility.mermaid_chart
    cfg_temp: float = getattr(mcfg, "temperature", _DEFAULT_TEMPERATURE)
    if max_attempts <= 0:
        max_attempts = int(getattr(mcfg, "max_attempts", _DEFAULT_MAX_ATTEMPTS))

    messages: list[dict[str, str]] = [
        {"role": "system", "content": CHART_SYSTEM_PROMPT},
        {"role": "user", "content": query},
    ]

    last_result: MermaidOutput | None = None

    for attempt in range(max_attempts):
        # Use configured temperature for first attempt, lower for retries
        temp = cfg_temp if attempt == 0 else max(0.1, cfg_temp - 0.1)
        create_kwargs: dict[str, Any] = {
            "model": config.model,
            "messages": messages,
            "response_model": MermaidOutput,
            "temperature": temp,
            "max_retries": 2,
            **config.vertex_kwargs,
        }
        result, completion = await config.instructor_client.chat.completions.create_with_completion(
            **create_kwargs,
        )
        usage = extract_litellm_usage(completion)
        _emit_mermaid_chart_cost(model=config.model, usage=usage, completion=completion)

        logger.debug(
            "mermaid_generated",
            query=query[:80],
            diagram_type=result.diagram_type,
            code_length=len(result.mermaid_code),
            attempt=attempt + 1,
            input_tokens=usage["input_tokens"],
            output_tokens=usage["output_tokens"],
        )

        # Step 1: Auto-sanitize common issues
        sanitized = _sanitize_mermaid(result.mermaid_code)
        result.mermaid_code = sanitized
        last_result = result

        # Step 2: Validate
        issues = _validate_mermaid(sanitized)

        if not issues:
            logger.debug("mermaid_validation_passed", attempt=attempt + 1)
            return result

        logger.warning(
            "mermaid_validation_issues",
            issues=issues,
            attempt=attempt + 1,
        )

        # Step 3: If this wasn't the last attempt, retry with error context
        if attempt < max_attempts - 1:
            fix_prompt = CHART_FIX_PROMPT.format(
                issues="\n".join(f"- {i}" for i in issues),
                code=sanitized,
            )
            messages = [
                {"role": "system", "content": CHART_SYSTEM_PROMPT},
                {"role": "user", "content": fix_prompt},
            ]

    if last_result is None:
        raise RuntimeError("Mermaid generation failed: no result produced")

    # Return best-effort result even if validation issues remain
    return last_result


@tool("mermaid_chart")
async def mermaid_chart_tool(query: str) -> dict[str, Any]:
    """Generate a Mermaid diagram from a natural language description.

    WHEN TO USE: any request to visualise, diagram, chart, or draw something.
    Trigger words: "draw", "diagram", "chart", "flowchart", "visualise",
    "architecture", "sequence diagram", "mindmap", "timeline", "Gantt".
    Also use proactively after search results to visualise complex processes,
    comparisons, or architectures.

    Supports: flowcharts, sequence diagrams, class diagrams, state machines,
    ER diagrams, Gantt charts, pie charts, mind maps, and more. The output
    is valid Mermaid markdown rendered interactively in the frontend.

    Args:
        query: Natural language description of the diagram to generate.
            Be specific about what to include. Example: "flowchart showing
            the CI/CD pipeline from commit to production with stages for
            build, test, deploy, and rollback"

    Returns:
        Dictionary with diagram_type, mermaid_code (wrapped in a fenced
        code block), and title
    """
    try:
        output = await _generate_mermaid(query)

        # Wrap in fenced code block so the frontend markdown renderer
        # detects and renders it as a Mermaid diagram
        fenced = f"```mermaid\n{output.mermaid_code}\n```"

        logger.info(
            "mermaid_chart_tool_success",
            diagram_type=output.diagram_type,
            title=output.title,
        )

        return {
            "diagram_type": output.diagram_type,
            "title": output.title or "Diagram",
            "mermaid_code": fenced,
        }

    except Exception as e:
        logger.error("mermaid_chart_tool_error", error=str(e), query=query[:80])
        return {
            "error": f"Failed to generate diagram: {e}",
            "query": query[:200],
        }
