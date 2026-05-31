"""Unit tests for graph search helper logic."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel

from retrieval_agent.core.types import Failure, RetrievalResult, Success
from retrieval_agent.tools.definitions.graph.graph_search import (
    _DEFAULT_MAX_CYPHER_CANDIDATES,
    _DEFAULT_MAX_HOP_DEPTH,
    _DEFAULT_SCHEMA_TEXT_BUDGET,
    _FUZZY_MATCH_NOTE,
    Chain,
    HopPattern,
    SchemaReference,
    _build_few_shot_examples,
    _build_planner_system_prompt,
    _build_schema_context,
    _build_schema_index,
    _classify_property_role,
    _collect_name_like_properties,
    _detect_truncation,
    _entity_resolution_probe,
    _enumerate_chains,
    _extract_executed_hop_metrics,
    _extract_probe_terms,
    _format_chain,
    _format_results,
    _is_read_only_cypher,
    _iter_hop_patterns,
    _normalize_cypher,
    _parse_hop_bounds,
    _resolve_max_hop_depth,
    _resolve_schema_text_budget,
    _SchemaIndex,
    _validate_cypher_against_schema,
    _validate_references_against_schema,
    create_graph_search_tool,
)


class TestNormalizeCypher:
    """Tests for _normalize_cypher helper."""

    def test_strips_code_fences_and_semicolon(self) -> None:
        raw = "```cypher\nMATCH (n) RETURN n LIMIT 5;\n```"
        assert _normalize_cypher(raw) == "MATCH (n) RETURN n LIMIT 5"

    def test_preserves_plain_query(self) -> None:
        raw = "MATCH (u:User) RETURN u"
        assert _normalize_cypher(raw) == raw


class TestReadOnlyCypherValidation:
    """Tests for read-only Cypher guardrails."""

    def test_accepts_safe_read_query(self) -> None:
        ok, reason = _is_read_only_cypher("MATCH (n) RETURN n LIMIT 10")
        assert ok is True
        assert reason == ""

    def test_rejects_write_query(self) -> None:
        ok, reason = _is_read_only_cypher("MATCH (n) SET n.flag = true RETURN n")
        assert ok is False
        assert "forbidden token" in reason

    def test_rejects_empty_query(self) -> None:
        ok, reason = _is_read_only_cypher("   ")
        assert ok is False
        assert "empty" in reason.lower()


class TestSchemaContextFormatting:
    """Tests for annotated schema context rendering."""

    def test_builds_node_and_relationship_sections_with_role_annotations(
        self,
    ) -> None:
        graph_schema = {
            "node_labels": [
                {
                    "label": "Person",
                    "properties": [{"name": "name"}, {"name": "title"}],
                }
            ],
            "relationship_types": [
                {
                    "type": "REPORTS_TO",
                    "from_label": "Person",
                    "to_label": "Person",
                    "properties": [{"name": "since"}],
                }
            ],
        }

        result = _build_schema_context(graph_schema)

        # Annotated format: label | role=prop, prop ...
        assert "Node labels" in result
        assert "- Person | name=name, title" in result
        assert "Relationship types:" in result
        assert "(Person)-[:REPORTS_TO]->(Person)" in result
        assert "since" in result

    def test_groups_properties_by_role(self) -> None:
        graph_schema = {
            "node_labels": [
                {
                    "label": "Employee",
                    "properties": [
                        {"name": "fullName"},
                        {"name": "email"},
                        {"name": "id"},
                        {"name": "headcount"},
                        {"name": "createdAt"},
                        {"name": "managerTeam"},
                    ],
                }
            ]
        }
        result = _build_schema_context(graph_schema)
        # Each role emits a discrete "role=..." group
        assert "name=fullName" in result
        assert "contact=email" in result
        assert "id=id" in result
        assert "numeric=headcount" in result
        assert "timestamp=createdAt" in result
        assert "other=managerTeam" in result

    def test_renders_every_label_and_property_without_per_item_caps(
        self,
    ) -> None:
        # Regression guard: per-item/per-property caps silently hid
        # labels and properties from the planner. The helper must now
        # render EVERY entry; only the single total-char safety net
        # may trim, and only when pathologically large.
        schema = {
            "node_labels": [
                {
                    "label": f"Label{i}",
                    "properties": [{"name": f"prop_{j}"} for j in range(40)],
                }
                for i in range(50)
            ],
            "relationship_types": [
                {
                    "type": f"REL_{k}",
                    "from_label": f"Label{k % 50}",
                    "to_label": f"Label{(k + 1) % 50}",
                    "properties": [{"name": f"rp_{m}"} for m in range(25)],
                }
                for k in range(30)
            ],
        }
        result = _build_schema_context(schema)
        # All 50 labels rendered (no _MAX_SCHEMA_ITEMS cap).
        assert "- Label0 |" in result
        assert "- Label49 |" in result
        # All 40 properties on a label rendered (no per-label cap).
        assert "prop_0" in result
        assert "prop_39" in result
        # All 30 rel types rendered (no per-rel-type cap).
        assert ":REL_0" in result
        assert ":REL_29" in result

    def test_truncation_emits_explicit_marker_and_logs_warning(self) -> None:
        # Safety-net budget only fires for pathologically large schemas.
        # When it does, the output must carry an explicit marker so the
        # planner knows the schema was clipped.
        huge_schema = {
            "node_labels": [
                {
                    "label": f"Label{i}",
                    "properties": [{"name": f"p_{j}" * 5} for j in range(60)],
                }
                for i in range(500)
            ]
        }
        result = _build_schema_context(huge_schema)
        assert "[truncated:" in result
        assert "RA_GRAPH_SCHEMA_BUDGET" in result
        assert len(result) <= _DEFAULT_SCHEMA_TEXT_BUDGET

    def test_budget_env_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_SCHEMA_BUDGET", "500")
        assert _resolve_schema_text_budget() == 500
        monkeypatch.setenv("RA_GRAPH_SCHEMA_BUDGET", "not-a-number")
        assert _resolve_schema_text_budget() == _DEFAULT_SCHEMA_TEXT_BUDGET
        monkeypatch.setenv("RA_GRAPH_SCHEMA_BUDGET", "0")
        assert _resolve_schema_text_budget() == _DEFAULT_SCHEMA_TEXT_BUDGET


class TestClassifyPropertyRole:
    """Heuristic classifier used for schema annotation and few-shots."""

    def test_detects_name_like(self) -> None:
        assert _classify_property_role("fullName") == "name"
        assert _classify_property_role("displayLabel") == "name"
        assert _classify_property_role("title") == "name"

    def test_detects_id_contact_timestamp_numeric(self) -> None:
        assert _classify_property_role("id") == "id"
        assert _classify_property_role("document_id") == "id"
        assert _classify_property_role("email") == "contact"
        assert _classify_property_role("createdAt") == "timestamp"
        assert _classify_property_role("headcount") == "numeric"

    def test_unknown_defaults_to_other(self) -> None:
        assert _classify_property_role("managedCategory") == "other"


class TestBuildFewShotExamples:
    """Dynamic few-shot examples for the planner."""

    def test_emits_example_per_label_with_name_property(self) -> None:
        schema = {
            "node_labels": [
                {
                    "label": "Employee",
                    "properties": [{"name": "fullName"}, {"name": "email"}],
                },
                {
                    "label": "Department",
                    "properties": [{"name": "name"}],
                },
            ]
        }
        out = _build_few_shot_examples(schema)
        # Uses the actual schema property names, not hardcoded guesses.
        assert "MATCH (e:Employee)" in out
        assert "e.fullName" in out
        assert "MATCH (d:Department)" in out
        assert "d.name" in out
        assert "toLower" in out

    def test_skips_labels_without_name_properties(self) -> None:
        schema = {
            "node_labels": [
                {
                    "label": "Snapshot",
                    "properties": [{"name": "captured_at"}, {"name": "count"}],
                }
            ]
        }
        assert _build_few_shot_examples(schema) == ""

    def test_respects_max_examples_cap(self) -> None:
        schema = {
            "node_labels": [
                {"label": f"L{i}", "properties": [{"name": f"name{i}"}]} for i in range(10)
            ]
        }
        out = _build_few_shot_examples(schema, max_examples=2)
        assert out.count("MATCH (") == 2


class TestBuildPlannerSystemPrompt:
    """System prompt composition: rules + schema + examples."""

    def test_schema_is_embedded_in_system_prompt(self) -> None:
        prompt = _build_planner_system_prompt(
            "Node labels:\n- Employee | name=fullName",
            "Example queries (templates derived from your schema — adapt them):\n"
            "MATCH (e:Employee) ...",
        )
        assert "SAFE, READ-ONLY Cypher" in prompt
        assert "- Employee | name=fullName" in prompt
        # Schema grounding must be explicit so the LLM treats it as a
        # constraint, not a suggestion.
        assert "ONLY" in prompt
        assert "references_used" in prompt
        assert "Example queries" in prompt

    def test_omits_example_section_when_no_examples_available(self) -> None:
        prompt = _build_planner_system_prompt("Node labels:\n- X | (no properties)", "")
        assert "Example queries" not in prompt


class TestGraphSearchExecution:
    """Execution tests for NL->Cypher behavior."""

    @pytest.mark.asyncio
    async def test_query_uses_nl_to_cypher_and_not_fulltext(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(return_value=(["MATCH (n) RETURN n LIMIT 1"], "ok", 1, [])),
            ) as mock_generate,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(
                    return_value=Success(
                        [
                            RetrievalResult(
                                id="n1",
                                content="node",
                                score=1.0,
                                source="neo4j",
                                metadata={},
                            )
                        ]
                    )
                ),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = {
                "node_labels": [{"label": "Employee", "properties": [{"name": "fullName"}]}],
                "relationship_types": [{"type": "REPORTS_TO"}],
            }

            result = await tool.ainvoke({"query": "Who reports to Marcel?"})

        assert "Graph mode: nl_to_cypher" in result
        assert mock_generate.await_count == 1
        assert mock_cypher.await_count == 1

    @pytest.mark.asyncio
    async def test_query_executes_multiple_candidates_and_merges(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        side_effects = [
            Success(
                [
                    RetrievalResult(
                        id="n1",
                        content="first",
                        score=0.7,
                        source="neo4j",
                        metadata={},
                    )
                ]
            ),
            Success(
                [
                    RetrievalResult(
                        id="n2",
                        content="second",
                        score=0.9,
                        source="neo4j",
                        metadata={},
                    )
                ]
            ),
        ]

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(
                    return_value=(
                        [
                            "MATCH (n) RETURN n LIMIT 1",
                            "MATCH (m) RETURN m LIMIT 1",
                        ],
                        "two-path plan",
                        2,
                        [],
                    )
                ),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(side_effect=side_effects),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = {
                "node_labels": [{"label": "Employee", "properties": [{"name": "fullName"}]}],
                "relationship_types": [{"type": "REPORTS_TO"}],
            }

            result = await tool.ainvoke({"query": "show linked entities"})

        assert "Graph mode: nl_to_cypher" in result
        assert "second" in result
        assert mock_cypher.await_count == 2

    @pytest.mark.asyncio
    async def test_repair_path_triggers_when_all_candidates_return_zero_rows(
        self,
    ) -> None:
        """Regression for the Lars Bloch / Christian Pedersen failure mode.

        The previous gate (``not merged_rows and errors``) skipped the
        repair attempt when every candidate executed cleanly but returned
        zero rows — exactly what happened when the planner used the
        non-existent ``.name`` property. After the fix the repair path
        must run on empty results too.
        """
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        repaired_row = RetrievalResult(
            id="r1",
            content="repaired-hit",
            score=0.95,
            source="neo4j",
            metadata={},
        )
        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(
                    return_value=(
                        ["MATCH (p) WHERE p.name = 'Lars Bloch' RETURN p"],
                        "strict-equality",
                        1,
                        [],
                    )
                ),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_query",
                new=AsyncMock(
                    return_value=(
                        "MATCH (e:Employee) WHERE toLower(e.fullName) CONTAINS 'bloch' RETURN e",
                        "repaired",
                    )
                ),
            ) as mock_repair,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(
                    side_effect=[
                        Success([]),
                        Success([repaired_row]),
                    ]
                ),
            ),
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = {
                "node_labels": [{"label": "Employee", "properties": [{"name": "fullName"}]}],
                "relationship_types": [{"type": "REPORTS_TO"}],
            }

            result = await tool.ainvoke({"query": "Tell me about Lars Bloch"})

        assert "repaired-hit" in result
        assert mock_repair.await_count == 1
        # Repair hint should be the most actionable signal available.
        # Here the validator caught a schema violation (`p.name` does not
        # exist on any label), so the hint surfaces that rather than the
        # generic "0 rows" message.
        assert mock_repair.await_args is not None
        hint = mock_repair.await_args.kwargs["previous_error"].lower()
        assert "schema violations" in hint
        assert "'name'" in hint

    @pytest.mark.asyncio
    async def test_entity_resolution_probe_runs_when_all_else_fails(self) -> None:
        """When the planner + repair both yield zero, the probe surfaces hints."""
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        probe_hit = RetrievalResult(
            id="probe1",
            content="Employee fullName=Lars Bloch",
            score=0.5,
            source="neo4j",
            metadata={},
        )
        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(
                    return_value=(
                        ["MATCH (p) WHERE p.name = 'Lars Bloch' RETURN p"],
                        "strict",
                        1,
                        [],
                    )
                ),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_query",
                new=AsyncMock(return_value=("MATCH (n) RETURN n LIMIT 0", "noop")),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._entity_resolution_probe",
                new=AsyncMock(return_value=[probe_hit]),
            ) as mock_probe,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(side_effect=[Success([]), Success([])]),
            ),
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = {
                "node_labels": [{"label": "Employee", "properties": [{"name": "fullName"}]}],
                "relationship_types": [{"type": "REPORTS_TO"}],
            }

            result = await tool.ainvoke({"query": "Tell me about Lars Bloch"})

        assert mock_probe.await_count == 1
        assert "Lars Bloch" in result

    @pytest.mark.asyncio
    async def test_query_respects_configured_max_candidates(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
            max_candidates=1,
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(
                    return_value=(
                        [
                            "MATCH (n) RETURN n LIMIT 1",
                            "MATCH (m) RETURN m LIMIT 1",
                        ],
                        "planner says execute both",
                        2,
                        [],
                    )
                ),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(
                    return_value=Success(
                        [
                            RetrievalResult(
                                id="n1",
                                content="only-first",
                                score=0.8,
                                source="neo4j",
                                metadata={},
                            )
                        ]
                    )
                ),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = {
                "node_labels": [{"label": "Employee", "properties": [{"name": "fullName"}]}],
                "relationship_types": [{"type": "REPORTS_TO"}],
            }

            result = await tool.ainvoke({"query": "show linked entities"})

        assert "Graph mode: nl_to_cypher" in result
        assert mock_cypher.await_count == 1


class TestExtractProbeTerms:
    """Term extraction for the last-chance entity-resolution probe."""

    def test_picks_proper_nouns_first(self) -> None:
        terms = _extract_probe_terms("Tell me about Lars Bloch please")
        assert terms == ["Lars", "Bloch"]

    def test_falls_back_to_long_tokens_when_no_proper_nouns(self) -> None:
        terms = _extract_probe_terms("describe contracting workflows for vendors")
        assert "contracting" in terms
        assert "workflows" in terms
        assert "for" not in terms

    def test_drops_english_stopwords_and_short_tokens(self) -> None:
        terms = _extract_probe_terms("what is the of an by")
        assert terms == []

    def test_caps_to_three_terms(self) -> None:
        terms = _extract_probe_terms("Alpha Beta Gamma Delta Epsilon Zeta")
        assert len(terms) == 3


class TestCollectNameLikeProperties:
    """Schema-driven discovery of name-like properties."""

    def test_picks_properties_matching_name_title_label_display(self) -> None:
        schema = {
            "node_labels": [
                {
                    "label": "Employee",
                    "properties": [
                        {"name": "fullName"},
                        {"name": "email"},
                        {"name": "title"},
                    ],
                },
                {
                    "label": "Department",
                    "properties": [{"name": "name"}, {"name": "headcount"}],
                },
                {
                    "label": "Document",
                    "properties": [{"name": "displayName"}, {"name": "label"}],
                },
            ]
        }
        picks = _collect_name_like_properties(schema)
        assert picks == ["fullName", "title", "name", "displayName", "label"]

    def test_returns_empty_for_missing_or_malformed_schema(self) -> None:
        assert _collect_name_like_properties({}) == []
        assert _collect_name_like_properties({"node_labels": None}) == []
        assert _collect_name_like_properties({"node_labels": [{"properties": "no"}]}) == []

    def test_does_not_hardcode_property_names(self) -> None:
        # If the schema only exposes a custom name-like key, the helper
        # must still discover it (proves the heuristic is schema-driven).
        schema = {"node_labels": [{"label": "Project", "properties": [{"name": "projectName"}]}]}
        assert _collect_name_like_properties(schema) == ["projectName"]


class TestEntityResolutionProbe:
    """Behavioural tests for the probe itself."""

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_distinctive_terms(self) -> None:
        rows = await _entity_resolution_probe(
            question="who and what",
            client=object(),  # type: ignore[arg-type]
            name_properties=["fullName"],
        )
        assert rows == []

    @pytest.mark.asyncio
    async def test_returns_empty_when_no_name_properties_in_schema(self) -> None:
        rows = await _entity_resolution_probe(
            question="news on Lars Bloch",
            client=object(),  # type: ignore[arg-type]
            name_properties=[],
        )
        assert rows == []

    @pytest.mark.asyncio
    async def test_uses_only_caller_supplied_properties(self) -> None:
        """The probe must build Cypher from the schema-derived list."""
        captured_cypher: str = ""
        captured_limit: int = 0

        async def _fake_search(*, cypher_query: str, client, limit: int):
            nonlocal captured_cypher, captured_limit
            captured_cypher = cypher_query
            captured_limit = limit
            return Success(
                [
                    RetrievalResult(
                        id="e1",
                        content="hit",
                        score=0.5,
                        source="neo4j",
                        metadata={},
                    )
                ]
            )

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
            new=AsyncMock(side_effect=_fake_search),
        ):
            rows = await _entity_resolution_probe(
                question="news on Lars Bloch",
                client=object(),  # type: ignore[arg-type]
                name_properties=["projectName", "alias"],
                limit=5,
            )

        assert len(rows) == 1
        assert "tolower" in captured_cypher.lower()
        assert "contains" in captured_cypher.lower()
        assert "'lars'" in captured_cypher
        assert "'bloch'" in captured_cypher
        assert "projectName" in captured_cypher
        assert "alias" in captured_cypher
        # Nothing else should leak in — the probe must not assume any
        # property names that the caller did not supply.
        assert "fullName" not in captured_cypher
        assert "displayName" not in captured_cypher
        assert captured_limit == 5

    @pytest.mark.asyncio
    async def test_swallows_failures_to_avoid_blocking_callers(self) -> None:
        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
            new=AsyncMock(return_value=Failure(error="boom")),
        ):
            rows = await _entity_resolution_probe(
                question="who is Lars Bloch",
                client=object(),  # type: ignore[arg-type]
                name_properties=["fullName"],
            )
        assert rows == []

    @pytest.mark.asyncio
    async def test_drops_terms_containing_quote_and_backtick_breakout(self) -> None:
        """Whitelist validation must reject any term that could break out of a literal."""
        captured_cypher: str = ""

        async def _fake_search(*, cypher_query: str, client, limit: int):
            nonlocal captured_cypher
            captured_cypher = cypher_query
            return Success([])

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
            new=AsyncMock(side_effect=_fake_search),
        ):
            rows = await _entity_resolution_probe(
                question="info on O'Brien' OR 1=1 /* `evil` */",
                client=object(),  # type: ignore[arg-type]
                name_properties=["fullName"],
            )

        assert rows == []
        # Every injection token must be dropped before interpolation.
        # "info" is a safe alphanumeric survivor; everything else must go.
        assert "/*" not in captured_cypher
        assert "*/" not in captured_cypher
        assert "`evil`" not in captured_cypher
        assert "OR 1=1" not in captured_cypher
        assert "O'Brien" not in captured_cypher
        assert "obrien" not in captured_cypher.lower()

    @pytest.mark.asyncio
    async def test_drops_property_names_with_unsafe_characters(self) -> None:
        """Backtick-escaped property names cannot smuggle identifiers past the gate."""
        captured_cypher: str = ""

        async def _fake_search(*, cypher_query: str, client, limit: int):
            nonlocal captured_cypher
            captured_cypher = cypher_query
            return Success([])

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
            new=AsyncMock(side_effect=_fake_search),
        ):
            await _entity_resolution_probe(
                question="news on Lars Bloch",
                client=object(),  # type: ignore[arg-type]
                name_properties=["fullName", "bad`name", "drop;table", "ok2"],
            )

        assert "fullName" in captured_cypher
        assert "ok2" in captured_cypher
        assert "bad`name" not in captured_cypher
        assert "drop;table" not in captured_cypher

    @pytest.mark.asyncio
    async def test_label_scope_restricts_match_to_schema_labels(self) -> None:
        """When labels are supplied, the MATCH clause must filter on them."""
        captured_cypher: str = ""

        async def _fake_search(*, cypher_query: str, client, limit: int):
            nonlocal captured_cypher
            captured_cypher = cypher_query
            return Success([])

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
            new=AsyncMock(side_effect=_fake_search),
        ):
            await _entity_resolution_probe(
                question="news on Lars Bloch",
                client=object(),  # type: ignore[arg-type]
                name_properties=["fullName"],
                labels=["Employee", "Person"],
            )

        assert "n:Employee" in captured_cypher
        assert "n:Person" in captured_cypher


class TestPlannerDefaults:
    """Guards against silently regressing the candidate budget."""

    def test_max_cypher_candidates_default_is_at_least_six(self) -> None:
        # Sized to fit a strict + fuzzy + label-scoped trio in one plan.
        assert _DEFAULT_MAX_CYPHER_CANDIDATES >= 6


_SAMPLE_SCHEMA: dict[str, object] = {
    "node_labels": [
        {
            "label": "Employee",
            "properties": [
                {"name": "fullName"},
                {"name": "title"},
                {"name": "email"},
            ],
        },
        {
            "label": "Department",
            "properties": [{"name": "name"}, {"name": "headcount"}],
        },
    ],
    "relationship_types": [{"type": "REPORTS_TO"}, {"type": "WORKS_IN"}],
}


class TestSchemaIndex:
    """Builder produces a structured view of the schema."""

    def test_indexes_labels_rel_types_and_properties(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        assert index.labels == frozenset({"Employee", "Department"})
        assert index.rel_types == frozenset({"REPORTS_TO", "WORKS_IN"})
        assert index.properties_per_label["Employee"] == frozenset({"fullName", "title", "email"})
        assert index.properties_per_label["Department"] == frozenset({"name", "headcount"})
        assert "fullName" in index.all_properties
        assert "headcount" in index.all_properties

    def test_returns_empty_index_for_missing_or_malformed_schema(self) -> None:
        empty = _build_schema_index({})
        assert empty.is_empty
        garbage = _build_schema_index({"node_labels": "nope"})
        assert garbage.is_empty


class TestValidateCypherAgainstSchema:
    """Conservative validator: catches confident violations only."""

    def test_returns_empty_when_schema_is_unknown(self) -> None:
        empty_index = _build_schema_index({})
        assert _validate_cypher_against_schema("MATCH (e:Employee) RETURN e", empty_index) == []

    def test_clean_query_passes_with_no_errors(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = (
            "MATCH (e:Employee)-[:WORKS_IN]->(d:Department) "
            "WHERE toLower(e.fullName) CONTAINS 'bloch' "
            "RETURN e.fullName, d.name LIMIT 5"
        )
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_flags_property_missing_on_labeled_alias(self) -> None:
        # Regression for the planner emitting ``e.name`` when the
        # property on Employee is actually ``fullName``.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee) WHERE e.name = 'Lars Bloch' RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        assert len(violations) == 1
        assert "Property 'name'" in violations[0]
        assert "Employee" in violations[0]
        assert "fullName" in violations[0]

    def test_flags_unknown_label(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (p:Person) WHERE p.fullName = 'X' RETURN p"
        violations = _validate_cypher_against_schema(cypher, index)
        assert any("Person" in v and "Unknown node label" in v for v in violations)

    def test_flags_unknown_relationship_type(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee)-[:MANAGES]->(d:Department) RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        assert any("MANAGES" in v and "Unknown relationship type" in v for v in violations)

    def test_untyped_alias_passes_when_property_exists_on_some_label(self) -> None:
        # When the planner uses a bare alias and the property exists on
        # at least one label in the schema, stay silent — we cannot
        # infer which label was intended without false-positive risk.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (n) WHERE n.name = 'X' RETURN n"  # name is on Department
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_untyped_alias_flags_property_absent_from_entire_schema(self) -> None:
        # When the property does not exist on ANY label, we are safe to
        # flag it: there is no label assignment that would make it
        # valid. Catches truly hallucinated property names.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (n) WHERE n.totallyMadeUp = 'X' RETURN n"
        violations = _validate_cypher_against_schema(cypher, index)
        assert len(violations) == 1
        assert "totallyMadeUp" in violations[0]
        assert "does not appear on any label" in violations[0]

    def test_does_not_match_dot_inside_string_literal(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee) WHERE e.email = 'a.b@c.com' RETURN e"
        # No violation: the `.b@c.com` substring is inside a string
        # literal and must not be parsed as a property access.
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_does_not_misread_function_calls_as_property_access(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee) WHERE toLower(e.fullName) CONTAINS toLower('bloch') RETURN e"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_deduplicates_repeated_violations(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee) WHERE e.name = 'X' OR e.name = 'Y' RETURN e.name"
        violations = _validate_cypher_against_schema(cypher, index)
        # Same (label, prop) violation appears multiple times in the
        # query but should only be reported once.
        assert len(violations) == 1

    def test_flags_inline_map_property_missing_on_label(self) -> None:
        # Regression for the Lars Bloch trace: the agent wrote
        # ``(e:Employee {name: 'Lars Bloch'})`` on a schema whose
        # name-identifier is ``fullName``. The ``e.propName`` validator
        # did not catch it because there's no dot-access; the inline-map
        # check does.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee {name: 'Lars Bloch'}) RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        assert any("'name'" in v and "Employee" in v and "fullName" in v for v in violations)

    def test_inline_map_clean_when_property_matches_label(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee {fullName: 'Lars Bloch'}) RETURN e"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_inline_map_flags_multiple_bad_keys(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee {name: 'X', nickName: 'Y'}) RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        flagged_props = {v.split("'")[1] for v in violations if "is not defined on label" in v}
        assert {"name", "nickName"} <= flagged_props

    def test_inline_map_ignores_string_literal_braces(self) -> None:
        # A ``{`` inside a string literal must not be parsed as a map.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        cypher = "MATCH (e:Employee) WHERE e.fullName = '{name: X}' RETURN e"
        assert _validate_cypher_against_schema(cypher, index) == []


class TestValidateRelationshipEndpoints:
    """Validator catches reversed or mis-endpointed relationships."""

    # Schema with a directional rel: Employee -[:REPORTS_TO]-> Employee
    # and Employee -[:WORKS_IN]-> Department.
    _DIRECTIONAL_SCHEMA: dict[str, object] = {
        "node_labels": [
            {"label": "Employee", "properties": [{"name": "fullName"}]},
            {"label": "Department", "properties": [{"name": "name"}]},
            {"label": "Company", "properties": [{"name": "name"}]},
        ],
        "relationship_types": [
            {
                "type": "REPORTS_TO",
                "from_label": "Employee",
                "to_label": "Employee",
            },
            {
                "type": "WORKS_IN",
                "from_label": "Employee",
                "to_label": "Department",
            },
        ],
    }

    def test_clean_directed_traversal_passes(self) -> None:
        index = _build_schema_index(self._DIRECTIONAL_SCHEMA)
        cypher = "MATCH (e:Employee)-[:WORKS_IN]->(d:Department) RETURN e"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_reversed_directed_traversal_is_flagged(self) -> None:
        index = _build_schema_index(self._DIRECTIONAL_SCHEMA)
        cypher = "MATCH (d:Department)-[:WORKS_IN]->(e:Employee) RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        assert any("Department" in v and "WORKS_IN" in v and "Employee" in v for v in violations)

    def test_wrong_endpoint_label_is_flagged(self) -> None:
        index = _build_schema_index(self._DIRECTIONAL_SCHEMA)
        cypher = "MATCH (e:Employee)-[:WORKS_IN]->(c:Company) RETURN e"
        violations = _validate_cypher_against_schema(cypher, index)
        assert any("Company" in v and "WORKS_IN" in v for v in violations)

    def test_undirected_match_accepts_either_direction(self) -> None:
        # When no direction is implied by the query, accept the pattern
        # as long as either forward or reverse exists in the schema.
        index = _build_schema_index(self._DIRECTIONAL_SCHEMA)
        cypher = "MATCH (d:Department)-[:WORKS_IN]-(e:Employee) RETURN e"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_untyped_alias_is_not_flagged(self) -> None:
        # If either side is untyped we can't infer endpoints — stay
        # silent to avoid false positives.
        index = _build_schema_index(self._DIRECTIONAL_SCHEMA)
        cypher = "MATCH (a)-[:WORKS_IN]->(b:Department) RETURN b"
        assert _validate_cypher_against_schema(cypher, index) == []


class TestValidateReferencesAgainstSchema:
    """Self-check: validate the planner's declared (label, property) pairs."""

    def test_returns_empty_when_references_are_empty(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        assert _validate_references_against_schema([], index) == []

    def test_returns_empty_when_schema_is_unknown(self) -> None:
        empty_index = _build_schema_index({})
        refs = [SchemaReference(label="Anything", property="whatever")]
        assert _validate_references_against_schema(refs, empty_index) == []

    def test_passes_clean_references(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        refs = [
            SchemaReference(label="Employee", property="fullName"),
            SchemaReference(label="Department", property="name"),
            SchemaReference(label="Employee"),  # label-only reference
        ]
        assert _validate_references_against_schema(refs, index) == []

    def test_flags_unknown_label(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        refs = [SchemaReference(label="Person", property="fullName")]
        violations = _validate_references_against_schema(refs, index)
        assert len(violations) == 1
        assert "unknown label 'Person'" in violations[0]

    def test_flags_property_not_on_label(self) -> None:
        # Same failure mode as the Lars Bloch case: Employee has
        # fullName, not name.
        index = _build_schema_index(_SAMPLE_SCHEMA)
        refs = [SchemaReference(label="Employee", property="name")]
        violations = _validate_references_against_schema(refs, index)
        assert len(violations) == 1
        assert "'Employee.name'" in violations[0]
        assert "fullName" in violations[0]

    def test_deduplicates_repeated_references(self) -> None:
        index = _build_schema_index(_SAMPLE_SCHEMA)
        refs = [
            SchemaReference(label="Employee", property="name"),
            SchemaReference(label="Employee", property="name"),
        ]
        assert len(_validate_references_against_schema(refs, index)) == 1


class TestRepairPathValidation:
    """Repair path gets the same safety net as the planner."""

    @pytest.mark.asyncio
    async def test_flagged_repair_draft_triggers_self_corrective_reprompt(
        self,
    ) -> None:
        """First repair draft violates schema → function re-prompts once.

        Guards against the repair pass silently regressing to a
        pre-validator state. If the first draft references a
        non-existent label/prop, the second call must receive the
        violation as a hint.
        """
        from retrieval_agent.tools.definitions.graph import graph_search as gs

        # First draft is flagged (Employee has no 'name' property),
        # second draft is clean.
        drafts = [
            gs.CypherDraft(
                cypher_query="MATCH (e:Employee) WHERE e.name = 'X' RETURN e",
                confidence=0.5,
                notes="bad",
                references_used=[SchemaReference(label="Employee", property="name")],
            ),
            gs.CypherDraft(
                cypher_query=("MATCH (e:Employee) WHERE toLower(e.fullName) CONTAINS 'x' RETURN e"),
                confidence=0.9,
                notes="good",
                references_used=[SchemaReference(label="Employee", property="fullName")],
            ),
        ]

        calls: list[str] = []

        class _FakeGenerator:
            async def generate_structured(
                self,
                *,
                response_model,
                prompt: str,
                system_prompt: str,
                temperature: float,
                max_tokens,
                max_retries: int,
            ):
                calls.append(prompt)
                return drafts.pop(0)

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search._get_generator",
            return_value=_FakeGenerator(),
        ):
            index = _build_schema_index(_SAMPLE_SCHEMA)
            cypher, _notes = await gs._generate_cypher_query(
                question="Tell me about X",
                schema_context=_build_schema_context(_SAMPLE_SCHEMA),
                few_shot=_build_few_shot_examples(_SAMPLE_SCHEMA),
                schema_index=index,
            )

        # Two drafts were requested; the second prompt included the
        # validator's hint so the LLM could correct.
        assert len(calls) == 2
        assert "Schema violations" in calls[1]
        assert "fullName" in calls[1]
        # Final output is the clean draft.
        assert "toLower" in cypher

    @pytest.mark.asyncio
    async def test_repair_skips_validation_when_schema_index_absent(self) -> None:
        """Backwards-compat: no schema_index → no validation pass."""
        from retrieval_agent.tools.definitions.graph import graph_search as gs

        call_count = {"n": 0}

        class _FakeGenerator:
            async def generate_structured(self, **kwargs):
                call_count["n"] += 1
                return gs.CypherDraft(
                    cypher_query="MATCH (n) RETURN n LIMIT 1",
                    confidence=0.5,
                    notes="ok",
                )

        with patch(
            "retrieval_agent.tools.definitions.graph.graph_search._get_generator",
            return_value=_FakeGenerator(),
        ):
            cypher, _ = await gs._generate_cypher_query(
                question="anything",
                schema_context="",
            )
        assert call_count["n"] == 1
        assert "MATCH" in cypher


class TestValidatorPipelineIntegration:
    """End-to-end: validator re-ranks candidates and shapes repair hint."""

    @pytest.mark.asyncio
    async def test_clean_candidate_is_executed_before_flagged_one(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        flagged_first = "MATCH (e:Employee) WHERE e.name = 'X' RETURN e"
        clean_second = "MATCH (e:Employee) WHERE toLower(e.fullName) CONTAINS 'x' RETURN e"

        executed: list[str] = []

        async def _capture(*, cypher_query: str, client, limit: int):
            executed.append(cypher_query)
            return Success(
                [
                    RetrievalResult(
                        id="e1",
                        content="hit",
                        score=0.9,
                        source="neo4j",
                        metadata={},
                    )
                ]
            )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(return_value=([flagged_first, clean_second], "ok", 1, [])),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(side_effect=_capture),
            ),
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = []
            mock_store.get_static_graph.return_value = _SAMPLE_SCHEMA

            await tool.ainvoke({"query": "Tell me about X"})

        assert executed[0] == clean_second

    @pytest.mark.asyncio
    async def test_repair_hint_includes_schema_violations_when_present(
        self,
    ) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        flagged = "MATCH (e:Employee) WHERE e.name = 'Lars Bloch' RETURN e"

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(return_value=([flagged], "strict", 1, [])),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_query",
                new=AsyncMock(return_value=("MATCH (n) RETURN n LIMIT 0", "noop")),
            ) as mock_repair,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._entity_resolution_probe",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(return_value=Success([])),
            ),
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = []
            mock_store.get_static_graph.return_value = _SAMPLE_SCHEMA

            await tool.ainvoke({"query": "Tell me about Lars Bloch"})

        assert mock_repair.await_args is not None
        hint = mock_repair.await_args.kwargs["previous_error"]
        assert "Schema violations" in hint
        assert "Property 'name'" in hint
        assert "Employee" in hint
        assert "fullName" in hint

    @pytest.mark.asyncio
    async def test_reference_violations_surface_in_repair_hint(self) -> None:
        """Planner's self-declared (label, prop) mismatch drives the hint.

        Even when the Cypher text itself happens to look clean, a
        hallucinated reference in ``references_used`` is enough to
        shape the repair hint — catching enumerated mistakes directly
        rather than waiting for an empty-row execution.
        """
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        clean_text = "MATCH (e:Employee) WHERE toLower(e.fullName) CONTAINS 'x' RETURN e"

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(
                    return_value=(
                        [clean_text],
                        "ok",
                        1,
                        # Planner *says* it used a hallucinated label.
                        [SchemaReference(label="Ghost", property="fullName")],
                    )
                ),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_query",
                new=AsyncMock(return_value=("MATCH (n) RETURN n LIMIT 0", "noop")),
            ) as mock_repair,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._entity_resolution_probe",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(return_value=Success([])),
            ),
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = []
            mock_store.get_static_graph.return_value = _SAMPLE_SCHEMA

            await tool.ainvoke({"query": "Tell me about X"})

        assert mock_repair.await_args is not None
        hint = mock_repair.await_args.kwargs["previous_error"]
        assert "Schema violations" in hint
        assert "unknown label 'Ghost'" in hint


