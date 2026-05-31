"""Unit tests for agent node attribute emission (Spec 017)."""

from __future__ import annotations


def test_agent_node_emits_model_attrs() -> None:
    """agent_node must emit model.generation + feature.max_tool_rounds via add_node_attributes."""
    import inspect

    from retrieval_agent.graph.nodes import agent as agent_module

    src = inspect.getsource(agent_module.agent_node)
    assert "model.generation" in src
    assert "feature.max_tool_rounds" in src


def test_agent_prompt_has_lean_blocks() -> None:
    """The agent prompt must keep the lean ReAct blocks (Spec 017 + 018 §5.4).

    The ``<final_answer_review>`` block is gone for good — it was the
    expensive, regex-parsed review checklist that motivated moving
    grounding judgment to the parallel judge in the first place. But
    ``<final_answer_format>`` is back as of 018 §5.4: it's a tiny
    instruction pointing the LLM at the ``<agent_metadata>`` envelope
    so we keep the self-report signal alive alongside the judge.
    """
    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    assert "<tool_policy>" in prompt
    assert "<conversational_grounding>" in prompt
    assert "<grounding_transparency>" in prompt
    assert "<response_synthesis>" in prompt
    assert "<final_answer_format>" in prompt
    # The heavy pre-017 review checklist must stay removed.
    assert "<final_answer_review>" not in prompt


def test_agent_prompt_reinstates_final_answer_format() -> None:
    """018 §5.4 — envelope self-report lives in ``<final_answer_format>``.

    Finalize parses the resulting ``<agent_metadata>`` tag and uses the
    values if the parallel judge times out (see :mod:`finalize`).
    """
    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    # Trailer instructions are present…
    assert "<final_answer_format>" in prompt
    assert "<agent_metadata>" in prompt
    # …and they reference the canonical enum values so the regex in
    # :mod:`finalize` stays in sync with what the model is told to emit.
    assert "high|medium|low|unknown" in prompt
    assert "fully_grounded|partial|not_applicable" in prompt


def test_agent_static_suffix_marker_is_in_prompt() -> None:
    """The cache-split marker must always terminate a real static block.

    When the prompt is rebuilt with prompt-caching enabled, the static
    prefix ends at :data:`_STATIC_SUFFIX_MARKER`. If the marker no
    longer appears in :data:`AGENT_SYSTEM_PROMPT`, caching silently
    fails open and we pay full prompt tokens on every turn.
    """
    from retrieval_agent.graph.nodes import agent as agent_module

    assert agent_module._STATIC_SUFFIX_MARKER in agent_module.AGENT_SYSTEM_PROMPT


def test_ambiguity_block_routes_clarifications_on_first_principles() -> None:
    """Spec 017 — ``<ambiguity_handling>`` must ask the LLM to decide on axes,
    not pattern-match hard-coded example queries.

    The earlier version of this rule shipped with concrete cities
    ("Warsaw", "Copenhagen", "Berlin") and domain-specific queries
    ("what's the weather today", "tell me about the rates"). Live replay
    showed the model obediently clarified in those specific cases and
    silently prose-refused on anything that did not pattern-match. That
    behaviour is the regression this test was reopened to catch.

    The first-principles version of the rule frames clarification as a
    property of the turn, not a property of the query text:

    * The channel rule — if the model is about to ask the user a question
      in prose, switch to the ``request_clarification`` tool instead, because
      the frontend can only render chips from the structured tool output.
    * Three triggers phrased as turn-properties rather than examples:
        a) *un-actionable intent* (no searchable entities / task object /
           domain anchor);
        b) *user-owned information is missing* (only the user can supply
           it — no tool can);
        c) *no bound tool can plausibly produce the needed information*
           given the tool descriptions in THIS turn.

    Each assertion below pins one of those first-principles axes. If any
    disappears from the prompt we will silently regress to prose
    refusals or to hard-coded-example pattern matching — both are bugs
    this contract exists to prevent. We deliberately do NOT assert on
    specific city / query / tool literals, because the whole point of
    the rewrite is that the rule must generalise beyond them.
    """
    import re

    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    assert "<ambiguity_handling>" in prompt
    raw = prompt.split("<ambiguity_handling>", 1)[1].split("</ambiguity_handling>", 1)[0]
    ambiguity = re.sub(r"\s+", " ", raw)

    # Channel contract: never ask the user in prose when the tool exists.
    assert "request_clarification" in ambiguity
    assert "instead of asking the user anything in prose" in ambiguity
    assert "cannot be rendered as chips" in ambiguity

    # Decide by turn properties, not by surface form.
    assert "properties of the turn, not from its surface form" in ambiguity

    # Trigger (a) — un-actionable intent.
    assert "Un-actionable intent" in ambiguity
    assert "no searchable entities" in ambiguity

    # Trigger (b) — user-owned information.
    assert "User-owned information is missing" in ambiguity
    assert "only the user can supply it" in ambiguity

    # Trigger (c) — no bound tool can plausibly produce the info.
    assert "No bound tool can plausibly produce" in ambiguity
    assert "descriptions of the tools actually" in ambiguity

    # Option-shape quality bar for the structured tool.
    assert "mutually exclusive" in ambiguity
    assert "allow_free_text=true" in ambiguity


