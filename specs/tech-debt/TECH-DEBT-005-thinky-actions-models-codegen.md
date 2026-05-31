# TECH-DEBT-005: Thinky Actions mirror models should be OpenAPI-codegen'd, not hand-written

**Created:** 2026-04-24
**Severity:** Medium (drift-risk)
**Component:** `src/retrieval_agent/core/thinky_actions_models.py`
**Reporter:** Cross-repo review of PR 22029 (fix(lra): accept multi-file artifact shape)

## Problem

LRA mirrors four Pydantic models from thinky-actions' `api/models.py` (`ArtifactFile`,
`ArtifactResponse`, `ActionResult`, `SkillDescriptor`). Today these are **hand-written**
on the LRA side — the module docstring acknowledges this:

> *"Hand-written (rather than codegen'd via `datamodel-code-generator`) because the
> catalog surface is tiny — three models — and the structural stability is part of the
> locked contract with the Thinky Actions team. If the schema grows, flip to codegen;
> for today, this costs ~60 lines and zero new dependencies."*

Both premises in that docstring are now false:

1. **The schema has grown.** `ArtifactFile` is new; `ArtifactResponse` went from
   4 → 11 fields (`primary_name`, `primary_path`, `primary_url`, `zip_url`, `files`,
   `folder` added; every legacy alias now nullable).
2. **Structural stability is not holding.** The drift caused a production incident
   on 2026-04-24 (correlation `abb8c2b0-d1b3-41ba-b790-8fa007ad4dd5`) — multi-file
   skill runs returned `path=None`, LRA's `ActionResult.model_validate()` rejected
   the response, user saw "network error" on a successful skill execution.

PR 22029 patched the drift (nullable aliases, new fields, `_pick_artifact_url`
helper) and added an opt-in `/openapi.json` contract test. That test catches
*future* drift at CI time, which is ~60% of the robustness codegen would provide.
The remaining 40% — eliminating drift at the source — is what this ticket is for.

## Current State

- Models hand-edited in PR 22029 to match upstream's AI-565 reshape.
- `tests/integration/test_thinky_actions_contract.py` fetches live `/openapi.json`
  and fails on missing-field drift. Opt-in via `THINKY_ACTIONS_OPENAPI_URL`.
- `ConfigDict(extra="ignore")` means *new* optional fields upstream don't break
  parsing — only required-field additions or type tightening surface as bugs.

## Escalation path (Option B from the PR 22029 review)

1. Add `datamodel-code-generator` as a dev dep.
2. Commit a snapshot of thinky-actions' `/openapi.json` under
   `tests/fixtures/thinky_actions_openapi.json`. Update via an explicit
   `make regen-thinky-models` step; never silently regenerate.
3. Codegen script `scripts/regen_thinky_actions_models.py` reads the snapshot and
   writes `thinky_actions_models.py`. Preserves `extra="ignore"` via codegen config.
4. CI job: fetch live `/openapi.json` from dev thinky-actions and diff against the
   snapshot. Fail the build when upstream has drifted from the committed snapshot —
   a paired PR (snapshot + regenerated models + any factory-side reads) is required
   before the LRA build can pass again.
5. Remove the hand-written model file; imports stay the same.

## Alternative considered (Option A — not chosen)

**Shared package**: thinky-actions publishes its models as a pip / monorepo package,
LRA imports directly. Strictly more robust (drift becomes *impossible*), but requires
release infra + versioning discipline on thinky-actions, coordinated across two
repos. Deferred until thinky-actions is ready to maintain a published package.

## Acceptance

- `thinky_actions_models.py` is fully generated (no hand edits).
- `make regen-thinky-models` regenerates from the committed snapshot.
- CI fails when live upstream drifts from the snapshot.
- `factory.py`'s `_pick_artifact_url` and serialiser still pass all PR 22029
  regression tests after regen.
- No runtime dependency added (codegen is dev-only).

## Links

- PR 22029: https://dev.azure.com/pdc-sourcing/ignition-framework/_git/langgraph-retrieval-agents/pullrequest/22029
- Production trace correlation: `abb8c2b0-d1b3-41ba-b790-8fa007ad4dd5`
- Upstream model: `thinky-actions/src/thinky_actions/api/models.py`