# ---------------------------------------------------------------------------
# Feature 019: Multi-hop Cypher robustness
# ---------------------------------------------------------------------------

_MULTIHOP_FIXTURE_SCHEMA: dict[str, object] = {
    "node_labels": [
        {
            "label": "Person",
            "properties": [{"name": "name"}, {"name": "email"}, {"name": "title"}],
        },
        {
            "label": "Company",
            "properties": [{"name": "name"}, {"name": "headcount"}],
        },
    ],
    "relationship_types": [
        {"type": "REPORTS_TO", "from_label": "Person", "to_label": "Person"},
        {"type": "WORKS_AT", "from_label": "Person", "to_label": "Company"},
    ],
}


def _multihop_index() -> _SchemaIndex:
    return _build_schema_index(_MULTIHOP_FIXTURE_SCHEMA)


class TestResolveMaxHopDepth:
    """Env var parsing for RA_GRAPH_MAX_HOP_DEPTH."""

    def test_default_when_unset(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("RA_GRAPH_MAX_HOP_DEPTH", raising=False)
        assert _resolve_max_hop_depth() == _DEFAULT_MAX_HOP_DEPTH

    def test_honours_valid_override(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "8")
        assert _resolve_max_hop_depth() == 8

    def test_zero_falls_back_to_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "0")
        assert _resolve_max_hop_depth() == _DEFAULT_MAX_HOP_DEPTH

    def test_negative_falls_back_to_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "-3")
        assert _resolve_max_hop_depth() == _DEFAULT_MAX_HOP_DEPTH

    def test_non_integer_falls_back_to_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "abc")
        assert _resolve_max_hop_depth() == _DEFAULT_MAX_HOP_DEPTH


