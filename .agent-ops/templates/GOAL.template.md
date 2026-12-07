# GOAL-NNN — Short milestone name

Describe the target, baseline, workload, acceptance method, and scope here.
Keep this document within 4096 UTF-8 bytes. Issue a new ID to change the contract.

```json
{
  "id": "GOAL-001",
  "objective": "Replace this text with a single measurable milestone.",
  "labels": ["latency"],
  "allowed_paths": ["serving"],
  "verifier": "checks/verify.py",
  "criteria": {
    "p95_ms": {"op": "<=", "value": 120},
    "correctness_pct": {"op": ">=", "value": 100}
  },
  "max_rounds": 6,
  "repeat_limit": 2,
  "timeout_seconds": 120
}
```

Paths are exact files or directory prefixes. The verifier must exist at the
starting commit and emit every registered metric as a JSON number.
