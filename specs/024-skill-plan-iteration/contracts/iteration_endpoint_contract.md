# Contract: Iteration endpoint (`POST /api/v1/skills/edit`)

Spec 024. Defines the surface and pipeline for refinement of a previously-generated plan.

---

## Endpoint

```text
POST /api/v1/skills/edit
```

### Request body

```json
{
  "prior_plan_id": "uuid",
  "change_request": "change slide 2 title to 'Q3 Highlights'",
  "thread_id": "uuid",
  "skill_id": "powerpoint-deck",
  "user_context": {
    "user_id": "uuid",
    "department": "string"
  }
}
```

| Field | Type | Required | Notes |
|---|---|---|---|
| `prior_plan_id` | str (UUID) | yes | Must reference an existing plan in the same thread + skill. |
| `change_request` | str | yes | Natural-language change description. ≤ 1000 chars. |
| `thread_id` | str | yes | Conversation thread. Used for authz + cross-session memory. |
| `skill_id` | str | yes | Must match the prior plan's skill. |
| `user_context` | object | yes | Same shape as `/execute_lra`. |

### Response

Same shape as `/execute_lra` ArtifactResponse on success:

```json
{
  "status": "success",
  "artifact": { "...": "..." },
  "plan_id": "new-uuid",
  "plan_summary": {
    "title": "Q3 Sales Review (revised)",
    "slide_count": 10,
    "summary_bullets": ["...", "..."]
  },
  "plan_url": "https://thinky-actions.../api/v1/skill-plans/new-uuid",
  "latency_ms": {
    "load_prior": 50,
    "patch": 800,
    "validate": 5,
    "render": 3000,
    "persist": 80
  }
}
```

### Error responses

| HTTP | Code | Cause | User-facing guidance |
|---|---|---|---|
| 404 | `prior_plan_not_found` | `prior_plan_id` doesn't exist or doesn't belong to thread | "The original deck couldn't be located. Generate a new one." |
| 422 | `low_confidence_patch` | Patcher confidence below floor | "Your change is too vague to apply automatically. Please be more specific or generate a new deck." |
| 422 | `patch_validation_failed` | Patched plan failed schema validation, retry exhausted | "Your change would produce an invalid deck (e.g., too many slides). Adjust your request." |
| 422 | `schema_version_incompatible` | Prior plan's schema is forward-incompatible with current | "The original deck was created on an older system. Please regenerate." |
| 422 | `unsupported_patch_op` | Patcher emitted an op outside v1's supported subset | (logged; user sees same as `patch_validation_failed`) |
| 500 | `render_failure` | Patched plan validates but renderer throws | "We couldn't generate the updated deck. Try a slightly different change or regenerate." |
| 504 | `budget_exceeded` | Hit the upstream 240 s ceiling | (existing handling) |

---

## Pipeline

```text
1. Load prior PlanEnvelope from GCS by prior_plan_id.
   → 404 prior_plan_not_found if missing or not in thread.

2. Compare prior.schema_version vs current schema_version.
   → 422 schema_version_incompatible on major-version mismatch.
   → forward-compatible mismatch: auto-upgrade in memory, proceed.

3. Compare prior.template_library_version vs current template_library_version.
   → on mismatch: include a `template_version_drift` flag in the response so
     FE can surface the user choice. Render proceeds with the CURRENT template
     by default; passing `?preserve_template_version=true` renders with the
     prior version (P3, optional in v1).

4. patcher.patch(prior_plan, change_request) → PatchEnvelope.
   → 422 low_confidence_patch if envelope.confidence < confidence_floor.
   → 422 patch_validation_failed if all retries exhausted.

5. Apply ops via jsonpatch.apply_patch(prior_plan, envelope.operations).
   → on jsonpatch error: 422 patch_validation_failed.

6. Re-validate the patched plan against the same Pydantic models that
   gated the original.
   → on ValidationError: retry the patcher once with the validation error
     appended to the user message.
   → on second ValidationError: 422 patch_validation_failed.

7. Render the patched plan via render_dispatch.
   → on render error: 500 render_failure.

8. Persist new PlanEnvelope:
   - plan_id = new UUID
   - parent_plan_id = prior.plan_id
   - originating_change_request = change_request
   - all other fields populated from the new plan + render

9. Update LRA's cross-session hot record:
   - latest_plan_id = new plan_id
   - summary = new plan summary
   - updated_at = now

10. Return ArtifactResponse with plan_id and plan_url pointing at the new plan.
```

---

## Patcher LLM call

### System message

```text
You are revising a structured plan based on a user's change request. Output
ONLY a JSON Patch envelope conforming to the PatchEnvelope schema.

Rules:
- Use only `add`, `remove`, and `replace` ops. No `move`, `copy`, `test`.
- Each op's `path` must be a valid JSON Pointer into the prior plan.
- Set `confidence` based on how clearly the change request maps to specific
  ops. Reject ambiguity in your own output rather than guessing — set
  confidence < 0.5 if you're inventing structure.

Prior plan:
{prior_plan_json}
```

### User message

```text
{change_request}
```

### Response format

```python
response_format = {
    "type": "json_schema",
    "json_schema": {
        "name": "PatchEnvelope",
        "strict": True,
        "schema": PatchEnvelope.model_json_schema(),
    },
}
```

### Token budget

- Input: ~5 K (system + prior plan JSON + change request).
- Output: ~500 (PatchEnvelope with a small ops list and rationale).
- Sub-second wall clock at Sonnet 4.6 throughput.

---

## Confidence floor

### Default

`PlanningSettings.patcher_confidence_floor = 0.5`

### Calibration

Operator-tunable. Calibration plan (post-launch):

1. Run dev-cluster shadow for 2 weeks logging both the patcher's `confidence` and downstream user-correction rate (proxied by: did the user immediately re-iterate or regenerate?).
2. Plot user-correction rate against confidence buckets (0.0-0.2, 0.2-0.4, ..., 0.8-1.0).
3. Set the floor at the inflection point where user-correction rate drops below an acceptable threshold (e.g., < 20 %).
4. Re-tune quarterly.

### Log shape

```python
logger.info(
    "patcher_confidence_check",
    confidence=envelope.confidence,
    floor=floor,
    accepted=envelope.confidence >= floor,
    skill_id=skill_id,
    plan_id=prior.plan_id,
    correlation_id=correlation_id,
)
```

---

## Test surface

### Unit

- Patcher returns valid JSON Patch ops on golden change-request fixtures.
- Patcher confidence below floor → 422 `low_confidence_patch`.
- Patcher emits invalid op (`move`) → 422 `unsupported_patch_op`.
- Apply ops produces a plan that fails schema (e.g., adds a 31st slide) → patcher retried once with error; on second failure → 422 `patch_validation_failed`.
- Schema-version major mismatch → 422 `schema_version_incompatible`.
- Prior plan in different thread → 404 `prior_plan_not_found`.

### Integration

- Full iteration flow on each skill's golden fixtures: original plan + change request → expected new plan + expected new artifact bytes.
- Multi-iteration chain: v1 → v1.1 → v1.2 → v1.3, verify revision tree shape and rewind to v1.

### Latency

- p50 ≤ 8 s for powerpoint-deck, ≤ 10 s for HTML skills, on a 30-fixture iteration set.
- Logged separately: `patch_latency_ms`, `validate_latency_ms`, `render_latency_ms`.
