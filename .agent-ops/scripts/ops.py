"""Shared filesystem, Git and adapter primitives for the local orchestrator."""

import contextlib
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time

TEMPLATES = Path(__file__).resolve().parent.parent / "templates"
GOAL_ID = re.compile(r"GOAL-[0-9]{3,12}")
LABEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,47}")
ERROR_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,47}")
MAX_STATE_BYTES = 2048
MAX_OUTPUT = 8192
MAX_TOTAL_ROUNDS = 50


class OpsError(Exception):
    """Invalid input or an operation that requires intervention."""


def require(condition, message):
    if not condition:
        raise OpsError(message)


def compact_text(value, limit=160):
    return (
        isinstance(value, str) and bool(value.strip())
        and len(value.encode("utf-8")) <= limit
        and len(value.splitlines()) == 1 and all(char.isprintable() for char in value)
    )


def read_text(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, f"File exceeds {limit} bytes: {path.name}")
    return raw.decode("utf-8")


def atomic_write(path, content):
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def save_json(path, value):
    atomic_write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


@contextlib.contextmanager
def locked(path):
    with path.open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise OpsError(f"Another operation holds {path.name}; retry shortly") from error
        yield stream.fileno()


def git(path, *args, pass_fds=()):
    try:
        completed = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=path, capture_output=True, check=True, timeout=30, pass_fds=pass_fds,
        )
    except subprocess.CalledProcessError as error:
        raise OpsError(error.stderr.decode(errors="replace").strip()
                       or f"Git failed: {args[0]} (exit {error.returncode})") from error
    return completed.stdout.decode("utf-8")


def clean_head(worktree, branch, root, *, include_ignored=False):
    require(worktree.is_dir(), "Expected worktree is missing")
    expected_ref = f"refs/heads/{branch}" if branch is not None else "HEAD"
    require(git(worktree, "rev-parse", "--show-toplevel").rstrip("\n") == str(worktree)
            and git(worktree, "rev-parse", "--symbolic-full-name", "HEAD").strip() == expected_ref,
            "Unexpected worktree or branch")
    common = (worktree / git(worktree, "rev-parse", "--git-common-dir").rstrip("\n")).resolve()
    expected = (root / git(root, "rev-parse", "--git-common-dir").rstrip("\n")).resolve()
    require(common == expected, "Worktree belongs to a different repository")
    flags = ("--ignored",) if include_ignored else ()
    require(not git(worktree, "status", "--porcelain", "--untracked-files=all", *flags),
            "Dirty worktree")
    return git(worktree, "rev-parse", "HEAD").strip()


def runtime(repo):
    root = Path(git(repo, "rev-parse", "--show-toplevel").rstrip("\n"))
    path = root / ".agent-ops" / "runtime"
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    for name in ("runs", "worktrees", "archive"):
        (path / name).mkdir(exist_ok=True)
    return root, path


def run_path(repo, run):
    require(GOAL_ID.fullmatch(run), "Expected run ID GOAL-NNN")
    root, directory = runtime(repo)
    instance = directory / "runs" / run
    require(instance.is_dir(), f"Unknown run: {run}")
    return root, directory, instance


def checkpoint(instance):
    return json.loads(read_text(instance / "run.json", 16384))


def snapshot(data):
    view = data["view"]
    return (
        f'# STATE — {data["id"]}\n'
        f'- Phase: {data["phase"]}\n'
        f'- Round: {data["round"]}/{data["limit"]}\n'
        f'- Verified baseline: {data["head"]}\n'
        f'- Candidate: {data.get("candidate") or "none"}\n'
        f'- Progress: {view["summary"]}\n'
        f'- Next: {view["next"]}\n'
        f'- Error: {data["failure"] or "none"} ({data["streak"]} consecutive)\n'
        f'- Metrics: {json.dumps(data["metrics"], sort_keys=True)}\n'
        f'- Approval guidance: {data["guidance"] or "none"}\n'
    )


def persist(instance, data):
    state = snapshot(data)
    require(len(state.splitlines()) <= 20 and len(state.encode()) <= MAX_STATE_BYTES,
            "STATE exceeds 20 lines or 2048 UTF-8 bytes")
    save_json(instance / "run.json", data)
    atomic_write(instance / "STATE.md", state)


def relative_path(value):
    if not compact_text(value, 240):
        return False
    path = PurePosixPath(value)
    return not path.is_absolute() and path.as_posix() == value and all(
        part not in (".", "..", ".git", ".agent-ops") for part in path.parts
    ) and bool(path.parts)