class TestParseHopBounds:
    """Bounds parser for *N / *m..n / *..n / *n.. / * fragments."""

    def test_none_means_fixed_single_hop(self) -> None:
        assert _parse_hop_bounds(None, cap=5) == (1, 1)

    def test_star_alone_is_unbounded_up_to_cap(self) -> None:
        assert _parse_hop_bounds("*", cap=5) == (1, 5)

    def test_exact_length(self) -> None:
        assert _parse_hop_bounds("*3", cap=5) == (3, 3)

    def test_bounded_range(self) -> None:
        assert _parse_hop_bounds("*2..4", cap=5) == (2, 4)

    def test_upper_only(self) -> None:
        assert _parse_hop_bounds("*..3", cap=5) == (1, 3)

    def test_lower_only(self) -> None:
        assert _parse_hop_bounds("*2..", cap=5) == (2, 5)

    def test_whitespace_is_tolerated(self) -> None:
        assert _parse_hop_bounds("* 2 .. 4 ", cap=5) == (2, 4)


class TestIterHopPatterns:
    """`_iter_hop_patterns` builds HopPatterns from Cypher relationship patterns."""

    def test_fixed_single_hop_forward(self) -> None:
        cypher = "MATCH (p:Person)-[:WORKS_AT]->(c:Company) RETURN p"
        hops = [hop for hop, _ in _iter_hop_patterns(cypher, cap=5)]
        assert len(hops) == 1
        assert hops[0] == HopPattern(
            rel_type="WORKS_AT",
            direction="forward",
            min_hops=1,
            max_hops=1,
            is_variable_length=False,
        )

    def test_variable_length_bounded(self) -> None:
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..3]->(m:Person) RETURN m"
        hops = [hop for hop, _ in _iter_hop_patterns(cypher, cap=5)]
        assert len(hops) == 1
        assert hops[0].min_hops == 1
        assert hops[0].max_hops == 3
        assert hops[0].is_variable_length is True

    def test_reverse_direction(self) -> None:
        cypher = "MATCH (p:Person)<-[:REPORTS_TO*1..3]-(m:Person) RETURN m"
        hops = [hop for hop, _ in _iter_hop_patterns(cypher, cap=5)]
        assert hops[0].direction == "reverse"

    def test_undirected(self) -> None:
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..3]-(m:Person) RETURN m"
        hops = [hop for hop, _ in _iter_hop_patterns(cypher, cap=5)]
        assert hops[0].direction == "undirected"

    def test_multi_hop_chain(self) -> None:
        cypher = "MATCH (p:Person)-[:REPORTS_TO]->(m:Person)-[:WORKS_AT]->(c:Company) RETURN c"
        hops = [hop for hop, _ in _iter_hop_patterns(cypher, cap=5)]
        rel_types = [hop.rel_type for hop in hops]
        assert "REPORTS_TO" in rel_types
        assert "WORKS_AT" in rel_types