def test_conversational_grounding_classifies_on_first_principles() -> None:
    """``<conversational_grounding>`` must classify turns by axes, not by
    memorised example phrases.

    Earlier drafts enumerated example prompts ("weather today?",
    "AAPL price?", "I meant NL not DK") and relied on the model
    generalising from them. That produced brittle behaviour: the model
    prose-refused for anything outside the enumerated list.

    The first-principles version asks the model to classify every short
    turn along two orthogonal axes and act on the pair:

    * **Speech-act**: social / substantive / control.
    * **Information-owner**: world / user / self.

    The decision table is then:
      * social → respond warmly in prose, no tools;
      * control → continue the in-flight action with the correction;
      * substantive + world + tool available → call the tool;
      * substantive + user-owned → call ``request_clarification``;
      * substantive + world + no tool available → call
        ``request_clarification`` to offer a renderable choice;
      * self-owned → answer directly in prose.

    These assertions pin the axes and the decision table. They
    intentionally avoid specific example queries so the rule keeps
    generalising as new turn shapes arrive in production.
    """
    import re

    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    assert "<conversational_grounding>" in prompt
    raw = prompt.split("<conversational_grounding>", 1)[1].split("</conversational_grounding>", 1)[
        0
    ]
    # Normalise all runs of whitespace (including newlines) to single spaces so
    # substring assertions don't become fragile to wrap points in the prompt
    # source. The *semantic* content is what we care about, not the column at
    # which each sentence happens to break.
    grounding = re.sub(r"\s+", " ", raw)

    # Brevity is not intent — classification is unavoidable.
    assert "Brevity is not intent" in grounding

    # Axis 1: speech-act (social / substantive / control).
    assert "Speech-act" in grounding
    assert "Social / meta" in grounding
    assert "Substantive" in grounding
    assert "Control" in grounding

    # Axis 2: information-owner (world / user / self).
    assert "Information-owner" in grounding
    assert "The world owns it" in grounding
    assert "The user owns it" in grounding
    assert "You own it" in grounding

    # Decision table glues the axes together.
    assert "Substantive, world-owned, a bound tool can plausibly produce" in grounding
    assert "Substantive, user-owned" in grounding
    assert "Substantive, world-owned, but no bound tool can plausibly produce" in grounding
    assert "request_clarification" in grounding
    assert "allow_free_text=true" in grounding


