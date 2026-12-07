#!/usr/bin/env python3
"""Run fresh Manager and Worker adapters until verification or escalation."""

import argparse
import json
import operator
from pathlib import Path
from subprocess import TimeoutExpired
import sys
import tempfile
import uuid

from ops import (
    ERROR_CODE, MAX_TOTAL_ROUNDS, OpsError, adapter, atomic_write, checkpoint, clean_head, cli,
    command, compact_text, digest, git, locked, number, parse_goal, persist, read_text,
    require, run_path,
)
from verification_snapshot import create_snapshot, recover_snapshot, snapshot_lock

COMPARE = {"<=": operator.le, ">=": operator.ge, "==": operator.eq}
WORKER_VERSION = 1
SNAPSHOT_ERRORS = (OpsError, OSError, ValueError, TimeoutExpired)


def verify_history(worktree, base, head, goal, one_step=False):
    ancestry = git(worktree, "rev-list", "--parents", f"{base}..{head}").splitlines()
    if ancestry:
        require(ancestry[-1].split()[1:] == [base]
                and all(len(line.split()) == 2 for line in ancestry), "Unexpected commit ancestry")
    else:
        require(head == base, "Unexpected commit ancestry")
    require(not one_step or len(ancestry) <= 1, "Worker must create at most one commit")
    for line in ancestry:
        commit, parent = line.split()
        paths = git(worktree, "diff", "--no-renames", "--name-only", "-z", parent, commit)
        for path in filter(None, paths.split("\0")):
            require(any(path == allowed or path.startswith(allowed + "/")
                        for allowed in goal["allowed_paths"]), f"Path outside goal scope: {path!r}")


def show_gate(data):
    gate = data["gate"]
    reviewed_sha = gate.get("reviewed_sha") or "unavailable"
    print(f'PAUSED | run={data["id"]} | gate={gate["id"]} | review_sha={reviewed_sha} | reason={gate["reason"]}')
    return 2


def save_gate(instance, data, reason, reviewed_sha):
    data.update(phase="PAUSED", gate={
        "id": uuid.uuid4().hex[:12], "reason": reason, "reviewed_sha": reviewed_sha,
    })
    persist(instance, data)
    return show_gate(data)


def pause(root, instance, worktree, data, reason):
    try:
        reviewed_sha = clean_head(worktree, data["branch"], root)
    except OpsError:
        reviewed_sha = None
    return save_gate(instance, data, reason, reviewed_sha)


def record_failure(data, stage, error, name=""):
    key = "/".join(filter(None, (stage, error, name)))
    data["streak"] = data["streak"] + 1 if data["failure"] == key else 1
    data["failure"] = key


def worker_state(source):
    lines = source.splitlines()
    require(len(lines) == 3 and lines[0] == "# STATE"
            and lines[1].startswith("- Progress: ") and lines[2].startswith("- Next: "),
            "Invalid Worker STATE format")
    view = {"summary": lines[1][12:], "next": lines[2][8:]}
    require(all(map(compact_text, view.values())), "Invalid Worker STATE fields")
    return view


def worker_submission(error, result, proposed, task_id, prior, candidate):
    require(not error, error)
    if (isinstance(result, dict) and set(result) == {"status", "error"}
            and result["status"] == "failed" and isinstance(result["error"], str)
            and ERROR_CODE.fullmatch(result["error"])):
        raise OpsError(result["error"])
    require(isinstance(result, dict) and set(result) == {
        "status", "version", "task_id", "commit", "state_sha256",
    } and result["status"] == "done", "INVALID_RESULT")
    require(type(result["version"]) is int and result["version"] == WORKER_VERSION, "INVALID_VERSION")
    require(result["task_id"] == task_id, "TASK_MISMATCH")
    require(result["commit"] == candidate, "COMMIT_MISMATCH")
    require(candidate != prior, "MISSING_COMMIT")
    try:
        source = read_text(proposed, 512)
        view = worker_state(source)
    except (OpsError, OSError, UnicodeError) as issue:
        raise OpsError("INVALID_STATE") from issue
    require(result["state_sha256"] == digest(source), "STATE_MISMATCH")
    return view


def verify_candidate(root, instance, worktree, verifier, goal, data, candidate):
    branch = data["branch"]
    try:
        try:
            with snapshot_lock(instance) as lease:
                snapshot = create_snapshot(root, instance, data, candidate, lease)
                require(clean_head(snapshot, None, root) == candidate, "Verification snapshot changed")
                require(clean_head(worktree, branch, root) == candidate, "Candidate changed before verification")
                error, result = adapter([sys.executable, "-I", str(verifier)],
                                        {"worktree": str(snapshot), "commit": candidate},
                                        verifier.parent, goal["timeout_seconds"], pass_fds=(lease,))
        finally:
            recover_snapshot(root, instance, data)
        require(clean_head(worktree, branch, root) == candidate, "Candidate changed during verification")
    except SNAPSHOT_ERRORS as issue:
        return ("CHECKOUT_CHANGED", str(issue)), {}
    if error:
        return (error, ""), {}
    if not isinstance(result, dict) or set(result) != set(goal["criteria"]) or not all(
        map(number, result.values())
    ):
        return ("INVALID_METRICS", ""), {}
    unmet = [key for key, rule in sorted(goal["criteria"].items())
             if not COMPARE[rule["op"]](result[key], rule["value"])]
    failure = ("DOD_UNMET", ",".join(unmet)) if unmet else None
    return failure, result


