"""Live contract test against Thinky Actions' ``/openapi.json``.

Opt-in via ``THINKY_ACTIONS_OPENAPI_URL``; skips cleanly when unset.
"""

from __future__ import annotations

import os

import httpx
import pytest
from pydantic import BaseModel

from retrieval_agent.core.thinky_actions_models import (
    ActionResult,
    ArtifactFile,
    ArtifactResponse,
    SkillDescriptor,
)

pytestmark = pytest.mark.skipif(
    not os.environ.get("THINKY_ACTIONS_OPENAPI_URL"),
    reason=(
        "THINKY_ACTIONS_OPENAPI_URL not set — skipping live contract test "
        "(e.g. http://localhost:8100/openapi.json)"
    ),
)


# Upstream component name → LRA mirror class.
_SCHEMA_PAIRS: tuple[tuple[str, type[BaseModel]], ...] = (
    ("ArtifactFile", ArtifactFile),
    ("ArtifactResponse", ArtifactResponse),
    ("ActionResult", ActionResult),
    ("SkillDescriptor", SkillDescriptor),
)


@pytest.fixture(scope="module")
def openapi_doc() -> dict:
    url = os.environ["THINKY_ACTIONS_OPENAPI_URL"]
    with httpx.Client(timeout=10.0) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.json()


def _server_fields_for(openapi_doc: dict, component: str) -> set[str]:
    """Fields the server publishes on ``component``; fails loud when the component is missing."""
    schemas = openapi_doc.get("components", {}).get("schemas", {})
    schema = schemas.get(component)
    assert schema is not None, (
        f"thinky-actions /openapi.json does not expose a ``{component}`` "
        f"component schema — the upstream may have renamed or removed it. "
        f"Available components: {sorted(schemas)}"
    )
    return set(schema.get("properties", {}).keys())


class TestThinkyActionsContract:
    """LRA mirror models must cover every field the server publishes."""

    @pytest.mark.integration
    @pytest.mark.parametrize(
        ("component", "mirror"),
        _SCHEMA_PAIRS,
        ids=[name for name, _ in _SCHEMA_PAIRS],
    )
    def test_mirror_covers_every_server_field(
        self,
        openapi_doc: dict,
        component: str,
        mirror: type[BaseModel],
    ) -> None:
        """Every server-published property must be declared on the mirror."""
        server_fields = _server_fields_for(openapi_doc, component)
        mirror_fields = set(mirror.model_fields.keys())
        missing = server_fields - mirror_fields
        assert not missing, (
            f"LRA's ``{mirror.__name__}`` is missing fields the server "
            f"publishes on ``{component}``: {sorted(missing)}. "
            f"Add them to ``core/thinky_actions_models.py`` — even if "
            f"LRA does not read them today, pydantic needs a declaration "
            f"so the serialisation round-trip round-trips losslessly "
            f"when a caller pre-composes an envelope."
        )

    @pytest.mark.integration
    def test_artifact_response_path_remains_nullable(
        self,
        openapi_doc: dict,
    ) -> None:
        """``path`` must stay nullable so multi-file runs keep round-tripping."""
        schemas = openapi_doc["components"]["schemas"]
        path_spec = schemas["ArtifactResponse"]["properties"]["path"]
        # pydantic v2 nullable shape: either ``type: [string,null]`` or ``anyOf``.
        types = path_spec.get("type")
        any_of = path_spec.get("anyOf", [])
        is_nullable = (isinstance(types, list) and "null" in types) or any(
            t.get("type") == "null" for t in any_of
        )
        assert is_nullable, (
            "Server's ArtifactResponse.path is no longer nullable — "
            "LRA's mirror is still tolerant but the contract has "
            "tightened. Verify multi-file runs still round-trip and "
            "update this guard accordingly."
        )

    @pytest.mark.integration
    def test_artifact_response_exposes_primary_and_zip_urls(
        self,
        openapi_doc: dict,
    ) -> None:
        """``primary_url`` / ``zip_url`` / ``primary_name`` / ``files`` must stay published."""
        props = openapi_doc["components"]["schemas"]["ArtifactResponse"]["properties"]
        for required in ("primary_url", "zip_url", "primary_name", "files"):
            assert required in props, (
                f"Server dropped ``ArtifactResponse.{required}`` — LRA "
                f"now prefers this field over the deprecated aliases. "
                f"Revert the drop upstream or update LRA's picker in "
                f"``tools/definitions/thinky/factory.py::_pick_artifact_url``."
            )