class TestVariableLengthValidation:
    """Validator accepts valid variable-length syntax and rejects precise errors.

    Covers the 10-row matrix from contracts/variable-length-cypher-validation.md.
    """

    def test_valid_fixed_single_hop_no_violations(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:WORKS_AT]->(c:Company) RETURN p"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_valid_unbounded(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*]->(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_valid_bounded(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..3]->(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_valid_upper_only(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*..2]->(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_valid_lower_only_within_cap(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*2..]->(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_valid_reverse(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)<-[:REPORTS_TO*1..3]-(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index) == []

    def test_invalid_rel_type_in_var_length_names_rel(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:FNORD*]->(m:Person) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index)
        assert errors
        assert any("FNORD" in msg for msg in errors)
        assert any("variable-length" in msg.lower() for msg in errors)

    def test_depth_overrun_named_in_violation(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..99]->(m:Person) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index, max_hop_depth=5)
        assert any("99" in msg and "5" in msg for msg in errors)
        assert any("exceeding the configured cap" in msg for msg in errors)

    def test_inverted_bounds(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*5..2]->(m:Person) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index, max_hop_depth=10)
        assert any("inverted" in msg.lower() for msg in errors)

    def test_untyped_variable_length(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[*1..3]->(m) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index)
        assert any("no relationship type" in msg for msg in errors)

    def test_string_literal_with_star_does_not_trigger(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person) WHERE p.name = 'R*1..3' RETURN p"
        assert _validate_cypher_against_schema(cypher, index) == []


