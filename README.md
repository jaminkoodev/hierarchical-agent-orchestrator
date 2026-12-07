# Hierarchical Agent Orchestrator

A Git-backed runtime for delegating engineering milestones to short-lived agents.
Each round starts with bounded context. Each milestone ends with a verified
commit and report, or pauses with a specific decision for a human.

## Why this exists

When agents carry the entire conversation forward, each round pays again for
earlier reasoning, tool output, and discarded ideas. Shared history can blur
role boundaries when one agent's assumptions enter another agent's prompt.
File-based loops recover context after a restart, but they still need a way to
stop and recognize recurring failures.

The Manager reads three bounded files. The Worker operates on one task in a
dedicated checkout. The runner checks numeric acceptance criteria against a
verifier pinned to the starting commit.

## Architecture

```mermaid
flowchart TD
    D["Director<br/>Overall decision-making agent"] -->|"GOAL pointer"| F["Factory Agent"]
    R["Bounded retrospective"] -->|"Relevant lessons"| F
    F -->|"soul + GOAL + STATE"| M["Ephemeral Manager"]
    M -->|"One TASK pointer"| W["Worker in a Git worktree"]
    W -->|"Candidate commit + proposed STATE"| V["Runner and pinned DoD verifier"]
    V -->|"Failed check, rounds available"| M
    V -->|"Circuit breaker, budget, or escalation"| H["Human approval gate"]
    H -->|"Approve with guidance"| M
    V -->|"Verified evidence"| C["Operator cleanup"]
    C -->|"REPORT pointer"| D
    C -->|"Two-line lesson"| R
```

| Layer | Contract |
| --- | --- |
| **Director (총괄 의사결정 에이전트)** | Issues a Markdown GOAL with machine-readable limits and a quantitative Definition of Done (DoD). Reviews the REPORT and chooses the next milestone. Any implementation can take the role through this file contract. |
| **Factory Agent** | Selects relevant retrospective entries, compiles the goal-specific persona, and provisions a dedicated branch and worktree. |
| **Ephemeral Manager** | Starts a fresh session for each round. Reads soul.md, GOAL.md, and STATE.md, then dispatches one task or escalates. |
| **Worker** | Executes one scoped task and submits its commit SHA, task ID, and proposed STATE digest. The runner checks the handoff and evaluates that commit in a separate checkout. |

1. **Fresh sessions.** One Manager invocation and at most one Worker invocation per round. The runtime sends zero conversation history.
2. **Overwrite snapshots.** STATE.md stays inside 20 lines and 2 KiB. The retrospective has a fixed active budget and a cold archive.
3. **Prune tools.** The Manager receives three document pointers and a constrained response schema. The Worker receives one task and a declared write scope. Provider adapters apply the corresponding sandbox and tool permissions.
4. **Pass pointers.** The Factory emits `RUN | goal=.agent-ops/runtime/runs/GOAL-012/GOAL.md | worktree=wt-latency`. Cleanup emits a report path for the Director.

## Architecture Comparison

This compares documented patterns and their trade-offs when used for repeated
engineering rounds.

