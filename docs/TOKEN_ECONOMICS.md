# Token economics

## History replay and bounded snapshots

Let **r** count rounds, **b** be fixed input tokens per Manager call, and **h**
be the average tokens from one prior round that a transcript-based controller
replays. Over **N** calls:

```text
Transcript, round r:           b + (r - 1)h
Transcript, total N:           Nb + hN(N - 1)/2
Bounded snapshot, total N:      at most N(b + s)
```

Here **s** is an upper bound on snapshot tokens under the chosen tokenizer.
With illustrative values of 900 base tokens, 650 tokens replayed per prior
round, and a 200-token snapshot, the input volumes are:

| Round count | Full transcript inputs | Bounded snapshot inputs |
| ---: | ---: | ---: |
| 1 | 900 | ≤1,100 |
| 5 | 11,000 | ≤5,500 |
| 10 | 38,250 | ≤11,000 |
| 20 | 141,500 | ≤22,000 |

These are model estimates. Chat-based frameworks can summarize or buffer
history, and provider prompt caching may change billed input cost.

The runtime caps bytes and lines. GOAL and persona each consume at most 4 KiB.
STATE consumes at most 2 KiB. The Manager adapter receives pointers to those
files and decides how to serialize them for a provider. Measure actual tokens
with the chosen tokenizer. Tool definitions, Worker code context, adapter-side
requests, completion tokens, and cache treatment add to the cost.

## Where context survives

- **Within a goal**, STATE overwrites previous progress. It retains the
  candidate SHA, latest observations, error fingerprint, next action, and
  human guidance. Git preserves code changes.
- **Across goals**, the active retrospective keeps the newest distinct lessons
  under entry and byte ceilings. Factory includes up to four matching lessons
  in each persona. The cold archive stays outside the prompt.
- **At provider boundaries**, Manager and Worker adapters start as new
  processes. Each adapter must also disable provider-side history restore.
  The demo uses deterministic local processes.

## Cost controls

Each round runs at most one Manager process, one Worker process, and one
verifier process. Their configured time allowances sum to at most three times
the per-process timeout per round. Git calls and runtime overhead are
additional. The circuit breaker and round budget stop dispatch until the
operator approves. Provider spend and token ceilings belong in the adapters,
because each adapter invocation can make multiple provider requests.

For a live evaluation, record per-role input, cached input, and output tokens,
provider request count, rounds until DoD, and billed cost. Keep the goal,
verifier, model, and workload fixed when comparing context strategies. Record
failure and pause outcomes alongside successes.
