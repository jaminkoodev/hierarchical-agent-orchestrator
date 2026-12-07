# Architecture

## Ownership and evidence

| Layer | Reads | Writes | Authority |
| --- | --- | --- | --- |
| Director (총괄 의사결정 에이전트) | Reports, evidence commits, and escalation summaries | GOAL contract and subsequent milestone | Defines acceptance and decides integration. Any implementation can use the filesystem and CLI contract. |
| Factory Agent | GOAL, template, and matching active lessons | Frozen goal copy, persona, branch, and worktree | Provisions one run per GOAL ID. |
| Ephemeral Manager | Copies of soul.md, GOAL.md, and current STATE.md | One task or escalation decision | Dispatches one task per fresh session. |
| Worker | One task pointer and the candidate checkout | One scoped commit and a proposed STATE | Changes files in its declared scope. Workers and Managers must leave worktree removal and shared Git metadata to the operator. |
| Runtime | Checkpoint, pinned verifier, proposed STATE, candidate SHA | Canonical STATE, gate, metrics, and REPORT | Advances the state machine. Only operator cleanup removes a verified worktree. |

```mermaid
sequenceDiagram
    participant D as Director
    participant F as Factory Agent
    participant M as Ephemeral Manager
    participant W as Worker
    participant R as Runner
    participant C as Operator cleanup
    D->>F: GOAL pointer
    F->>R: RUN pointer and dedicated checkout
    loop Until verification or escalation
        R->>M: Fresh invocation with soul, GOAL and STATE pointers
        M-->>R: Task or escalation
        opt Task issued
            R->>W: TASK and proposed STATE pointers
            W-->>R: Candidate commit and proposed STATE
            R->>R: Check scope and run pinned DoD
        end
    end
    alt Definition of Done passed
        R->>C: Verified commit and metrics
        C-->>D: REPORT pointer and candidate branch
    else Paused
        R-->>D: Gate ID and reason for human review
    end
```

## Persistence

Each target repo stores run artifacts in `.agent-ops/runtime/`. Add that path
to the target repo's ignore rules. The portfolio repo and demo fixture already
include it.

- `runs/GOAL-NNN/GOAL.md` is the frozen input, verified by a SHA-256 digest.
  A changed contract requires a new goal ID.
- `run.json` is the authoritative checkpoint. An advisory lock serializes
  execution, decisions, and cleanup for each run. The runner reserves each
  round before starting an adapter. Atomic replacement protects individual
  files against partial writes. The Markdown projection is regenerated before
  dispatch, including after recovery from an interrupted write.
- `STATE.md` projects the checkpoint into the Manager's view. It is capped at
  20 lines and 2,048 UTF-8 bytes. The Worker overwrites a separate three-line
  proposal. The runner checks the proposal and promotes its fields.
- The Factory assigns branch `agent-ops/GOAL-NNN` under `worktrees/<name>`.
  Each accepted Worker handoff has a clean checkout and at most one linear
  commit modifying allowed paths. Scope checks inspect both sides of a rename.
- `RETROSPECTIVE.md` holds at most 12 two-line entries and 4 KiB. Cleanup
  updates it under a separate lock. The newest entry for a label and
  case-insensitive trigger wins. Displaced versions and overflow go to
  `archive/<sha256>.md`. The Factory includes up to four active entries
  matching the goal's labels. Operators can review archived entries manually.
- `REPORT-NNN.md` records the base SHA, candidate SHA, verifier path, metrics,
  thresholds, and rounds consumed. Cleanup retains the associated branch.

## State machine

```mermaid
stateDiagram-v2
    [*] --> PROVISIONING
    PROVISIONING --> READY: checkout and persona ready
    READY --> RUNNING: reserve round and dispatch
    READY --> PAUSED: checkout drift
    RUNNING --> READY: retryable failure within budget
    RUNNING --> PAUSED: repeat, budget, interruption, or escalation
    PAUSED --> READY: human approval with current gate ID
    PAUSED --> REJECTED: human rejection with current gate ID
    RUNNING --> VERIFIED: pinned DoD passed
    VERIFIED --> FINALIZING: freeze cleanup inputs
    FINALIZING --> DISPOSED: publish report and lesson, remove checkout and persona
    DISPOSED --> [*]
    REJECTED --> [*]
```

