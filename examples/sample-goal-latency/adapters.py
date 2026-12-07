"""Deterministic one-shot adapters for the latency walkthrough."""

import json
from pathlib import Path
import subprocess
import sys


def manager(request):
    state = Path(request["state"]).read_text()
    if "Selected batch serving." in state:
        return {"task": "Switch to cache mode to recover prediction agreement and meet p95."}
    return {"task": "Switch to batch mode to reduce request setup latency."}


def worker(request):
    task = Path(request["task"]).read_text()
    mode = "cache" if "cache mode" in task else "batch"
    Path("serving.json").write_text(json.dumps({"mode": mode}) + "\n")
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture Worker", "-c",
         "user.email=worker@example.invalid", "commit", "-m", f"Use {mode} serving", "--", "serving.json"],
        check=True, stdout=subprocess.DEVNULL,
    )
    Path(request["snapshot"]).write_text(
        f"# STATE\n- Progress: Selected {mode} serving.\n- Next: Evaluate pinned workload.\n"
    )
    return {"status": "done"}


if __name__ == "__main__":
    handler = {"manager": manager, "worker": worker}[sys.argv[1]]
    print(json.dumps(handler(json.load(sys.stdin))))
