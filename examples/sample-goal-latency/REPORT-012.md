# REPORT-012 — Verified milestone

| Field | Value |
| --- | --- |
| Goal | GOAL-012 |
| Objective | Reduce synthetic serving p95 to 120 ms with full prediction agreement. |
| Candidate branch | `agent-ops/GOAL-012` |
| Starting commit | `<base-sha>` |
| Verified commit | `<verified-sha>` |
| Rounds consumed | 2 |
| Verifier at starting commit | `verify.py` |

## Definition of Done

- `correctness_pct`: 100.0 (>= 100) ✓
- `p95_ms`: 111 (<= 120) ✓

## Worker outcome

Selected cache serving.

## Director review

Inspect the candidate diff and evidence before integrating the branch or issuing the next milestone.
