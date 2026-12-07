"""Deterministic model of a serving workload. No wall-clock measurement."""

import json
import math
from pathlib import Path
import sys


def main():
    request = json.load(sys.stdin)
    path = Path(request["worktree"]) / "serving.json"
    if path.is_symlink():
        raise ValueError("Expected a regular serving config")
    mode = json.loads(path.read_text())["mode"]
    setup_ms = {"baseline": 87, "batch": 47, "cache": 18}[mode]
    inputs = range(100)
    latencies = sorted(setup_ms + (value % 20) + 75 for value in inputs)
    expected = [value % 3 for value in inputs]
    actual = [value % 3 for value in inputs if mode != "batch" or value < 99]
    if mode == "batch":
        actual.append(-1)
    metrics = {
        "p95_ms": latencies[math.ceil(0.95 * len(latencies)) - 1],
        "correctness_pct": sum(x == y for x, y in zip(expected, actual)) * 100 / len(expected),
    }
    print(json.dumps(metrics))


if __name__ == "__main__":
    main()
