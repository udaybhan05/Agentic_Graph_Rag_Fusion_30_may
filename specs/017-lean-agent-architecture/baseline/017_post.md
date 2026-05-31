# Golden Query Suite Report

- Timestamp (UTC): `2026-04-16T17:43:30.510557+00:00`
- AKB base URL: `http://localhost:8000`
- LRA base URL: `http://localhost:8005`
- Result: `16/16 passed`, `0 failed`, `0 skipped`, `0 slow`

| Group | Case | Result | HTTP | Latency (ms) | Check |
|---|---|---:|---:|---:|---|
| SQL | SQL-1 top roles senior 2025 | PASS | 200 | 19438 | total_results=10, path=template |
| SQL | SQL-2 top roles medior 2025 | PASS | 200 | 14942 | total_results=10, path=template |
| SQL | SQL-3 top countries senior 2025 | PASS | 200 | 10908 | total_results=3, path=template |
| SQL | SQL-4 top skills senior 2025 | PASS | 200 | 17644 | total_results=10, path=template |
| SQL | SQL-5 top roles overall 2025 | PASS | 200 | 20128 | total_results=5, path=template |
| GRAPH | GRAPH-1 employee count | PASS | 200 | 2200 | total_results=1, rows=1 |
| GRAPH | GRAPH-2 department count | PASS | 200 | 2200 | total_results=1, rows=1 |
| GRAPH | GRAPH-3 team count | PASS | 200 | 2233 | total_results=1, rows=1 |
| GRAPH | GRAPH-4 relationship count | PASS | 200 | 2233 | total_results=1, rows=1 |
| GRAPH | GRAPH-5 sample employees | PASS | 200 | 2201 | total_results=5, rows=5 |
| LRA | LRA-1 top roles 2025 | PASS | 200 | 38393 | answer_len=944, sources=2 |
| LRA | LRA-2 top countries 2025 | PASS | 200 | 39567 | answer_len=978, sources=2 |
| LRA | LRA-3 employee count | PASS | 200 | 11050 | answer_len=69, sources=1 |
| LRA | LRA-4 department count | PASS | 200 | 19147 | answer_len=59, sources=1 |
| LRA | LRA-5 sample employee names | PASS | 200 | 32417 | answer_len=767, sources=4 |
| LRA | LRA-6 greeting+query (gate regression) | PASS | 200 | 31256 | answer_len=945, sources=2 |

