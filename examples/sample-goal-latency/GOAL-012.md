# GOAL-012 — Reduce simulated ML serving p95

Tune the fixture's serving mode without changing the model outputs. Baseline is
180 ms p95. The fixture replays 100 deterministic samples and checks every
prediction against a fixed reference. Compare p95 with the same workload at
each commit.

```json
{
  "id": "GOAL-012",
  "objective": "Reduce synthetic serving p95 to 120 ms with full prediction agreement.",
  "labels": ["latency"],
  "allowed_paths": ["serving.json"],
  "verifier": "verify.py",
  "criteria": {
    "p95_ms": {"op": "<=", "value": 120},
    "correctness_pct": {"op": ">=", "value": 100}
  },
  "max_rounds": 4,
  "repeat_limit": 2,
  "timeout_seconds": 10
}
```
