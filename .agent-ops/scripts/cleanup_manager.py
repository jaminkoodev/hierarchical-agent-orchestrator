#!/usr/bin/env python3
"""Publish verified evidence, compact lessons and retire a Manager."""

import argparse
from pathlib import Path
from string import Template

from lessons import add, entry
from ops import (
    TEMPLATES, atomic_write, checkpoint, clean_head, cli, digest, git, locked, parse_goal,
    persist, read_text, require, run_path,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--run", required=True)
    parser.add_argument("--lesson-trigger")
    parser.add_argument("--lesson-action")
    args = parser.parse_args()
    root, directory, instance = run_path(args.repo, args.run)
    with locked(instance / "run.lock"):
        data = checkpoint(instance)
        report = instance / data["id"].replace("GOAL-", "REPORT-", 1)
        report = report.with_suffix(".md")
        if data["phase"] == "DISPOSED":
            print(f"REPORT | file={report.relative_to(root)}")
            return 0
        require(data["phase"] in ("VERIFIED", "FINALIZING"), "Cleanup requires verified DoD")
        worktree = directory / "worktrees" / data["worktree"]
        source = read_text(instance / "GOAL.md", 4096)
        require(digest(source) == data["goal_sha"], "GOAL changed after provisioning")
        goal = parse_goal(source)
        require(git(root, "rev-parse", data["branch"]).strip() == data["head"],
                "Branch no longer points at the verified commit")
        if data["phase"] == "VERIFIED" or worktree.exists():
            require(clean_head(worktree, data["branch"], root) == data["head"], "Verified checkout changed")
        if data["phase"] == "VERIFIED":
            require(bool(args.lesson_trigger) == bool(args.lesson_action),
                    "Supply both lesson trigger and lesson action")
            trigger = args.lesson_trigger or f'Validating a goal like {data["id"]}'
            action = args.lesson_action or f"Reproduce the pinned checks and review {report.name}."
            entry(data["id"], goal["labels"][0], trigger, action)
            data.update(phase="FINALIZING", lesson={"trigger": trigger, "action": action})
            persist(instance, data)
        else:
            require(not args.lesson_trigger and not args.lesson_action,
                    "Resume cleanup with the lesson already saved in the checkpoint")
        checks = [
            f'- `{key}`: {data["metrics"][key]} ({rule["op"]} {rule["value"]}) ✓'
            for key, rule in sorted(goal["criteria"].items())
        ]
        template = Template(read_text(TEMPLATES / "REPORT.template.md", 4096))
        atomic_write(report, template.substitute(
            report_id=report.stem, goal_id=data["id"], objective=goal["objective"],
            branch=data["branch"], base=data["base"], head=data["head"],
            rounds=data["round"], verifier=goal["verifier"],
            checks="\n".join(checks), summary=data["view"]["summary"],
        ))
        add(directory, data["id"], goal["labels"][0], **data["lesson"])
        if worktree.exists():
            git(root, "worktree", "remove", str(worktree))
        (instance / "soul.md").unlink(missing_ok=True)
        data["phase"] = "DISPOSED"
        persist(instance, data)
        print(f"REPORT | file={report.relative_to(root)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(main))