class TestHopCapEnforcement:
    """Hop cap enforced per-segment and as a chain sum."""

    def test_under_cap_no_violation(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..3]->(m:Person) RETURN m"
        assert _validate_cypher_against_schema(cypher, index, max_hop_depth=5) == []

    def test_over_cap_single_segment(self) -> None:
        index = _multihop_index()
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..6]->(m:Person) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index, max_hop_depth=5)
        assert any("exceeding the configured cap of 5" in msg for msg in errors)

    def test_fixed_chain_exceeds_cap_via_sum(self) -> None:
        index = _multihop_index()
        # Six fixed hops > cap=5 — all rel types valid in our mini schema.
        cypher = (
            "MATCH (p:Person)-[:REPORTS_TO]->(m1:Person)-[:REPORTS_TO]->(m2:Person)"
            "-[:REPORTS_TO]->(m3:Person)-[:REPORTS_TO]->(m4:Person)"
            "-[:REPORTS_TO]->(m5:Person)-[:REPORTS_TO]->(m6:Person) "
            "RETURN m6"
        )
        errors = _validate_cypher_against_schema(cypher, index, max_hop_depth=5)
        assert any("total hops" in msg and "5" in msg for msg in errors)

    def test_env_override_tightens_cap(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "3")
        cap = _resolve_max_hop_depth()
        assert cap == 3
        index = _build_schema_index(_MULTIHOP_FIXTURE_SCHEMA)
        cypher = "MATCH (p:Person)-[:REPORTS_TO*1..4]->(m:Person) RETURN m"
        errors = _validate_cypher_against_schema(cypher, index, max_hop_depth=cap)
        assert any("exceeding the configured cap of 3" in msg for msg in errors)


