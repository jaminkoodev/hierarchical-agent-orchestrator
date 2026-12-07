# GOAL-012 → REPORT-012

Run `python3 examples/sample-goal-latency/demo.py` from the repository root.
The demo seeds a disposable repository and exercises the same three scripts
used for custom goals. Sample outputs below normalize commit SHAs, which
depend on Git metadata. The demo prints its directory so you can inspect the
actual SHA and files.

| Stage | Artifact | Result |
| --- | --- | --- |
| Director issues the goal | [GOAL-012.md](GOAL-012.md) | p95 ≤120 ms and prediction agreement ≥100%. |
| Factory provisions the Manager | [soul.md](soul.md) | Goal-specific instructions and selected lessons. The example starts with an empty active index. |
| Round 1 checks the batch commit | [STATE.round-1.md](STATE.round-1.md) | p95 140 ms and agreement 99%. One failure fingerprint is recorded. |
| Round 2 verifies cache serving | [STATE.md](STATE.md) | p95 111 ms and agreement 100%. This sample shows the final projection after cleanup. |
| Cleanup reports and retires | [REPORT-012.md](REPORT-012.md), [RETROSPECTIVE.md](RETROSPECTIVE.md) | Report and lesson survive. The persona and checkout are removed. |

STATE.round-1.md is a captured example for readers. Each live run has one
STATE.md, which is overwritten. To inspect the retained candidate branch in the
demo repository, run `git -C /path/printed/by/demo show agent-ops/GOAL-012`.