def test_clarification_is_pre_tool_only_not_a_post_tool_fallback() -> None:
    """``request_clarification`` must be scoped to pre-tool routing (and the
    first synthesis turn after an empty tool round), never to mid-loop
    synthesis after tools returned usable data.

    Without this scope the first-principles rewrite surfaced a distinct
    regression: on well-formed substantive queries (e.g. "top 5 countries
    by average rate in 2025"), the model ran its tool chain to completion
    and then — on the final synthesis turn — emitted ``request_clarification``
    with filler options instead of writing the answer. Re-asking the user
    after the tools already have the facts is always wrong, so both
    <conversational_grounding> and <ambiguity_handling> must explicitly
    confine the clarification path to the routing step.

    This test pins the scope wording so the regression cannot silently come
    back. It asserts that the two blocks BOTH carry an explicit scope
    statement and an explicit prohibition on mid-loop use — without
    touching any of the other first-principles axes pinned above.
    """
    import re

    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT

    assert "<conversational_grounding>" in prompt
    assert "<ambiguity_handling>" in prompt

    grounding_raw = prompt.split("<conversational_grounding>", 1)[1].split(
        "</conversational_grounding>", 1
    )[0]
    ambiguity_raw = prompt.split("<ambiguity_handling>", 1)[1].split(
        "</ambiguity_handling>", 1
    )[0]
    grounding = re.sub(r"\s+", " ", grounding_raw)
    ambiguity = re.sub(r"\s+", " ", ambiguity_raw)

    # <conversational_grounding> — declares its own routing scope and defers
    # synthesis to the dedicated blocks.
    assert "how to ROUTE the incoming user turn before any tool runs" in grounding
    assert "NOT govern how you write your final synthesis" in grounding
    assert "<response_synthesis>" in grounding
    assert "<grounding_transparency>" in grounding

    # <ambiguity_handling> rule 5 — same scope, stated as a pre-tool routing
    # decision plus a narrow allowance for the first synthesis turn after an
    # empty tool round.
    assert "ROUTING decisions" in ambiguity
    assert "before you run any tool" in ambiguity
    assert (
        "FIRST synthesis turn right after a tool round that came back empty" in ambiguity
    )
    assert "re-asking the user at that point is a regression" in ambiguity

    # Explicit mid-loop prohibition — this is the clause that fixes the
    # 4/8 production-replay regression where the model bailed out to
    # request_clarification on the final turn.
    assert "do NOT call it mid-loop as an escape" in ambiguity
    assert "tool rounds have already returned usable data" in ambiguity
    assert "synthesize with what you have" in ambiguity
    assert "NOT a substitute for answering a substantive question" in ambiguity


def test_prompt_has_post_tool_commitment_across_three_blocks() -> None:
    """Option-B contract — after a tool round has returned non-empty sources,
    the next assistant turn must synthesise an answer, not emit another
    ``request_clarification``.

    Scope-only wording in ``<ambiguity_handling>`` was not enough to stop the
    tail-clarification regression seen on 4/8 production replays
    (01-news, 02-emp-count, 04-top-roles, 06-emp-names). The model kept
    reaching for ``request_clarification`` at the end of the tool loop as an
    "apology" for low confidence in the sources it had already gathered.

    The fix lives in three coordinated places, each of which this test pins:

    1) ``<tool_policy>`` gains an explicit post-tool commitment paragraph,
       read every turn between tool rounds, at the exact decision point
       where the model was misreaching for clarification.
    2) ``<ambiguity_handling>`` rule 5 gains two non-exhaustive galleries —
       one of trigger shapes that ARE clarify cases, one of low-confidence
       shapes that are NOT. This gives the model concrete anchors for both
       sides of the boundary without hard-coding specific cities or tools
       (anchors describe properties, not literals).
    3) ``<response_synthesis>`` gains an explicit "partial is still an
       answer" clause plus a reminder that a chip menu is not a substitute
       for text when tool data is on the table.

    Removing any one of the three would silently re-open the regression —
    hence all three are pinned in a single test with narrative assertions.
    """
    import re

    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT

    tool_policy = re.sub(
        r"\s+",
        " ",
        prompt.split("<tool_policy>", 1)[1].split("</tool_policy>", 1)[0],
    )
    ambiguity = re.sub(
        r"\s+",
        " ",
        prompt.split("<ambiguity_handling>", 1)[1].split("</ambiguity_handling>", 1)[0],
    )
    synthesis = re.sub(
        r"\s+",
        " ",
        prompt.split("<response_synthesis>", 1)[1].split("</response_synthesis>", 1)[0],
    )

    # 1) tool_policy: post-tool commitment rule.
    assert "Post-tool commitment" in tool_policy
    assert "next assistant turn MUST synthesise an answer" in tool_policy
    assert (
        'It must NOT be another `request_clarification` call dressed up as a chip menu'
        in tool_policy
    )
    assert "Re-asking the user at this point is a regression" in tool_policy

    # 2a) ambiguity_handling: illustrative gallery FOR each trigger (shapes
    #     that SHOULD clarify), described by property not by literal.
    assert "Illustrative (non-exhaustive) shapes for each trigger" in ambiguity
    assert "not a pattern-match list" in ambiguity
    assert "(a) un-actionable intent" in ambiguity
    assert "(b) user-owned info missing" in ambiguity
    assert "(c) no bound tool can produce it" in ambiguity

    # 2b) ambiguity_handling: counter-gallery of shapes that look
    #     low-confidence but are NOT clarify cases — the exact failure
    #     pattern from the production replays.
    assert "shapes that look low-confidence but are NOT clarify cases" in ambiguity
    assert "Known-entity + concrete-topic questions" in ambiguity
    assert "Quantitative / ranked / enumerative questions" in ambiguity
    assert "prefixed by a greeting" in ambiguity
    assert "Partial tool output is still an answer" in ambiguity

    # 2c) ambiguity_handling: (c) trigger now has the "if a tool IS capable"
    #     hedge back, restoring the tight binding 020 had.
    assert "If a bound tool IS capable of producing the information" in ambiguity
    assert "this trigger does NOT apply" in ambiguity

    # 3) response_synthesis: partial-but-transparent + explicit pointer back
    #    to the post-tool commitment rule.
    assert "If results are incomplete, still answer" in synthesis
    assert (
        'A short "maybe you meant …?" chip menu is NOT a substitute' in synthesis
    )
    assert "post-tool commitment" in synthesis


