# TECH-DEBT-004: Internal Routes Have No Network-Level Access Enforcement

**Created:** 2026-03-18
**Severity:** Medium (infrastructure-level)
**Component:** `/api/internal/*`, `/api/glass-box/*` routes
**Reporter:** Code review (Tatiana / Claude revalidation)

## Problem

The module docstring in `conversations.py` says these endpoints are "not exposed
to end-users directly" and the GBBE proxy is the "only authorised caller." However,
there is no middleware or infrastructure-level control that enforces this:

- No mTLS between GBBE and LRA.
- No shared secret header validation (e.g., `X-Proxy-Secret`).
- No IP allowlist visible in the application code.
- No network policy restricting access to the LRA service.

If a network split, misconfigured ingress, or compromised internal service ever
exposes these routes, the proxy-trust contract breaks and all security controls
(authentication, ownership verification, tenant isolation) are bypassed.

## Current State

### What the code does

- `conversations.py`, `export.py`, `feedback.py` all trust that the caller
  is the GBBE proxy.
- `user_id` is now required on list/export/feedback (hardened in this PR),
  but the value comes from the caller — a direct caller can supply any `user_id`.

### What ThinkyProxy does

ThinkyProxy (the sibling proxy service) already implements `X-Proxy-Secret`
header validation for AKB/DOCEX traffic:

```python
# thinky-proxy: src/app/shared/auth/proxy_secret.py
async def validate_proxy_secret(request: Request) -> None:
    secret = request.headers.get("X-Proxy-Secret")
    if secret != settings.proxy_secret:
        raise HTTPException(status_code=403, detail="Invalid proxy secret")
```

LRA's `http_client.py` already supports sending `X-Proxy-Secret` to upstream
services but does not validate it on incoming requests.

## Proposed Fix (Action Required from Platform Team)

### Option A: Shared secret header (simplest)

1. Add `X-Proxy-Secret` validation middleware to LRA's FastAPI app.
2. Configure GBBE to send the secret on all proxy requests.
3. Reject requests without a valid secret with 403.

```python
# LRA: src/retrieval_agent/api/middleware.py
@app.middleware("http")
async def validate_proxy_secret(request: Request, call_next):
    if request.url.path.startswith(("/api/internal/", "/api/glass-box/")):
        secret = request.headers.get("X-Proxy-Secret")
        if secret != settings.proxy_secret:
            return JSONResponse(status_code=403, content={"detail": "Forbidden"})
    return await call_next(request)
```

### Option B: Kubernetes NetworkPolicy

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: lra-ingress-from-gbbe-only
spec:
  podSelector:
    matchLabels:
      app: langgraph-retrieval-agents
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app: glass-box-be
      ports:
        - port: 8001
```

### Option C: mTLS (strongest)

Service mesh (Istio/Linkerd) with mutual TLS between GBBE and LRA.
Strongest guarantee but highest infrastructure complexity.

## Recommendation

**Option A + Option B combined**: Shared secret for application-level defense,
NetworkPolicy for infrastructure-level defense. This matches the defense-in-depth
philosophy already established in the codebase.

## Action Items

- [ ] **Platform team**: Confirm whether NetworkPolicy or equivalent is in place.
- [ ] **Backend team**: Implement `X-Proxy-Secret` middleware on LRA.
- [ ] **Backend team**: Configure GBBE proxy to send the secret header.
- [ ] **DevOps**: Add the secret to environment configuration / key vault.