| Reference | Pattern worth adopting | Trade-off and response here |
| --- | --- | --- |
| CrewAI | Agents define roles and tools. Context-window handling can summarize history, and iteration limits bound agent calls. | Summarized dialogue can carry earlier assumptions across rounds. This runtime uses role-specific file contracts and starts each Manager session from the latest snapshot. [Agent configuration](https://docs.crewai.com/en/concepts/agents) |
| AutoGen | Group-chat participants share messages. AgentChat offers bounded model contexts and termination conditions. | A shared transcript helps collaboration but can expose irrelevant turns and role-specific assumptions to multiple participants. The Manager and Worker here exchange pointers and structured results. [Teams](https://microsoft.github.io/autogen/dev/reference/python/autogen_agentchat.teams.html) · [Agents](https://microsoft.github.io/autogen/stable/reference/python/autogen_agentchat.agents.html) |
| Cline Memory Bank | Briefs, active context, and progress files help new sessions recover work. | Reading a growing memory bank can move context bloat into files. The Manager reads a bounded snapshot, and only the Factory selects lessons from a compact active index. [Memory Bank](https://github.com/cline/cline/blob/main/docs/best-practices/memory-bank.mdx) |
| Ralph Wiggum Loop | Repeated fresh invocations use repository state and feedback to continue a task. | A minimal shell loop can repeat the same failed approach indefinitely. The runner persists a round budget and a consecutive failure fingerprint, then pauses for human guidance at a limit. [Original Ralph description](https://ghuntley.com/ralph/) |
| SWE-agent | A configurable environment and tool limits separate agent decisions from command execution. | SWE-agent documents container-backed execution. This project uses Git worktrees for checkout separation and a pinned verifier for acceptance. Worktrees share Git metadata and host permissions. [Environments](https://swe-agent.com/latest/config/environments/) · [Tool configuration](https://swe-agent.com/latest/reference/tools_config/) |
| OpenHands | A workspace abstraction supports local, Docker, and remote execution. The benchmark harness runs evaluations in Docker by default. | The workspace and evaluator can vary independently. This runtime uses a local worktree and process adapters, with the numeric DoD evaluated separately from the Worker's completion claim. [Workspace architecture](https://github.com/OpenHands/docs/blob/main/sdk/arch/workspace.mdx) · [Benchmark harness](https://github.com/OpenHands/benchmarks/blob/main/README.md) |

## Quickstart

Requires Python 3.10+, Git 2.28+, and macOS or Linux. The demo has no Python
package dependencies or provider credentials.

```bash
python3 examples/sample-goal-latency/demo.py
```

The demo seeds a temporary Git repository, runs two cold rounds, and prints the
report path and contents. The fixture models a baseline p95 of **180 ms**. The
verified commit reaches **111 ms** and **100%** prediction agreement. The
[benchmark walkthrough](docs/BENCHMARK_CASE.md) describes the workload and the
failed intermediate candidate.

To run your own milestone, first commit its verifier to the target repository.
Prepare a [GOAL](.agent-ops/templates/GOAL.template.md) and implement the
[process adapter contract](docs/ARCHITECTURE.md#process-adapter-contract). Run these
commands from this checkout and use absolute paths for adapters and executables.

```bash
python3 .agent-ops/scripts/spawn_manager.py --repo /path/to/repo --goal /path/to/GOAL.md
python3 .agent-ops/scripts/run_stateless_loop.py --repo /path/to/repo --run GOAL-001 \
  --manager '["/path/to/manager-adapter"]' --worker '["/path/to/worker-adapter"]'
python3 .agent-ops/scripts/cleanup_manager.py --repo /path/to/repo --run GOAL-001
```

The runner returns `2` when it prints `PAUSED`. Inspect the latest snapshot and
the worktree at the full commit SHA printed as `review_sha`. Approve that SHA
with the current gate ID, then invoke the loop again with the adapters.

```bash
python3 .agent-ops/scripts/run_stateless_loop.py --repo /path/to/repo --run GOAL-001 \
  --approve GATE_ID --reviewed-sha FULL_SHA --extra-rounds 2 \
  --note "Measure agreement on the unchanged workload."
```

If the checkout changed after the gate was issued, reconcile it and run
`--refresh-gate GATE_ID` in the same CLI to obtain a new gate and SHA for review.
Use `--reject GATE_ID --note "Reason"` to end the run and retain its checkout.

Use trusted local repositories, verifiers, and adapters. A worktree separates
checkouts while sharing host permissions and Git metadata. A provider adapter
must start a fresh provider conversation, constrain tool access, and enforce any
provider spend limit. Cleanup removes the verified checkout and retains the
candidate branch for Director review.

## Repository guide

- [Architecture and state machine](docs/ARCHITECTURE.md)
- [Token economics and budgeting model](docs/TOKEN_ECONOMICS.md)
- [Benchmark walkthrough](docs/BENCHMARK_CASE.md)
- [Example document flow](examples/sample-goal-latency/README.md)

Run local integration checks with `python3 -m unittest discover -s tests -v`.

## First publication

For a fresh copy of the source files, initialize Git once. Review the index before
committing. Runtime artifacts are ignored by this repository.

```bash
git init -b main
git add .
git diff --cached --check
git commit -m "feat: bootstrap stateless hierarchical agent orchestration"
git remote add origin git@github.com:YOUR_ACCOUNT/hierarchical-agent-orchestrator.git
git push -u origin main
```

Licensed under [MIT](LICENSE).
