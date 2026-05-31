#!/usr/bin/env bash
#
# trace_correlation.sh — fetch full request lifecycle for a correlation id
# across LRA → thinky-proxy → AKB and merge into one chronological view.
#
# Usage:
#   ./trace_correlation.sh <correlation-id> [namespace]
#
# All three services emit structured JSON with a top-level `correlation_id`,
# so each leg is a direct grep — no time-window heuristics, no false hits.
# AKB falls back to `gcloud logging read` when its in-pod buffer has rotated.

set -euo pipefail

CORR="${1:-}"
NAMESPACE="${2:-ignition-internal}"

if [[ -z "$CORR" ]]; then
  echo "Usage: $0 <correlation-id> [namespace]" >&2
  exit 1
fi

command -v jq >/dev/null || { echo "jq required" >&2; exit 1; }
command -v rg >/dev/null || { echo "ripgrep (rg) required" >&2; exit 1; }

OUT="$(mktemp -t trace.XXXXXX)"
trap 'rm -f "$OUT" "$OUT".lra "$OUT".tp "$OUT".akb' EXIT

# Parse a JSON log line and emit "TIMESTAMP  TAG  LEVEL  message  [k=v ...]"
# for the timeline. Quietly skips non-JSON lines (uvicorn startup, etc.).
render_jsonl() {
  local tag="$1"
  jq -r --arg tag "$tag" '
    select(.correlation_id != null) |
    "\(.timestamp)  \($tag)  \(.level // .severity // "INFO")  \(.message // "")" +
    (if .event       then "  event=\(.event)"               else "" end) +
    (if .tool_name   then "  tool=\(.tool_name)"             else "" end) +
    (if .attempt     then "  attempt=\(.attempt)"             else "" end) +
    (if .method and .path then "  \(.method) \(.path)"        else "" end) +
    (if .status_code then "  status=\(.status_code)"          else "" end) +
    (if .latency_ms  then "  latency_ms=\(.latency_ms)"       else "" end) +
    (if .processing_time_ms then "  ms=\(.processing_time_ms)" else "" end) +
    (if .error       then "  err=\(.error|tostring|.[0:160])" else "" end)
  ' 2>/dev/null
}

# --- LRA ---------------------------------------------------------------------
echo "[*] LRA: grep correlation_id=$CORR ..." >&2
kubectl -n "$NAMESPACE" logs -l app=retrieval-agents --tail=-1 -c retrieval-agents 2>/dev/null \
  | rg -F "$CORR" \
  | render_jsonl "LRA" > "$OUT".lra || true
LRA_HITS=$(wc -l <"$OUT".lra | tr -d ' ')
echo "[*] LRA hits: $LRA_HITS" >&2
if [[ "$LRA_HITS" == "0" ]]; then
  echo "[!] No LRA hits for $CORR — buffer may have rotated. Try GCP Cloud Logging." >&2
fi

# --- thinky-proxy ------------------------------------------------------------
echo "[*] thinky-proxy: grep correlation_id=$CORR ..." >&2
TP_POD=$(kubectl -n "$NAMESPACE" get pods -l app=thinky-proxy -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
: > "$OUT".tp
if [[ -n "$TP_POD" ]]; then
  kubectl -n "$NAMESPACE" logs "$TP_POD" --tail=-1 2>/dev/null \
    | rg -F "$CORR" \
    | render_jsonl "TP" > "$OUT".tp || true
fi
echo "[*] thinky-proxy hits: $(wc -l <"$OUT".tp | tr -d ' ')" >&2

# --- AKB (kubectl first, gcloud fallback) ------------------------------------
echo "[*] AKB: grep correlation_id=$CORR ..." >&2
AKB_POD=$(kubectl -n "$NAMESPACE" get pods -l app=emagine-akb -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
: > "$OUT".akb
if [[ -n "$AKB_POD" ]]; then
  kubectl -n "$NAMESPACE" logs "$AKB_POD" -c emagine-akb --tail=-1 2>/dev/null \
    | rg -F "$CORR" \
    | render_jsonl "AKB" > "$OUT".akb || true
fi

if [[ ! -s "$OUT".akb ]] && command -v gcloud >/dev/null; then
  echo "[*] AKB pod buffer empty — falling back to gcloud logging ..." >&2
  gcloud logging read \
    "resource.type=\"k8s_container\" \
     AND resource.labels.namespace_name=\"$NAMESPACE\" \
     AND resource.labels.container_name=\"emagine-akb\" \
     AND jsonPayload.correlation_id=\"$CORR\"" \
    --order=asc --limit=500 --format=json 2>/dev/null \
    | jq -r '.[] | .jsonPayload | @json' \
    | render_jsonl "AKB" > "$OUT".akb || true
fi
echo "[*] AKB hits: $(wc -l <"$OUT".akb | tr -d ' ')" >&2

echo
echo "===== TIMELINE for $CORR ====="
sort -u "$OUT".lra "$OUT".tp "$OUT".akb
echo "===== END ====="