def test_agent_prompt_forbids_inline_skill_download_links() -> None:
    """Pin the post-corr-beb076bf fix.

    Symptom: agent reply contained ``[Download foo.pptx](/api/thinky-artifacts/...)``
    with a relative URL. FE markdown renderer treated it as in-app
    navigation → clicking opened a new chat tab instead of downloading.
    The artifact card (rendered by the FE from structured data) was the
    canonical download UX all along.

    The prompt MUST teach the agent that:
    1. The FE renders an artifact card automatically on
       ``status: "success"`` — that's the canonical download UI.
    2. ``url`` / ``zip_url`` in the tool result are RELATIVE paths and
       must NOT be rendered as markdown links.
    3. The reply describes the deliverable in prose; download is the
       FE's job.
    """
    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    assert "<skill_artifact_handling>" in prompt
    # Names the three skills concretely so the rule is unambiguous.
    assert "powerpoint-deck" in prompt
    assert "html-presentation" in prompt
    assert "html-landing-pages" in prompt
    # Calls out the relative-URL trap by its concrete shape so the
    # model has a salient reason not to copy URLs verbatim.
    assert "/api/thinky-artifacts/" in prompt
    # Must explicitly forbid the markdown shape we observed in prod.
    assert "DO NOT include markdown download links" in prompt
    # Reassurance: the card exists and works — not "you are forbidden
    # from helping the user", but "the FE handles it for you".
    assert "interactive download card" in prompt or "download card" in prompt


def test_agent_prompt_skill_block_lives_inside_static_cache_prefix() -> None:
    """The new ``<skill_artifact_handling>`` block must precede the
    static-suffix marker so it stays inside the cached prefix and
    doesn't blow the cache hit on every skill turn."""
    from retrieval_agent.graph.nodes import agent as agent_module

    prompt = agent_module.AGENT_SYSTEM_PROMPT
    skill_idx = prompt.index("<skill_artifact_handling>")
    marker_idx = prompt.index(agent_module._STATIC_SUFFIX_MARKER)
    assert skill_idx < marker_idx, (
        "skill_artifact_handling moved past the cache-prefix marker — "
        "skill turns will now miss the prompt cache"
    )