def run_round(root, directory, instance, worktree, data, goal, manager, worker, prior):
    timeout = goal["timeout_seconds"]
    with tempfile.TemporaryDirectory(prefix="round-", dir=directory) as scratch:
        spool = Path(scratch)
        # Copies keep accidental adapter writes away from canonical inputs.
        for name, limit in (("GOAL.md", 4096), ("soul.md", 4096), ("STATE.md", 2048)):
            atomic_write(spool / name, read_text(instance / name, limit))
        error, decision = adapter(manager, {
            "goal": "GOAL.md", "soul": "soul.md", "state": "STATE.md",
        }, spool, timeout)
        if error:
            record_failure(data, "MANAGER", error)
            return None
        if isinstance(decision, dict) and set(decision) == {"escalate"} and compact_text(
            decision["escalate"], 240
        ):
            data["view"]["next"] = "Director review requested"
            return decision["escalate"]
        if not (isinstance(decision, dict) and set(decision) == {"task"}
                and compact_text(decision["task"], 400)):
            record_failure(data, "MANAGER", "INVALID_DECISION")
            return None
        try:
            require(clean_head(worktree, data["branch"], root) == prior, "Unexpected HEAD")
        except OpsError as issue:
            return f"Checkout changed before Worker dispatch: {issue}"
        task = spool / "TASK.md"
        scope = "\n".join(f"- {path}" for path in goal["allowed_paths"])
        atomic_write(task, f'# TASK\n\n{decision["task"]}\n\n## Allowed paths\n\n{scope}\n')
        proposed = spool / "worker" / "STATE.md"
        proposed.parent.mkdir()
        task_id = uuid.uuid4().hex
        error, result = adapter(worker, {
            "task": str(task), "snapshot": str(proposed), "round": data["round"],
            "version": WORKER_VERSION, "task_id": task_id,
        }, worktree, timeout)
        try:
            candidate = clean_head(worktree, data["branch"], root)
            verify_history(worktree, prior, candidate, goal, one_step=True)
        except OpsError as issue:
            return f"Worker handoff requires review: {issue}"
        try:
            view = worker_submission(error, result, proposed, task_id, prior, candidate)
        except OpsError as issue:
            record_failure(data, "WORKER", str(issue))
            if candidate != prior or (isinstance(result, dict) and result.get("status") == "done"):
                return f'Worker handoff requires review: {data["failure"]}'
            return None
        verifier = spool / "verify.py"
        atomic_write(verifier, git(worktree, "show", f'{data["base"]}:{goal["verifier"]}'))
        failure, metrics = verify_candidate(root, instance, worktree, verifier, goal, data, candidate)
        if failure and failure[0] == "CHECKOUT_CHANGED":
            record_failure(data, "VERIFY", failure[0])
            return f"Verification checkout requires review: {failure[1]}"
        if failure and failure[0] in ("INVALID_JSON", "INVALID_METRICS"):
            record_failure(data, "VERIFY", failure[0])
            return f'Verifier response requires review: {data["failure"]}'
        data.update(candidate=candidate, view=view, metrics=metrics)
        if failure:
            record_failure(data, "VERIFY", *failure)
        else:
            data.update(phase="VERIFIED", head=candidate, candidate=None, failure=None, streak=0)
    return None


def approve(root, instance, worktree, data, goal, args):
    require(data["phase"] == "PAUSED" and data["gate"]["id"] == args.approve,
            "Approval must match the current gate")
    require(args.reviewed_sha and args.reviewed_sha == data["gate"].get("reviewed_sha"),
            "Approval requires the full --reviewed-sha from the current gate")
    require(compact_text(args.note, 160), "Approval requires a one-line --note (160 UTF-8 bytes)")
    require(0 <= args.extra_rounds <= MAX_TOTAL_ROUNDS - data["limit"],
            "Additional rounds would exceed the 50-round hard cap")
    limit = data["limit"] + args.extra_rounds
    require(data["round"] < limit, "Provide additional rounds or issue a new goal at the hard cap")
    head = clean_head(worktree, data["branch"], root)
    require(head == args.reviewed_sha, "Checkout changed since review; use --refresh-gate and review again")
    verify_history(worktree, data["base"], head, goal)
    require(clean_head(worktree, data["branch"], root) == head,
            "Checkout changed during approval; use --refresh-gate and review again")
    if head != (data["candidate"] or data["head"]):
        data["metrics"] = {}
        data["view"] = {"summary": "Operator accepted a candidate", "next": "Dispatch one task"}
    data.update(candidate=head if head != data["head"] else None, phase="READY",
                gate=None, limit=limit, guidance=args.note, streak=0)
    persist(instance, data)
    print(f'READY | run={data["id"]} | rounds={data["round"]}/{limit}')
    return 0