def number(value):
    return type(value) in (int, float) and -1e15 <= value <= 1e15 and math.isfinite(value)


def parse_goal(source):
    settings = re.findall(r"(?ms)^\x60{3}json\n(.*?)^\x60{3}[ \t]*$", source)
    require(len(settings) == 1, "GOAL must contain exactly one fenced JSON specification")
    goal = json.loads(settings[0])
    fields = {"id", "objective", "labels", "allowed_paths", "verifier", "criteria",
              "max_rounds", "repeat_limit", "timeout_seconds"}
    require(isinstance(goal, dict) and set(goal) == fields, "Invalid GOAL fields")
    require(isinstance(goal["id"], str) and GOAL_ID.fullmatch(goal["id"]), "Invalid goal ID")
    require(compact_text(goal["objective"], 240), "Invalid objective")
    for field, low, high in (("max_rounds", 1, MAX_TOTAL_ROUNDS),
                             ("repeat_limit", 2, 10), ("timeout_seconds", 1, 600)):
        require(type(goal[field]) is int and low <= goal[field] <= high, f"Invalid {field}")
    paths = goal["allowed_paths"]
    require(type(paths) is list and 1 <= len(paths) <= 16 and all(map(relative_path, paths)),
            "Invalid allowed_paths")
    labels = goal["labels"]
    require(type(labels) is list and 1 <= len(labels) <= 8 and all(
        isinstance(label, str) and LABEL.fullmatch(label) for label in labels
    ), "Invalid labels")
    require(relative_path(goal["verifier"]) and goal["verifier"].endswith(".py"),
            "Expected a repository-relative Python verifier")
    criteria = goal["criteria"]
    require(type(criteria) is dict and 1 <= len(criteria) <= 8, "Expected 1–8 metrics")
    for key, rule in criteria.items():
        require(LABEL.fullmatch(key) and isinstance(rule, dict) and set(rule) == {"op", "value"}
                and rule["op"] in ("<=", ">=", "==") and number(rule["value"]),
                f"Invalid metric rule: {key}")
    return goal


def digest(contents):
    return hashlib.sha256(contents.encode("utf-8")).hexdigest()


def command(value):
    require(type(value) is list and 1 <= len(value) <= 32
            and all(isinstance(item, str) and item and "\0" not in item for item in value),
            "Adapter command must be a JSON array of executable and arguments")
    return value


def adapter_object(output):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def finite_float(source):
        value = float(source)
        if not math.isfinite(value):
            raise ValueError("Non-finite JSON number")
        return value

    def invalid_constant(_source):
        raise ValueError("Invalid JSON constant")

    result = json.loads(output.decode("utf-8"), object_pairs_hook=unique_object,
                        parse_float=finite_float, parse_constant=invalid_constant)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    # Reject escaped, unpaired surrogates anywhere in the response.
    json.dumps(result, ensure_ascii=False).encode("utf-8")
    return result


def adapter(argv, payload, cwd, timeout, *, pass_fds=()):
    """Run one process group with bounded output and an isolated invocation."""
    environment = {"PATH": os.defpath, "LANG": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1",
                   "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
                   "GIT_CONFIG_GLOBAL": os.devnull}
    with tempfile.TemporaryFile() as request:
        request.write(json.dumps(payload).encode())
        request.seek(0)
        deadline = time.monotonic() + timeout
        try:
            process = subprocess.Popen(
                argv, cwd=cwd, env=environment, stdin=request, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, start_new_session=True, pass_fds=pass_fds,
            )
        except OSError:
            return "LAUNCH_ERROR", None
        with process, selectors.DefaultSelector() as monitor:
            try:
                monitor.register(process.stdout, selectors.EVENT_READ)
                output = bytearray()
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not monitor.select(remaining):
                        return "TIMEOUT", None
                    chunk = os.read(process.stdout.fileno(), 4096)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_OUTPUT:
                        return "OUTPUT_LIMIT", None
                status = process.wait(timeout=max(0, deadline - time.monotonic()))
                if status:
                    return f"EXIT_{status}".replace("-", "SIGNAL_"), None
                try:
                    result = adapter_object(output)
                except (ValueError, UnicodeError, RecursionError):
                    return "INVALID_JSON", None
                return None, result
            except subprocess.TimeoutExpired:
                return "TIMEOUT", None
            finally:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)


def cli(main):
    try:
        return main()
    except (OpsError, OSError, ValueError, RecursionError, subprocess.TimeoutExpired) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
