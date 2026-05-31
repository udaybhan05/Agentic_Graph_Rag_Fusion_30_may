# BUG-001: Bash-Style Env Var Substitution in infra.yaml Breaks Local/Test Runs

**Severity**: Medium (masked in production, breaks local dev & CI tests)
**Status**: Open
**Filed**: 2026-04-13
**Introduced In**: Commit `2f2cb04` — `fix(analytics): auto-create conversation_metadata table on startup` (2026-04-07)
**Affected File**: `configs/infra.yaml` (lines 18, 25)
**Branch for Fix**: TBD (create from `main`)

---

## Summary

`configs/infra.yaml` uses bash-style environment variable substitution syntax
(`${VAR:default}`) which `pydantic-settings`' `YamlConfigSettingsSource` does
**not** support. The YAML is loaded via `yaml.safe_load()` which treats these
as literal strings, causing a Pydantic `ValidationError` when no real
environment variable overrides the value.

The bug is **masked in production** because Docker Compose and K8s deployments
always set the `CHECKPOINTER__BACKEND` env var, which takes higher priority
than YAML in the config source chain. It **surfaces** when running locally
without those env vars set (bare `uv run`, unit tests, CI acceptance gates).

---

## Root Cause

### What the code does

`configs/infra.yaml`:
```yaml
checkpointer:
  backend: "${CHECKPOINTER__BACKEND:memory}"       # line 18
  postgres_url: "${CHECKPOINTER__POSTGRES_URL:}"    # line 25
```

### Why it fails

1. **`YamlConfigSettingsSource._read_file()`** (pydantic-settings 2.12.0) does
   a plain `yaml.safe_load()` with **zero** interpolation/substitution logic.
   Source location: `.venv/lib/python3.13/site-packages/pydantic_settings/sources/providers/yaml.py`, lines 66-69:
   ```python
   def _read_file(self, file_path: Path) -> dict[str, Any]:
       import_yaml()
       with open(file_path, encoding=self.yaml_file_encoding) as yaml_file:
           return yaml.safe_load(yaml_file) or {}
   ```

2. **`yaml.safe_load()`** treats `"${CHECKPOINTER__BACKEND:memory}"` as the
   **literal string** `${CHECKPOINTER__BACKEND:memory}`.

3. **`CheckpointerConfig.backend`** is typed as `Literal["memory", "sqlite", "postgres"]`.
   The literal `${CHECKPOINTER__BACKEND:memory}` is not one of those three
   values → **Pydantic rejects it**.

### Why it doesn't fail in production

Config source priority in `Settings.settings_customise_sources()` (config.py line 573):
```
env_settings > dotenv_settings > YamlConfigSettingsSource > init_settings
```

In Docker Compose (`docker-compose.yml`), the env var is always set:
```yaml
CHECKPOINTER__BACKEND: "${CHECKPOINTER__BACKEND:-postgres}"
CHECKPOINTER__POSTGRES_URL: "${CHECKPOINTER__POSTGRES_URL:-postgresql://...}"
```

So Pydantic picks up the real env var (priority 1) and never evaluates the
broken YAML value (priority 3).

---

## Reproduction

### Minimal reproduction
```bash
cd langgraph-retrieval-agents
unset CHECKPOINTER__BACKEND CHECKPOINTER__POSTGRES_URL

uv run python -c "
from retrieval_agent.core.config import get_settings, clear_settings_cache
clear_settings_cache()
s = get_settings()
print(s.checkpointer.backend)
"
```

**Expected**: Prints `memory`
**Actual**: `pydantic.ValidationError: 1 validation error for CheckpointerConfig → backend`
`Input should be 'memory', 'sqlite' or 'postgres' [type=literal_error]`

### Proof that yaml.safe_load does not interpolate
```python
import yaml
raw = yaml.safe_load('backend: "${CHECKPOINTER__BACKEND:memory}"')
print(raw)
# {'backend': '${CHECKPOINTER__BACKEND:memory}'}  ← literal string, not "memory"
```