_FIXTURES_DIR = Path(__file__).parent / "fixtures" / "multihop_cypher"


class TestMultiHopCorpus:
    """Zero false positives on valid corpus; 100% true positives on invalid."""

    @pytest.mark.parametrize(
        "entry",
        json.loads((_FIXTURES_DIR / "valid_patterns.json").read_text()),
    )
    def test_valid_patterns_produce_no_violations(self, entry: dict[str, str]) -> None:
        index = _multihop_index()
        # Use a generous cap so "within cap" patterns stay clean.
        errors = _validate_cypher_against_schema(
            entry["cypher"], index, max_hop_depth=_DEFAULT_MAX_HOP_DEPTH
        )
        assert errors == [], f"{entry['notes']}: {errors}"

    @pytest.mark.parametrize(
        "entry",
        json.loads((_FIXTURES_DIR / "invalid_patterns.json").read_text()),
    )
    def test_invalid_patterns_produce_expected_violation(self, entry: dict[str, str]) -> None:
        index = _multihop_index()
        errors = _validate_cypher_against_schema(
            entry["cypher"], index, max_hop_depth=_DEFAULT_MAX_HOP_DEPTH
        )
        assert errors, f"expected violation for {entry['cypher']}"
        keyword = entry["expected_violation_keyword"]
        assert any(keyword in msg for msg in errors), f"none of {errors} contained {keyword!r}"


class TestAdversarialCypherBlocked:
    """``_is_read_only_cypher`` must reject every entry in the malicious corpus.

    The corpus targets bypass patterns not covered by shape-level schema
    validation: semicolon breakout, comment-split keywords, ``CALL``
    subqueries, ``EXISTS { ... DELETE ... }``, ``LOAD CSV``, ``USE``
    clauses, and procedure calls. Kept as data so new attack classes
    can be added without touching the validator logic.
    """

    @pytest.mark.parametrize(
        "entry",
        json.loads((_FIXTURES_DIR / "malicious_patterns.json").read_text()),
    )
    def test_malicious_pattern_is_rejected(self, entry: dict[str, str]) -> None:
        ok, reason = _is_read_only_cypher(entry["cypher"])
        assert ok is False, f"{entry['notes']}: validator accepted {entry['cypher']!r}"
        keyword = entry["expected_violation_keyword"]
        assert keyword in reason, f"{entry['notes']}: reason {reason!r} did not mention {keyword!r}"


class TestChainEnumeration:
    """BFS chain enumeration over rel_endpoints."""

    def test_empty_endpoints(self) -> None:
        assert _enumerate_chains(frozenset(), max_depth=3) == ()

    def test_two_label_single_relationship(self) -> None:
        endpoints = frozenset({("Person", "WORKS_AT", "Company")})
        chains = _enumerate_chains(endpoints, max_depth=3)
        assert len(chains) == 1
        assert chains[0].start_label == "Person"
        assert chains[0].end_label == "Company"
        assert chains[0].labels == ("Person", "Company")

    def test_triangular_schema(self) -> None:
        endpoints = frozenset(
            {
                ("A", "R1", "B"),
                ("B", "R2", "C"),
                ("A", "R3", "C"),
            }
        )
        chains = _enumerate_chains(endpoints, max_depth=3)
        # 3 single-hop + 1 two-hop (A-R1-B-R2-C)
        single = [c for c in chains if len(c.hops) == 1]
        two = [c for c in chains if len(c.hops) == 2]
        assert len(single) == 3
        assert len(two) == 1
        assert two[0].start_label == "A"
        assert two[0].end_label == "C"

    def test_cycle_is_enumerated_once(self) -> None:
        endpoints = frozenset(
            {
                ("Person", "REPORTS_TO", "Person"),
            }
        )
        chains = _enumerate_chains(endpoints, max_depth=3)
        # Same (from, rel, to) adjacent-to-itself is skipped as degenerate.
        assert len(chains) == 1

    def test_deterministic_ordering(self) -> None:
        endpoints = frozenset(
            {
                ("Z", "R", "A"),
                ("A", "R", "B"),
                ("B", "R", "Z"),
            }
        )
        chains_a = _enumerate_chains(endpoints, max_depth=3)
        chains_b = _enumerate_chains(endpoints, max_depth=3)
        assert chains_a == chains_b

    def test_hub_and_spoke_frontier_is_capped(self) -> None:
        """A star schema with many rel_types must not blow past the cap.

        At depth 5 on a hub with N self-looping rel types, an uncapped
        BFS enumerates ~N^5 chains. The cap bounds total chains so the
        schema-context build cost stays constant.
        """
        # 30 rel types each pointing from Hub back to Hub via a distinct
        # end label, so the BFS keeps branching without the degenerate-
        # adjacency cycle-prevention short-circuiting every step.
        endpoints = frozenset(
            {("Hub", f"REL_{i:02d}", f"Spoke_{i:02d}") for i in range(30)}
            | {(f"Spoke_{i:02d}", f"BACK_{i:02d}", "Hub") for i in range(30)}
        )
        chains = _enumerate_chains(endpoints, max_depth=5)
        from retrieval_agent.tools.definitions.graph.graph_search import (
            _MAX_TOTAL_CHAINS,
        )

        assert len(chains) <= _MAX_TOTAL_CHAINS


class TestFormatChain:
    """`_format_chain` renders chains with correct arrows + labels."""

    def test_single_hop(self) -> None:
        chain = Chain.from_hops(
            start_label="Person",
            end_label="Company",
            hops=(HopPattern("WORKS_AT", "forward", 1, 1, False),),
            labels=("Person", "Company"),
        )
        assert _format_chain(chain) == "(Person)-[:WORKS_AT]->(Company)"

    def test_two_hop_chain(self) -> None:
        chain = Chain.from_hops(
            start_label="Person",
            end_label="Company",
            hops=(
                HopPattern("REPORTS_TO", "forward", 1, 1, False),
                HopPattern("WORKS_AT", "forward", 1, 1, False),
            ),
            labels=("Person", "Person", "Company"),
        )
        assert _format_chain(chain) == ("(Person)-[:REPORTS_TO]->(Person)-[:WORKS_AT]->(Company)")


class TestSchemaContextChainBlock:
    """Connectable Chains section surfaces in rendered schema."""

    def test_chains_section_present_when_chains_exist(self) -> None:
        index = _multihop_index()
        rendered = _build_schema_context(_MULTIHOP_FIXTURE_SCHEMA, chains=index.chains)
        assert "Connectable Chains (depth <=" in rendered
        assert "(Person)-[:WORKS_AT]->(Company)" in rendered

    def test_chains_section_absent_when_no_chains(self) -> None:
        rendered = _build_schema_context({"node_labels": [], "relationship_types": []})
        assert "Connectable Chains" not in rendered


class TestFewShotMultiHop:
    """Multi-hop few-shot example appended when chains span >= 2 hops."""

    def test_no_multi_hop_example_for_single_hop_only_schema(self) -> None:
        index = _build_schema_index(
            {
                "node_labels": [
                    {"label": "Person", "properties": [{"name": "name"}]},
                ],
                "relationship_types": [
                    {"type": "KNOWS", "from_label": "Person", "to_label": "Person"},
                ],
            }
        )
        # KNOWS: Person → Person: degenerate adjacency filter means no two-hop chain.
        example = _build_few_shot_examples(
            {
                "node_labels": [
                    {"label": "Person", "properties": [{"name": "name"}]},
                ],
                "relationship_types": [
                    {"type": "KNOWS", "from_label": "Person", "to_label": "Person"},
                ],
            },
            chains=index.chains,
        )
        # No Multi-hop header should appear.
        assert "Multi-hop" not in example

    def test_multi_hop_example_present_when_valid_chain_exists(self) -> None:
        schema = {
            "node_labels": [
                {"label": "Person", "properties": [{"name": "name"}]},
                {"label": "Company", "properties": [{"name": "name"}]},
                {"label": "Project", "properties": [{"name": "title"}]},
            ],
            "relationship_types": [
                {"type": "WORKS_AT", "from_label": "Person", "to_label": "Company"},
                {"type": "HAS_PROJECT", "from_label": "Company", "to_label": "Project"},
            ],
        }
        index = _build_schema_index(schema)
        example = _build_few_shot_examples(schema, chains=index.chains)
        assert "Multi-hop" in example