def reset_legacy_handoff(data):
    # Earlier checkpoints could record a failed Worker as the accepted head.
    data.update(head=data["base"], candidate=None, metrics={},
                view={"summary": "Prior checkpoint requires review", "next": "Inspect the checkout"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--run", required=True)
    parser.add_argument("--manager", type=json.loads, help="Fresh Manager command as a JSON argv array")
    parser.add_argument("--worker", type=json.loads, help="Fresh Worker command as a JSON argv array")
    decisions = parser.add_mutually_exclusive_group()
    decisions.add_argument("--approve", metavar="GATE_ID")
    decisions.add_argument("--reject", metavar="GATE_ID")
    decisions.add_argument("--refresh-gate", metavar="GATE_ID", help="Issue a new gate for the current checkout")
    parser.add_argument("--reviewed-sha", help="Full commit SHA reviewed for --approve")
    parser.add_argument("--extra-rounds", default=0, type=int)
    parser.add_argument("--note", help="Human guidance for approval or reason for rejection")
    args = parser.parse_args()
    require(args.reviewed_sha is None or args.approve, "--reviewed-sha requires --approve")
    root, directory, instance = run_path(args.repo, args.run)
    with locked(instance / "run.lock"):
        data = checkpoint(instance)
        source = read_text(instance / "GOAL.md", 4096)
        require(digest(source) == data["goal_sha"], "GOAL changed after provisioning")
        goal = parse_goal(source)
        worktree = directory / "worktrees" / data["worktree"]
        try:
            recover_snapshot(root, instance, data)
        except SNAPSHOT_ERRORS as issue:
            reason = f"Verification snapshot recovery deferred: {issue}"
            if data["phase"] != "PAUSED":
                return pause(root, instance, worktree, data, f"Interrupted round; {reason}")
            print(reason)
            return show_gate(data)
        if args.approve:
            return approve(root, instance, worktree, data, goal, args)
        if args.refresh_gate:
            require(data["phase"] == "PAUSED" and data["gate"]["id"] == args.refresh_gate,
                    "Gate refresh must match the current pause")
            head = clean_head(worktree, data["branch"], root)
            verify_history(worktree, data["base"], head, goal)
            if "candidate" not in data:
                reset_legacy_handoff(data)
            return save_gate(instance, data, data["gate"]["reason"], head)
        if args.reject:
            require(data["phase"] == "PAUSED" and data["gate"]["id"] == args.reject
                    and compact_text(args.note, 160), "Rejection requires the current gate and a note")
            data.update(phase="REJECTED", guidance=args.note)
            persist(instance, data)
            print(f'REJECTED | run={data["id"]} | worktree={data["worktree"]}')
            return 0
        if "candidate" not in data and data["phase"] in ("READY", "RUNNING", "PAUSED"):
            reset_legacy_handoff(data)
            return pause(root, instance, worktree, data, "Prior checkpoint requires a fresh review")
        if data["phase"] == "RUNNING":
            return pause(root, instance, worktree, data, "Interrupted round; inspect the worktree before approval")
        if data["phase"] == "PAUSED":
            return show_gate(data)
        if data["phase"] == "VERIFIED":
            print(f'VERIFIED | run={data["id"]} | commit={data["head"]}')
            return 0
        require(data["phase"] == "READY", f'Cannot run from {data["phase"]}')
        manager, worker = command(args.manager), command(args.worker)
        while data["round"] < data["limit"]:
            prior = data["candidate"] or data["head"]
            try:
                require(clean_head(worktree, data["branch"], root) == prior, "Unexpected HEAD")
            except OpsError as error:
                return pause(root, instance, worktree, data, f"Checkout requires review: {error}")
            data.update(phase="RUNNING", round=data["round"] + 1)
            persist(instance, data)
            escalation = run_round(root, directory, instance, worktree, data, goal, manager, worker, prior)
            if escalation:
                return pause(root, instance, worktree, data, escalation)
            if data["phase"] == "VERIFIED":
                persist(instance, data)
                print(f'VERIFIED | run={data["id"]} | commit={data["head"]} | metrics={json.dumps(data["metrics"], sort_keys=True)}')
                return 0
            print(f'ROUND | run={data["id"]} | round={data["round"]} | failure={data["failure"]}')
            if data["streak"] >= goal["repeat_limit"]:
                return pause(root, instance, worktree, data, "Circuit breaker opened")
            if data["round"] == data["limit"]:
                break
            data["phase"] = "READY"
            persist(instance, data)
        return pause(root, instance, worktree, data, "Maximum rounds reached")


if __name__ == "__main__":
    raise SystemExit(cli(main))
