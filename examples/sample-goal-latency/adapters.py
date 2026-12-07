"""Deterministic one-shot adapters for the latency walkthrough."""

import hashlib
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
    parent = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    Path("serving.json").write_text(json.dumps({"mode": mode}) + "\n")
    subprocess.run(["git", "add", "--", "serving.json"], check=True)
    tree = subprocess.check_output(["git", "write-tree"], text=True).strip()
    parent_tree = subprocess.check_output(["git", "rev-parse", f"{parent}^{{tree}}"], text=True).strip()
    if tree == parent_tree:
        return {"status": "failed", "error": "NO_CHANGE"}
    commit = subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture Worker", "-c",
         "user.email=worker@example.invalid", "commit-tree", tree, "-p", parent, "-m", f"Use {mode} serving"],
        text=True,
    ).strip()
    subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "update-ref", "HEAD", commit, parent],
                   check=True)
    state = f"# STATE\n- Progress: Selected {mode} serving.\n- Next: Evaluate pinned workload.\n".encode()
    Path(request["snapshot"]).write_bytes(state)
    return {
        "status": "done", "version": request["version"], "task_id": request["task_id"],
        "commit": commit, "state_sha256": hashlib.sha256(state).hexdigest(),
    }


if __name__ == "__main__":
    handler = {"manager": manager, "worker": worker}[sys.argv[1]]
    print(json.dumps(handler(json.load(sys.stdin))))
