"""Track and recover the detached worktree owned by one verification round."""

import os
import re
import uuid

from ops import atomic_write, clean_head, git, locked, persist, read_text, require


def snapshot_lock(instance, *, existing=False):
    path = instance / "verification.lock"
    require(not path.is_symlink() and (path.is_file() or (not existing and not path.exists())),
            "Verification lock ownership is unclear")
    return locked(path)


def snapshot_paths(root, instance, data, owner):
    require(isinstance(owner, dict) and set(owner) == {"run", "round", "commit", "token", "lock"}
            and owner["run"] == data["id"] == instance.name
            and type(owner["round"]) is int and owner["round"] == data["round"] > 0
            and isinstance(owner["token"], str) and re.fullmatch(r"[0-9a-f]{32}", owner["token"])
            and isinstance(owner["commit"], str)
            and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", owner["commit"])
            and isinstance(owner["lock"], str) and re.fullmatch(r"[0-9]+:[0-9]+", owner["lock"]),
            "Verification checkpoint ownership is unclear")
    checkout = instance / f'verify-{owner["round"]}-{owner["token"]}'
    common = (root / git(root, "rev-parse", "--git-common-dir").rstrip("\n")).resolve()
    registration = common / "worktrees" / checkout.name
    require(checkout.resolve() == checkout and registration.resolve() == registration,
            "Verification worktree or registration path has changed")
    return checkout, registration


def owned_file(path, limit):
    require(path.is_file() and not path.is_symlink(), "Missing verification ownership evidence")
    return read_text(path, limit)


def check_registration(checkout, registration, owner):
    require(registration.is_dir(), "Missing verification Git registration")
    backlink = owned_file(registration / "gitdir", 8192).rstrip("\n")
    require((registration / backlink).resolve() == checkout / ".git"
            and owned_file(registration / "HEAD", 256).strip() == owner["commit"],
            "Verification Git registration has changed")
    if checkout.exists():
        require(checkout.is_dir() and (checkout / ".git").is_file()
                and not (checkout / ".git").is_symlink()
                and git(checkout, "rev-parse", "--absolute-git-dir").rstrip("\n") == str(registration),
                "Verification checkout registration has changed")


def owner_label(owner):
    return f'{owner["run"]} {owner["round"]} {owner["commit"]} {owner["token"]} {owner["lock"]}'


def file_identity(stat):
    return f"{stat.st_dev}:{stat.st_ino}"


def create_snapshot(root, instance, data, commit, lease):
    require("verification" not in data, "Another verification snapshot is pending")
    owner = {
        "run": data["id"], "round": data["round"], "commit": commit,
        "token": uuid.uuid4().hex, "lock": file_identity(os.fstat(lease)),
    }
    checkout, registration = snapshot_paths(root, instance, data, owner)
    require(not checkout.exists() and not registration.exists(), "Verification path is already in use")
    data["verification"] = owner
    persist(instance, data)
    git(root, "worktree", "add", "--detach", str(checkout), commit, pass_fds=(lease,))
    check_registration(checkout, registration, owner)
    atomic_write(registration / "agent-ops-owner", f"{owner_label(owner)}\n{file_identity(checkout.stat())}\n")
    return checkout


def recover_snapshot(root, instance, data):
    if "verification" not in data:
        return
    owner = data["verification"]
    with snapshot_lock(instance, existing=True) as lease:
        checkout, registration = snapshot_paths(root, instance, data, owner)
        require(owner["lock"] == file_identity(os.fstat(lease)), "Verification lock ownership has changed")
        if checkout.exists() or registration.exists():
            check_registration(checkout, registration, owner)
            receipt = owned_file(registration / "agent-ops-owner", 512).splitlines()
            require(len(receipt) == 2 and receipt[0] == owner_label(owner)
                    and re.fullmatch(r"[0-9]+:[0-9]+", receipt[1]),
                    "Verification registration ownership is unclear")
            if checkout.exists():
                require(receipt[1] == file_identity(checkout.stat()),
                        "Verification checkout directory was replaced")
                require(clean_head(checkout, None, root, include_ignored=True) == owner["commit"],
                        "Verification checkout no longer matches the recorded commit")
            git(root, "worktree", "remove", str(checkout), pass_fds=(lease,))
        del data["verification"]
        persist(instance, data)