### Proof that Pydantic Literal rejects it
```python
from pydantic import BaseModel
from typing import Literal

class C(BaseModel):
    backend: Literal["memory", "sqlite", "postgres"] = "memory"

C(backend="${CHECKPOINTER__BACKEND:memory}")  # ← ValidationError
```

---

## Impact

| Scenario | Broken? | Why |
|---|---|---|
| Docker Compose (dev/prod) | No | `CHECKPOINTER__BACKEND` always set as env var |
| K8s deployment | No | Env vars injected via ConfigMap/Secret |
| Local dev (`uv run`) without env vars | **Yes** | No env var → YAML literal string → ValidationError |
| CI unit tests (`pytest`) | **Yes** | No env var → same failure |
| CI acceptance gates (`.ci/deploy.yml`) | **Yes** | No env var → same failure |

---

## Fix

### Recommended approach

Replace bash-style `${VAR:default}` with plain default values in YAML. Env var
overrides already work natively via Pydantic's `env_nested_delimiter="__"`
mechanism — no custom syntax needed.

**Before** (broken):
```yaml
checkpointer:
  backend: "${CHECKPOINTER__BACKEND:memory}"
  postgres_url: "${CHECKPOINTER__POSTGRES_URL:}"
```

**After** (correct):
```yaml
checkpointer:
  backend: "memory"
  postgres_url: ""
```

Overriding via env vars still works exactly the same:
```bash
export CHECKPOINTER__BACKEND=postgres
export CHECKPOINTER__POSTGRES_URL=postgresql://user:pass@host:5432/db
```

Pydantic-settings picks these up via `env_settings` (highest priority) and
overrides the YAML defaults. This is the documented, tested mechanism — see
`config.py` lines 6-11, 524-534.

### Validation that the fix works

```bash
# Without env vars → uses YAML default
$ uv run python -c "..."
backend = 'memory'     # ✅

# With env vars → overrides YAML
$ CHECKPOINTER__BACKEND=postgres CHECKPOINTER__POSTGRES_URL=postgresql://... uv run python -c "..."
backend = 'postgres'   # ✅
```

### Alternative (NOT recommended)

Add a custom YAML loader with env var interpolation. This would require
subclassing `YamlConfigSettingsSource` or pre-processing the YAML. This is
unnecessary complexity since Pydantic-settings already provides env var
override natively.

---

## Scope of Change

Only two lines in one file need to change:

| File | Line | Current | Fix |
|---|---|---|---|
| `configs/infra.yaml` | 18 | `backend: "${CHECKPOINTER__BACKEND:memory}"` | `backend: "memory"` |
| `configs/infra.yaml` | 25 | `postgres_url: "${CHECKPOINTER__POSTGRES_URL:}"` | `postgres_url: ""` |

No other YAML config files in `configs/` use this syntax (verified via grep
across `evaluation.yaml`, `generation.yaml`, `settings.yaml`, `tools.yaml`).

---

## Testing Checklist

- [ ] Run `uv run pytest tests/unit/ -x` without any `CHECKPOINTER__*` env vars
- [ ] Run `uv run python -c "from retrieval_agent.core.config import get_settings; print(get_settings().checkpointer.backend)"` → should print `memory`
- [ ] Set `CHECKPOINTER__BACKEND=postgres` and verify override works
- [ ] CI pipeline passes acceptance gates
- [ ] Docker Compose still works (regression check)

---

## References

- **Commit that introduced the bug**: `2f2cb04` (2026-04-07)
  - Commit message: *"Also wire infra.yaml checkpointer fields through env var substitution so Docker Compose and K8s can override the backend without editing YAML."*
  - The intent was correct (env var override) but the mechanism chosen (bash-style `${VAR:default}` in YAML) is not supported by pydantic-settings.
- **pydantic-settings version**: 2.12.0
- **pydantic-settings YAML source**: `pydantic_settings/sources/providers/yaml.py` — uses `yaml.safe_load()`, no interpolation
- **Config source priority**: `config.py` line 573 — `settings_customise_sources()` → `env_settings > dotenv_settings > YamlConfigSettingsSource > init_settings`
- **Docker Compose masking**: `docker-compose.yml` always sets `CHECKPOINTER__BACKEND` and `CHECKPOINTER__POSTGRES_URL` as env vars
