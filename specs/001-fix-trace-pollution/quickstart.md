# Quickstart: Verify Trace Pollution Fix

## Pre-deployment validation

```bash
# Run linting + type checks
make lint

# Run unit tests (includes new test_span_filtering.py)
make test
```

## Post-deployment verification

### 1. Connect to Phoenix

```bash
kubectl port-forward -n ignition-internal svc/phoenix 16007:6006
```

Open Phoenix at `http://localhost:16007`.

### 2. Sample spans

Navigate to the `retrieval-agent` project. Wait for new spans to accumulate after deployment (existing noisy spans will age out naturally).

### 3. Check for noise elimination

In the Phoenix UI or via Python:

```python
from phoenix.client import Client

client = Client(base_url="http://localhost:16007")
spans_df = client.get_spans_dataframe(project_name="retrieval-agent", limit=500)

# Check bare HTTP method spans (should be 0)
bare_methods = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}
bare_noise = spans_df[spans_df["name"].isin(bare_methods)]
print(f"Bare HTTP method spans: {len(bare_noise)}")  # Target: 0

# Check OPTIONS/PROPFIND (should be 0)
options_noise = spans_df[spans_df["name"].str.upper().str.startswith("OPTIONS")]
propfind_noise = spans_df[spans_df["name"].str.upper().str.startswith("PROPFIND")]
print(f"OPTIONS spans: {len(options_noise)}")  # Target: 0
print(f"PROPFIND spans: {len(propfind_noise)}")  # Target: 0

# Check eval spans (should be 0)
eval_names = {"ragas_metric", "phoenix_evaluator", "log_results_batch"}
eval_noise = spans_df[spans_df["name"].isin(eval_names)]
print(f"Eval spans: {len(eval_noise)}")  # Target: 0

# Overall noise ratio
total = len(spans_df)
noise = len(bare_noise) + len(options_noise) + len(propfind_noise) + len(eval_noise)
print(f"Noise ratio: {noise/total*100:.0f}%")  # Target: <10%
```

### 4. Verify legitimate spans still appear

```python
# These should all have non-zero counts
for name in ["acompletion", "agent", "finalize", "tools", "weaviate-hybrid-search"]:
    count = len(spans_df[spans_df["name"] == name])
    print(f"{name}: {count} spans")

# FastAPI route spans should still appear
route_spans = spans_df[spans_df["name"].str.contains("/copilot|/api/internal/query", na=False)]
print(f"Route spans: {len(route_spans)}")
```

### 5. Success criteria

| Metric | Target |
| ------ | ------ |
| Bare HTTP method spans | 0 |
| OPTIONS/PROPFIND spans | 0 |
| Eval spans in retrieval-agent project | 0 |
| Noise ratio (500-span sample) | <10% |
| Legitimate spans present | All 5 types visible |
| `make lint` | Clean |
| `make test` | All pass |