class TestChainReferenceValidation:
    """Planner-declared chains are validated against schema chains."""

    def test_valid_chain_accepted(self) -> None:
        index = _multihop_index()
        ref = SchemaReference(
            label="Person",
            chain=[("Person", "WORKS_AT", "Company")],
        )
        assert _validate_references_against_schema([ref], index) == []

    def test_invalid_chain_rejected(self) -> None:
        index = _multihop_index()
        ref = SchemaReference(
            label="Person",
            chain=[("Person", "WORKS_AT", "Person")],  # not declared
        )
        errors = _validate_references_against_schema([ref], index)
        assert errors
        assert any("not a connectable chain" in msg for msg in errors)


class TestExtractExecutedHopMetrics:
    """Hop-count extraction for the envelope."""

    def test_single_hop_returns_one(self) -> None:
        assert _extract_executed_hop_metrics(
            "MATCH (p:Person)-[:WORKS_AT]->(c:Company) RETURN p", cap=5
        ) == (1, False)

    def test_variable_length_uses_max(self) -> None:
        count, varlen = _extract_executed_hop_metrics(
            "MATCH (p:Person)-[:REPORTS_TO*1..3]->(m:Person) RETURN m", cap=5
        )
        assert count == 3
        assert varlen is True

    def test_empty_cypher_returns_one(self) -> None:
        assert _extract_executed_hop_metrics("", cap=5) == (1, False)

    def test_non_relationship_cypher_defaults_to_one(self) -> None:
        assert _extract_executed_hop_metrics("MATCH (p:Person) RETURN count(p)", cap=5) == (
            1,
            False,
        )

    def test_return_length_pattern_is_ignored(self) -> None:
        # The canonical live-trace case: the same ``*1..5`` pattern shows up
        # twice — once in ``MATCH`` and once inside ``length()`` in the
        # projection. We must count it once (5), not sum it (10).
        cypher = (
            "MATCH (ceo:Employee {fullName: 'Anders Gratte'})"
            "<-[:REPORTS_TO*1..5]-(report:Employee) "
            "RETURN report.fullName AS name, "
            "length((report)-[:REPORTS_TO*1..5]->(ceo)) AS depth"
        )
        count, varlen = _extract_executed_hop_metrics(cypher, cap=5)
        assert count == 5
        assert varlen is True

    def test_where_predicate_pattern_is_ignored(self) -> None:
        cypher = (
            "MATCH (p:Person)-[:WORKS_AT]->(c:Company) "
            "WHERE exists((p)-[:REPORTS_TO*1..5]->()) "
            "RETURN c"
        )
        count, varlen = _extract_executed_hop_metrics(cypher, cap=5)
        assert count == 1
        assert varlen is False

    def test_fixed_multi_hop_chain_sums_within_clause(self) -> None:
        cypher = "MATCH (a:Person)-[:REPORTS_TO]->(b:Person)-[:WORKS_AT]->(c:Company) RETURN c"
        count, varlen = _extract_executed_hop_metrics(cypher, cap=5)
        assert count == 2
        assert varlen is False

    def test_multiple_match_clauses_take_max(self) -> None:
        cypher = (
            "MATCH (a:Person)-[:WORKS_AT]->(c:Company) "
            "OPTIONAL MATCH (a)-[:REPORTS_TO*1..3]->(b:Person) "
            "RETURN a, c, b"
        )
        count, varlen = _extract_executed_hop_metrics(cypher, cap=5)
        assert count == 3
        assert varlen is True


class TestDetectTruncation:
    """Envelope truncation detection rule."""

    def test_no_signals_returns_false(self) -> None:
        flag, reason = _detect_truncation(
            None, rows=[], requested_limit=10, executed_cypher="MATCH (n) RETURN n"
        )
        assert (flag, reason) == (False, None)

    def test_akb_warning_takes_precedence(self) -> None:
        payload = {
            "warnings": ["partial_result: clipped at 100 rows"],
            "metadata": {"more_available": True},
        }
        flag, reason = _detect_truncation(
            payload,
            rows=[object()] * 100,
            requested_limit=100,
            executed_cypher="MATCH (n) RETURN n LIMIT $limit",
        )
        assert flag is True
        assert reason == "akb_warning"

    def test_metadata_more_available_sets_row_limit(self) -> None:
        payload = {"metadata": {"more_available": True}}
        flag, reason = _detect_truncation(
            payload,
            rows=[object()] * 10,
            requested_limit=10,
            executed_cypher="MATCH (n) RETURN n",
        )
        assert flag is True
        assert reason == "row_limit"

    def test_unrelated_warning_does_not_trip(self) -> None:
        payload = {"warnings": ["index_hint: consider adding an index"]}
        flag, reason = _detect_truncation(
            payload,
            rows=[object()] * 5,
            requested_limit=10,
            executed_cypher="MATCH (n) RETURN n LIMIT 10",
        )
        assert (flag, reason) == (False, None)

    def test_rows_equal_limit_without_explicit_cypher_limit(self) -> None:
        # No explicit ``LIMIT`` on the Cypher means the row count was
        # decided by the query shape (targeted lookup / aggregation), not
        # by truncation. Without AKB metadata flagging partial results,
        # the envelope stays quiet.
        flag, reason = _detect_truncation(
            None,
            rows=[object()] * 100,
            requested_limit=100,
            executed_cypher="MATCH (e:Employee) RETURN e.name ORDER BY e.name",
        )
        assert (flag, reason) == (False, None)

    def test_rows_equal_limit_with_explicit_limit(self) -> None:
        # Explicit ``LIMIT`` + no aggregation = classic top-N recall
        # request; returning exactly N rows is the textbook truncation
        # shape.
        flag, reason = _detect_truncation(
            None,
            rows=[object()] * 50,
            requested_limit=50,
            executed_cypher="MATCH (n) RETURN n ORDER BY n.name LIMIT 50",
        )
        assert (flag, reason) == (True, "row_limit")

    def test_rows_equal_limit_with_aggregation_is_not_truncation(self) -> None:
        # ``count(*)`` + ``LIMIT 1`` returning one row is an exact
        # cardinality answer, not a clipped recall.
        flag, reason = _detect_truncation(
            None,
            rows=[object()],
            requested_limit=1,
            executed_cypher="MATCH (n:Person) RETURN count(n) AS total LIMIT 1",
        )
        assert (flag, reason) == (False, None)

    def test_rows_equal_limit_with_exists_subquery_is_not_truncation(self) -> None:
        flag, reason = _detect_truncation(
            None,
            rows=[object()],
            requested_limit=1,
            executed_cypher=(
                "MATCH (n:Person) WHERE EXISTS { MATCH (n)-[:WORKS_AT]->(c:Company) } "
                "RETURN n LIMIT 1"
            ),
        )
        assert (flag, reason) == (False, None)

    def test_rows_below_limit_returns_false(self) -> None:
        flag, reason = _detect_truncation(
            None,
            rows=[object()] * 7,
            requested_limit=10,
            executed_cypher="MATCH (n) RETURN n LIMIT 10",
        )
        assert (flag, reason) == (False, None)


class TestFormatResultsFuzzyNote:
    """``_format_results`` prepends the fuzzy-match note only when flagged."""

    def _rows(self) -> list[RetrievalResult]:
        return [
            RetrievalResult(
                id="Employee:42",
                score=1.0,
                content="Lars Bloch — Group CFO",
                source="graph_search",
            )
        ]

    def test_no_note_when_flag_false(self) -> None:
        out = _format_results(
            self._rows(),
            mode="nl_to_cypher",
            labels=["Employee"],
            rel_types=["REPORTS_TO"],
        )
        assert _FUZZY_MATCH_NOTE not in out
        assert out.startswith("Graph mode: nl_to_cypher")

    def test_note_prepended_when_flag_true(self) -> None:
        out = _format_results(
            self._rows(),
            mode="nl_to_cypher",
            labels=["Employee"],
            rel_types=["REPORTS_TO"],
            fuzzy_matched=True,
        )
        assert out.startswith(_FUZZY_MATCH_NOTE)
        # Body (mode / schema snapshot / rows) must still render.
        assert "Graph mode: nl_to_cypher" in out
        assert "Lars Bloch" in out

    def test_empty_results_ignore_flag(self) -> None:
        # When the probe also yielded nothing, the short-circuit message
        # stays unchanged — the flag is only informational.
        out = _format_results(
            [],
            mode="nl_to_cypher",
            labels=["Employee"],
            rel_types=["REPORTS_TO"],
            fuzzy_matched=True,
        )
        assert out == "No graph results found."


