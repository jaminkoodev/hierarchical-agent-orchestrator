#!/usr/bin/env python3
"""Run the latency example against a disposable Git repository."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

EXAMPLE = Path(__file__).resolve().parent
SCRIPTS = EXAMPLE.parents[1] / ".agent-ops" / "scripts"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def seed(repo):
    repo.mkdir(parents=True, exist_ok=True)
    if any(repo.iterdir()):
        raise ValueError("Demo repository must be empty")
    shutil.copytree(EXAMPLE / "fixture", repo, dirs_exist_ok=True)
    run("git", "init", "-q", "-b", "main", cwd=repo)
    run("git", "-c", "core.hooksPath=/dev/null", "add", ".", cwd=repo)
    run("git", "-c", "core.hooksPath=/dev/null", "-c", "user.name=Fixture Director",
        "-c", "user.email=director@example.invalid", "commit", "-qm", "Seed serving fixture", cwd=repo)


def invoke(script, repo, *args):
    run(sys.executable, str(SCRIPTS / script), "--repo", str(repo), *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Empty directory for the demo repository")
    args = parser.parse_args()
    repo = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="agent-ops-latency-"))
    seed(repo)
    print(f"Demo repository: {repo}", flush=True)
    run(sys.executable, "-I", str(repo / "verify.py"),
        input=json.dumps({"worktree": str(repo)}), text=True)
    invoke("spawn_manager.py", repo, "--goal", str(EXAMPLE / "GOAL-012.md"), "--worktree", "wt-latency")
    adapter = [sys.executable, str(EXAMPLE / "adapters.py")]
    invoke("run_stateless_loop.py", repo, "--run", "GOAL-012",
           "--manager", json.dumps([*adapter, "manager"]),
           "--worker", json.dumps([*adapter, "worker"]))
    invoke("cleanup_manager.py", repo, "--run", "GOAL-012",
           "--lesson-trigger", "Serving change improves latency but breaks prediction agreement",
           "--lesson-action", "Keep agreement as a separate DoD metric and replay the same inputs.")
    print((repo / ".agent-ops/runtime/runs/GOAL-012/REPORT-012.md").read_text())


if __name__ == "__main__":
    main()
