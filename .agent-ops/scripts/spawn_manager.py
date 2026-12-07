#!/usr/bin/env python3
"""Compile a Manager persona and provision a dedicated Git worktree."""

import argparse
from pathlib import Path
from string import Template

from lessons import relevant
from ops import (
    LABEL, TEMPLATES, atomic_write, checkpoint, clean_head, cli, digest, git, locked, parse_goal,
    persist, read_text, require, runtime,
)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--goal", type=Path, required=True)
    parser.add_argument("--worktree", help="Optional worktree name, defaults to the lower-case goal ID")
    args = parser.parse_args()
    source = read_text(args.goal, 4096)
    goal = parse_goal(source)
    root, directory = runtime(args.repo)
    instance = directory / "runs" / goal["id"]
    name = args.worktree or goal["id"].lower()
    require(LABEL.fullmatch(name), "Invalid worktree name")
    worktree = directory / "worktrees" / name
    branch = f'agent-ops/{goal["id"]}'
    with locked(directory / "factory.lock"):
        if instance.exists() and (instance / "run.json").exists():
            data = checkpoint(instance)
            require(data["phase"] == "PROVISIONING" and data["goal_sha"] == digest(source)
                    and data["worktree"] == name and data["branch"] == branch,
                    "Run ID already exists; issue a new GOAL ID")
        else:
            base = git(root, "rev-parse", "HEAD").strip()
            git(root, "cat-file", "-e", f'{base}:{goal["verifier"]}')
            require(not worktree.exists() and not git(root, "branch", "--list", branch),
                    "Requested worktree or branch already exists")
            instance.mkdir(exist_ok=True, mode=0o700)
            data = {
                "id": goal["id"], "goal_sha": digest(source), "worktree": name,
                "branch": branch, "head": base, "base": base, "candidate": None,
                "phase": "PROVISIONING", "round": 0, "limit": goal["max_rounds"],
                "failure": None, "streak": 0, "metrics": {}, "gate": None,
                "guidance": "", "view": {"summary": "Goal accepted", "next": "Dispatch one task"},
            }
            persist(instance, data)
        with locked(directory / "lessons.lock"):
            selected = relevant(directory, goal["labels"])
        persona = Template(read_text(TEMPLATES / "soul.template.md", 4096)).substitute(
            goal_id=goal["id"], objective=goal["objective"], lessons=selected,
        )
        require(len(persona.encode()) <= 4096, "Compiled persona exceeds 4096 bytes")
        atomic_write(instance / "GOAL.md", source)
        atomic_write(instance / "soul.md", persona)
        if not worktree.exists():
            if git(root, "branch", "--list", branch):
                require(git(root, "rev-parse", branch).strip() == data["base"],
                        "Provisioning branch diverged; inspect it before retrying")
                git(root, "worktree", "add", str(worktree), branch)
            else:
                git(root, "worktree", "add", "-b", branch, str(worktree), data["base"])
        require(clean_head(worktree, branch, root) == data["base"],
                "Provisioned worktree differs from the expected clean checkout")
        data.update(phase="READY", candidate=None)
        persist(instance, data)
    print(f'RUN | goal={instance.relative_to(root) / "GOAL.md"} | worktree={name}')
    return 0


if __name__ == "__main__":
    raise SystemExit(cli(main))