class TestCompareBenchmarkGates:
    """`scripts/compare_benchmark.py` gate arithmetic."""

    def _metrics(
        self,
        n: int,
        *,
        grounded_rate: float,
        repair_rate: float,
        p50_ms: float,
    ) -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        grounded_count = int(round(n * grounded_rate))
        repair_count = int(round(n * repair_rate))
        for i in range(n):
            out.append(
                {
                    "question": f"q{i}",
                    "grounded_answer": i < grounded_count,
                    "hit_repair_loop": i < repair_count,
                    "latency_ms": p50_ms,
                    "hop_count_max": 1,
                    "used_variable_length": False,
                    "truncated": False,
                    "error": None,
                }
            )
        return out

    def test_passing_run_exits_zero(self, tmp_path: Path) -> None:
        import subprocess
        import sys

        baseline = tmp_path / "baseline.json"
        after = tmp_path / "after.json"
        baseline.write_text(
            json.dumps(self._metrics(20, grounded_rate=0.4, repair_rate=0.6, p50_ms=1000))
        )
        after.write_text(
            json.dumps(self._metrics(20, grounded_rate=0.8, repair_rate=0.2, p50_ms=700))
        )
        result = subprocess.run(
            [sys.executable, "scripts/compare_benchmark.py", str(baseline), str(after)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def test_failing_run_exits_nonzero(self, tmp_path: Path) -> None:
        import subprocess
        import sys

        baseline = tmp_path / "baseline.json"
        after = tmp_path / "after.json"
        baseline.write_text(
            json.dumps(self._metrics(20, grounded_rate=0.5, repair_rate=0.5, p50_ms=1000))
        )
        after.write_text(
            json.dumps(self._metrics(20, grounded_rate=0.55, repair_rate=0.5, p50_ms=1000))
        )
        result = subprocess.run(
            [sys.executable, "scripts/compare_benchmark.py", str(baseline), str(after)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0


class TestGraphSearchEmptySchemaGuard:
    """NL->Cypher must refuse to call the planner with an empty schema.

    An empty ``_SchemaIndex`` means LRA never loaded the live schema —
    usually because of a proxy/auth mis-config (see the
    ``schema_metadata`` proxy-group rename). Without the guard the
    planner emits the string
    ``RETURN 'No schema provided. Cannot generate meaningful queries.'``
    which the executor happily ships as one row, the agent treats as a
    successful lookup, and neither the repair path nor the fuzzy probe
    ever runs.
    """

    @pytest.mark.asyncio
    async def test_short_circuits_when_store_graph_is_empty(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search._generate_cypher_candidates",
                new=AsyncMock(),
            ) as mock_generate,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = []
            mock_store.get_graph_rel_types.return_value = []
            mock_store.get_static_graph.return_value = {}

            result = await tool.ainvoke(
                {"query": "how would business be affected when Lars Bloch has left the company?"}
            )

        assert "temporarily unavailable" in result
        assert "schema has not been loaded" in result
        assert mock_generate.await_count == 0
        assert mock_cypher.await_count == 0

    @pytest.mark.asyncio
    async def test_short_circuit_skipped_when_cypher_mode(self) -> None:
        # Direct Cypher mode is caller-supplied and the schema is empty,
        # so validation is skipped and the query runs as-is. Uses
        # ``tool.coroutine`` because ``cypher_query`` is no longer on the
        # LLM-facing args_schema — it remains on the ops/test surface.
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(
                    return_value=Success(
                        [
                            RetrievalResult(
                                id="n1",
                                content="n",
                                score=1.0,
                                source="neo4j",
                                metadata={},
                            )
                        ]
                    )
                ),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = []
            mock_store.get_graph_rel_types.return_value = []
            mock_store.get_static_graph.return_value = {}

            assert tool.coroutine is not None
            result = await tool.coroutine(cypher_query="MATCH (n) RETURN n LIMIT 1")

        assert "temporarily unavailable" not in result
        assert mock_cypher.await_count == 1


class TestCypherModeSchemaValidation:
    """Strict schema validation for direct-Cypher (ops/back-door) mode.

    The back door stays open for operators, but every raw Cypher now
    runs through the schema validator. Without the LLM repair loop a
    silent 0-row miss (like ``{name: 'X'}`` on ``Employee``) propagates
    to the caller as "no results found" — so we reject up front.
    """

    def _populate_store(self, mock_get_store) -> None:
        mock_store = mock_get_store.return_value
        mock_store.is_initialized = True
        mock_store.get_graph_labels.return_value = ["Employee", "Department"]
        mock_store.get_graph_rel_types.return_value = ["REPORTS_TO", "WORKS_IN"]
        mock_store.get_static_graph.return_value = _SAMPLE_SCHEMA

    @pytest.mark.asyncio
    async def test_rejects_inline_map_with_unknown_property(self) -> None:
        # The Lars Bloch bug end-to-end: raw Cypher with ``{name:}`` on
        # a label whose name-property is ``fullName`` must never reach
        # neo4j_cypher_search.
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(),
            ) as mock_cypher,
        ):
            self._populate_store(mock_get_store)
            assert tool.coroutine is not None
            result = await tool.coroutine(
                cypher_query=(
                    "MATCH (e:Employee {name: 'Lars Bloch'})-[:REPORTS_TO]->(m:Employee) RETURN m"
                ),
            )

        assert "rejected the Cypher query" in result
        assert "'name'" in result
        assert "Employee" in result
        assert "fullName" in result
        assert mock_cypher.await_count == 0

    @pytest.mark.asyncio
    async def test_rejects_unknown_relationship_type(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(),
            ) as mock_cypher,
        ):
            self._populate_store(mock_get_store)
            assert tool.coroutine is not None
            result = await tool.coroutine(
                cypher_query=("MATCH (e:Employee)-[:MANAGES]->(d:Department) RETURN e"),
            )

        assert "rejected the Cypher query" in result
        assert "MANAGES" in result
        assert mock_cypher.await_count == 0

    @pytest.mark.asyncio
    async def test_clean_cypher_passes_through_to_neo4j(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )

        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(
                    return_value=Success(
                        [
                            RetrievalResult(
                                id="e1",
                                content="Lars Bloch",
                                score=1.0,
                                source="neo4j",
                                metadata={},
                            )
                        ]
                    )
                ),
            ) as mock_cypher,
        ):
            self._populate_store(mock_get_store)
            assert tool.coroutine is not None
            result = await tool.coroutine(
                cypher_query=("MATCH (e:Employee {fullName: 'Lars Bloch'}) RETURN e"),
            )

        assert "rejected the Cypher query" not in result
        assert mock_cypher.await_count == 1


class TestLLMFacingSchemaSurface:
    """The AG-UI / LLM tool descriptor must not advertise the cypher back-door.

    Exposing ``cypher_query`` on the LLM-facing schema invites the
    planner to hand-roll queries that bypass the NL→Cypher validator
    (the original sin behind the Lars Bloch silent 0-row miss). The
    agent-facing surface stays NL-only; raw Cypher lives on
    ``tool.coroutine`` for ops use.
    """

    def test_llm_args_schema_omits_cypher_query(self) -> None:
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )
        args_schema = tool.args_schema
        assert isinstance(args_schema, type)
        assert issubclass(args_schema, BaseModel)
        schema = args_schema.model_json_schema()
        properties = schema.get("properties", {})
        assert "query" in properties
        assert "limit" in properties
        assert "cypher_query" not in properties

    @pytest.mark.asyncio
    async def test_ainvoke_rejects_cypher_query_kwarg(self) -> None:
        # Belt-and-braces: even if a caller tries to smuggle cypher_query
        # through the validated ``ainvoke`` surface, pydantic drops it
        # (extra fields are ignored by default) so the coroutine sees an
        # empty string and treats the call as an empty NL question.
        tool = create_graph_search_tool(
            base_url="http://akb:8000",
            description="Graph tool",
            tool_name="emagine_graph_search",
        )
        with (
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.get_metadata_store",
            ) as mock_get_store,
            patch(
                "retrieval_agent.tools.definitions.graph.graph_search.neo4j_cypher_search",
                new=AsyncMock(),
            ) as mock_cypher,
        ):
            mock_store = mock_get_store.return_value
            mock_store.is_initialized = True
            mock_store.get_graph_labels.return_value = ["Employee"]
            mock_store.get_graph_rel_types.return_value = ["REPORTS_TO"]
            mock_store.get_static_graph.return_value = _SAMPLE_SCHEMA

            result = await tool.ainvoke(
                {
                    "cypher_query": "MATCH (e:Employee {name: 'X'}) RETURN e",
                    "query": "",
                }
            )

        # No neo4j call, no rejection message — the cypher_query was
        # silently ignored and the empty NL query produced the usual
        # "please provide a question" hint.
        assert mock_cypher.await_count == 0
        assert "rejected the Cypher query" not in result
