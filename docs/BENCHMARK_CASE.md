# Benchmark case — simulated ML serving p95

`GOAL-012` asks the Worker to reduce p95 latency to at most 120 ms and keep
prediction agreement at 100%. The fixture evaluates 100 deterministic request
indices. Latency combines a mode-specific setup cost, a repeating per-request
term, and 75 ms of common service time. The verifier uses nearest-rank p95 and
compares every prediction with its reference. The fixture simulates latency
and runs without a trained model or a load generator.

```bash
python3 examples/sample-goal-latency/demo.py
```

| Candidate | p95 latency | Prediction agreement | Outcome |
| --- | ---: | ---: | --- |
| Starting commit, baseline mode | 180 ms | 100% | p95 exceeds the goal |
| Round 1, batch mode | 140 ms | 99% | Both DoD checks fail |
| Round 2, cache mode | 111 ms | 100% | Both DoD checks pass |

The final candidate reduces modeled p95 by 69 ms (38.3%). The first Worker
exits successfully with a commit. The pinned verifier identifies both unmet
criteria independently. A fresh Manager reads
`VERIFY/DOD_UNMET/correctness_pct,p95_ms` from STATE and picks the cache task.
The second Worker commits that change, and the verifier confirms both targets.

```text
{"p95_ms": 180, "correctness_pct": 100.0}
RUN | goal=.agent-ops/runtime/runs/GOAL-012/GOAL.md | worktree=wt-latency
ROUND | run=GOAL-012 | round=1 | failure=VERIFY/DOD_UNMET/correctness_pct,p95_ms
VERIFIED | run=GOAL-012 | commit=<sha> | metrics={"correctness_pct": 100.0, "p95_ms": 111}
REPORT | file=.agent-ops/runtime/runs/GOAL-012/REPORT-012.md
```

The demo repo retains the candidate branch, report, final STATE, and two-line
retrospective lesson. Cleanup removes the checkout and persona. The
[example document flow](../examples/sample-goal-latency/README.md) links the
sample artifacts and explains the replaceable SHA values.

The fixture demonstrates orchestration and evidence handling. Production
measurements require a fixed concurrency profile, warm-up, hardware and model
versions, and timed observations across repeated runs.