Every dispatch reserves one round, including launch failure, timeout, and
interruption. Manager, Worker, and verifier each get at most `timeout_seconds`
and 8 KiB combined stdout and stderr per invocation. The runner terminates an
adapter that exceeds either bound with its local process group. An interrupted
runner leaves a reserved round and requires review before dispatch continues.

The circuit breaker compares consecutive fingerprints. Process failures use
the stage and an exit, timeout, or protocol code. Workers may emit a stable
domain error. An unmet DoD uses the sorted set of failing metrics. Commit SHAs,
numeric observations, and free-form output stay out of fingerprints. A
different fingerprint starts a new streak. A passing DoD on the final round
advances to `VERIFIED`.

A paused run retains its checkout and prints a gate ID. The human reviews
the snapshot and worktree, reconciles any unexpected processes or edits, then
invokes `--approve <id> --note "<guidance>"`. Approval validates clean linear
history and write scope from the base, resets the streak, and stores the latest
guidance. Supply `--extra-rounds N` if the original budget is exhausted. The
absolute cap is 50 rounds per goal. Approval and rejection rely on local OS
access to the repo. A gate ID ties the decision to the current pause.
`--reject <id> --note "<reason>"` makes the run terminal and retains its worktree.

Cleanup requires passing evidence and the verified branch SHA. It writes the
report, compacts lessons, then calls ordinary `git worktree remove` without
force. It removes the persona after the checkout is gone. If cleanup stops in
`FINALIZING`, rerun with just `--run` to reuse the frozen lesson and evidence.
If provisioning stops, rerun the Factory with the same goal and worktree name.
Resolve any reported branch or worktree conflict before retrying.

## Process adapter contract

Commands are operator-supplied JSON argv arrays. The runner executes them
directly with a small environment. Use absolute paths for executables and
scripts. stdin carries one JSON object. stdout carries one JSON response, and
stderr should stay quiet. Return a nonzero exit code for process failure.

| Adapter | Working directory and stdin | Response |
| --- | --- | --- |
| Manager | Private round directory. `{"goal":"GOAL.md","soul":"soul.md","state":"STATE.md"}` | `{"task":"One bounded task"}` (400 UTF-8 bytes) or `{"escalate":"Decision needed"}` (240 bytes). |
| Worker | Candidate worktree. `{"task":"/abs/TASK.md","snapshot":"/abs/worker/STATE.md","round":1}`. TASK includes the allowed paths. | `{"status":"done"}` after creating one scoped commit, or `{"status":"failed","error":"STABLE_CODE"}`. Error codes start with an uppercase letter and use uppercase ASCII letters, digits, and underscores. |
| Verifier | Private round directory. `{"worktree":"/abs/checkout","commit":"<sha>"}` | Exact metric keys from GOAL as finite numbers, for example `{"p95_ms":111,"correctness_pct":100}`. The runner applies `<=`, `>=`, or `==`. |

The Worker writes its proposal at the supplied path as shown below. Progress
and next step are one line each and at most 160 UTF-8 bytes each.

```markdown
# STATE
- Progress: Selected cache serving.
- Next: Evaluate pinned workload.
```

The runner extracts the verifier's Python file from the starting commit and
executes it with `python -I`. Keep checks self-contained or supply trusted
dependencies through the runtime environment. Keep fixture definitions and
workload generation independent of candidate edits. A verifier that executes
candidate code needs its own sandbox.

Provider wrappers must open fresh conversations per invocation and avoid
restoring persistent agent history. Give the Manager document reads and a
structured decision interface. Give the Worker scoped checkout access and a
way to create a local commit. Enforce host filesystem access, credential
scoping, network permissions, and provider budgets in the adapter or its
sandbox. The runner checks repository effects at handoff. Git worktrees share
refs, object storage, and host permissions. [Git Worktree](https://git-scm.com/docs/git-worktree)
