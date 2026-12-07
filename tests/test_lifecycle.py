"""Integration checks for durable gates and the Git lifecycle."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".agent-ops" / "scripts"
EXAMPLE = ROOT / "examples" / "sample-goal-latency"
sys.path[:0] = [str(SCRIPTS), str(EXAMPLE)]

from demo import seed
import cleanup_manager
import lessons
import run_stateless_loop
from lessons import add, relevant
from ops import OpsError, adapter, git


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name).resolve()
        self.repo = self.temp / "repo"
        self.runtime = self.repo / ".agent-ops" / "runtime"
        self.instance = self.runtime / "runs" / "GOAL-012"
        self.worktree = self.runtime / "worktrees" / "wt-latency"
        self.goal = self.temp / "GOAL-012.md"
        self.goal.write_text((EXAMPLE / self.goal.name).read_text())
        self.fixture = [sys.executable, str(EXAMPLE / "adapters.py")]
        seed(self.repo)

    def invoke(self, script, *args, code=0):
        result = subprocess.run(
            [sys.executable, str(SCRIPTS / script), "--repo", str(self.repo), *args],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result

    def spawn(self, goal=None, worktree="wt-latency"):
        self.invoke("spawn_manager.py", "--goal", str(goal or self.goal), "--worktree", worktree)

    def loop(self, *args, code=0, manager=None, worker=None, run="GOAL-012"):
        return self.invoke(
            "run_stateless_loop.py", "--run", run,
            "--manager", json.dumps(manager or [*self.fixture, "manager"]),
            "--worker", json.dumps(worker or [*self.fixture, "worker"]),
            *args, code=code,
        )

    def state(self):
        return json.loads((self.instance / "run.json").read_text())

    def cleanup(self, *args, code=0, run="GOAL-012"):
        self.invoke("cleanup_manager.py", "--run", run, *args, code=code)

    def approve(self, gate, *args, code=0):
        return self.loop("--approve", gate["id"], "--reviewed-sha", gate["reviewed_sha"],
                         "--note", "Reviewed fixture candidate.", *args, code=code)

    def commit_mode(self, mode):
        (self.worktree / "serving.json").write_text(json.dumps({"mode": mode}) + "\n")
        git(self.worktree, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-m", f"Use {mode} serving", "--", "serving.json")
        return git(self.worktree, "rev-parse", "HEAD").strip()

    def test_verified_lifecycle_preserves_evidence_and_branch(self):
        self.spawn()
        result = self.loop()
        self.assertIn("VERIFY/DOD_UNMET/correctness_pct,p95_ms", result.stdout)
        self.assertEqual(self.state()["metrics"], {"correctness_pct": 100, "p95_ms": 111})
        self.assertEqual(self.state()["round"], 2)
        self.cleanup()
        self.cleanup()
        self.assertEqual(self.state()["phase"], "DISPOSED")
        self.assertFalse(self.worktree.exists())
        self.assertFalse((self.instance / "soul.md").exists())
        self.assertIn("111", (self.instance / "REPORT-012.md").read_text())
        sha = subprocess.check_output(
            ["git", "rev-parse", "agent-ops/GOAL-012"], cwd=self.repo, text=True,
        ).strip()
        self.assertEqual(sha, self.state()["head"])
        self.assertLessEqual(len((self.instance / "STATE.md").read_text().splitlines()), 20)

    def test_breaker_and_human_approval(self):
        self.spawn()
        worker = [sys.executable, "-c",
                  'from pathlib import Path; import json,sys; p=json.load(sys.stdin); '
                  'Path(p["snapshot"]).write_text("# STATE\\n- Progress: Blocked.\\n- Next: Retry.\\n"); '
                  'print(json.dumps({"status":"failed","error":"FIXTURE_BLOCKED"}))']
        self.loop(worker=worker, code=2)
        paused = self.state()
        self.assertEqual(paused["round"], 2)
        self.assertEqual(paused["streak"], 2)
        self.assertIn("Circuit breaker", paused["gate"]["reason"])
        self.loop(code=2)
        self.assertEqual(self.state(), paused)
        self.approve(dict(paused["gate"], id="stale"), code=1)
        self.approve(paused["gate"])
        self.loop()
        self.assertEqual(self.state()["phase"], "VERIFIED")
        self.assertEqual(self.state()["round"], 4)

    def test_max_rounds_persists_and_requires_budget_extension(self):
        self.goal.write_text(self.goal.read_text().replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        self.loop(code=2)
        paused = self.state()
        gate = paused["gate"]
        self.assertEqual(gate["reason"], "Maximum rounds reached")
        self.assertEqual(paused["head"], paused["base"])
        self.assertNotEqual(paused["candidate"], paused["base"])
        self.assertEqual(gate["reviewed_sha"], paused["candidate"])
        self.approve(gate, code=1)
        self.approve(gate, "--extra-rounds", "50", code=1)
        self.approve(gate, "--extra-rounds", "2")
        self.loop()
        self.assertEqual(self.state()["phase"], "VERIFIED")
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD^").strip(), paused["candidate"])

    def test_interrupted_round_and_rejection(self):
        self.spawn()
        data = self.state()
        data.update(phase="RUNNING", round=1)
        (self.instance / "run.json").write_text(json.dumps(data))
        self.loop(code=2)
        paused = self.state()
        self.assertEqual(paused["round"], 1)
        self.assertIn("Interrupted", paused["gate"]["reason"])
        self.loop("--reject", paused["gate"]["id"], "--note", "Review the task scope.")
        self.approve(paused["gate"], code=1)
        self.cleanup(code=1)
        self.assertEqual(self.state()["phase"], "REJECTED")
        self.assertTrue(self.worktree.exists())

    def test_scope_violation_preserves_candidate_for_review(self):
        self.spawn()
        worker = [sys.executable, "-c", """
from pathlib import Path
import subprocess
Path('verify.py').write_text('# modified verifier')
subprocess.run(['git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-m', 'Out of scope', '--', 'verify.py'], check=True)
"""]
        self.loop(worker=worker, code=2)
        gate = self.state()["gate"]
        self.assertIn("Path outside goal scope", gate["reason"])
        self.approve(gate, code=1)
        self.cleanup(code=1)
        self.assertTrue(self.worktree.exists())

    def test_pinned_verifier_survives_candidate_verifier_change(self):
        goal = self.goal.read_text().replace('["serving.json"]', '["serving.json", "verify.py"]')
        self.goal.write_text(goal.replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        worker = [sys.executable, "-c", """
from pathlib import Path
import json, subprocess, sys
import hashlib
request = json.load(sys.stdin)
Path("verify.py").write_text("print(" + repr(json.dumps({"p95_ms": 1, "correctness_pct": 100})) + ")")
subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", "Change verifier", "--", "verify.py"],
               check=True, stdout=subprocess.DEVNULL)
state = b"# STATE\\n- Progress: Replaced verifier.\\n- Next: Check.\\n"
Path(request["snapshot"]).write_bytes(state)
commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
print(json.dumps({"status": "done", "version": request["version"], "task_id": request["task_id"],
                  "commit": commit, "state_sha256": hashlib.sha256(state).hexdigest()}))
"""]
        self.loop(worker=worker, code=2)
        self.assertEqual(self.state()["metrics"]["p95_ms"], 180)
        self.assertEqual(self.state()["failure"], "VERIFY/DOD_UNMET/p95_ms")

    def test_manager_starts_with_only_three_files(self):
        self.spawn()
        manager = [sys.executable, "-c",
                   "from pathlib import Path; import json; "
                   "assert sorted(p.name for p in Path('.').iterdir()) == "
                   "['GOAL.md','STATE.md','soul.md']; "
                   "print(json.dumps({'escalate':'Confirm baseline'}))"]
        self.loop(manager=manager, code=2)
        self.assertEqual(self.state()["gate"]["reason"], "Confirm baseline")

    def assert_worker_commit_requires_review(self, ending, failure):
        self.spawn()
        worker = [sys.executable, "-c", """
from pathlib import Path
import json, runpy, sys
request = json.load(sys.stdin)
result = runpy.run_path(sys.argv[1])["worker"](request)
""" + ending, str(EXAMPLE / "adapters.py")]
        self.loop(worker=worker, code=2)
        paused = self.state()
        actual = git(self.worktree, "rev-parse", "HEAD").strip()
        self.assertNotEqual(actual, paused["base"])
        self.assertEqual(paused["gate"]["reviewed_sha"], actual)
        self.assertEqual(paused["head"], paused["base"])
        self.assertIsNone(paused["candidate"])
        self.assertEqual(paused["failure"], f"WORKER/{failure}")
        self.assertEqual(paused["metrics"], {})
        self.assertEqual(paused["view"]["summary"], "Goal accepted")
        self.assertEqual(paused["round"], 1)
        self.loop(code=2)
        self.assertEqual(self.state(), paused)
        self.cleanup(code=1)

    def test_failed_status_after_commit_is_gated(self):
        self.assert_worker_commit_requires_review(
            'print(\'{"status":"failed","error":"FIXTURE_BLOCKED"}\')', "FIXTURE_BLOCKED")

    def test_failed_exit_after_commit_is_gated(self):
        self.assert_worker_commit_requires_review("sys.exit(7)", "EXIT_7")

    def test_invalid_response_after_commit_is_gated(self):
        self.assert_worker_commit_requires_review("print('{}')", "INVALID_RESULT")

    def test_incomplete_worker_state_after_commit_is_gated(self):
        self.assert_worker_commit_requires_review(
            'Path(request["snapshot"]).write_text("# STATE\\n- Progress: Missing next.\\n")\n'
            'print(json.dumps(result))', "INVALID_STATE")

    def test_legacy_done_without_submission_identity_is_gated(self):
        self.assert_worker_commit_requires_review('print(\'{"status":"done"}\')', "INVALID_RESULT")

    def test_worker_protocol_version_must_match(self):
        self.assert_worker_commit_requires_review(
            'print(json.dumps(dict(result, version=True)))', "INVALID_VERSION")

    def test_worker_task_id_must_match(self):
        self.assert_worker_commit_requires_review(
            'print(json.dumps(dict(result, task_id="previous-task")))', "TASK_MISMATCH")

    def test_worker_commit_must_be_full_sha(self):
        self.assert_worker_commit_requires_review(
            'print(json.dumps(dict(result, commit=result["commit"][:12])))', "COMMIT_MISMATCH")

    def test_worker_state_must_match_submission_digest(self):
        self.assert_worker_commit_requires_review(
            'Path(request["snapshot"]).write_text("# STATE\\n- Progress: Other task.\\n- Next: Check.\\n")\n'
            'print(json.dumps(result))', "STATE_MISMATCH")

    def test_worker_submission_on_wrong_branch_is_gated(self):
        self.spawn()
        worker = [sys.executable, "-c", """
import json, runpy, subprocess, sys
result = runpy.run_path(sys.argv[1])["worker"](json.load(sys.stdin))
subprocess.run(["git", "checkout", "-qb", "other-branch"], check=True)
print(json.dumps(result))
""", str(EXAMPLE / "adapters.py")]
        self.loop(worker=worker, code=2)
        paused = self.state()
        self.assertIn("Unexpected worktree or branch", paused["gate"]["reason"])
        self.assertIsNone(paused["gate"]["reviewed_sha"])
        self.assertEqual(paused["head"], paused["base"])
        self.assertIsNone(paused["candidate"])
        self.assertEqual(paused["metrics"], {})

    def test_worker_commit_replacement_after_approval_cannot_publish_evidence(self):
        self.spawn()
        self.loop(manager=[sys.executable, "-c", 'print(\'{"escalate":"Review before work"}\')'], code=2)
        gate = self.state()["gate"]
        self.approve(gate)
        ready = self.state()
        worker = [sys.executable, "-c", """
from pathlib import Path
import json, runpy, subprocess, sys

request = json.load(sys.stdin)
result = runpy.run_path(sys.argv[1])["worker"](request)
Path(sys.argv[2]).write_text(result["commit"])
subprocess.run([sys.executable, "-c", '''
from pathlib import Path
import subprocess
subprocess.run(["git", "reset", "--hard", "HEAD^"], check=True, stdout=subprocess.DEVNULL)
Path("serving.json").write_text('{"mode":"cache"}')
subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", "Replace worker commit", "--", "serving.json"],
               check=True, stdout=subprocess.DEVNULL)
'''], check=True)
print(json.dumps(result))
""", str(EXAMPLE / "adapters.py"), str(self.temp / "submitted")]
        self.loop(worker=worker, code=2)
        paused = self.state()
        replacement = git(self.worktree, "rev-parse", "HEAD").strip()
        self.assertNotEqual(replacement, (self.temp / "submitted").read_text())
        self.assertEqual(git(self.worktree, "rev-parse", "HEAD^").strip(), gate["reviewed_sha"])
        self.assertEqual(paused["gate"]["reviewed_sha"], replacement)
        self.assertNotEqual(paused["gate"]["id"], gate["id"])
        self.assertEqual(paused["failure"], "WORKER/COMMIT_MISMATCH")
        for field in ("head", "candidate", "view", "metrics"):
            self.assertEqual(paused[field], ready[field], field)
        self.cleanup(code=1)
        self.assertFalse((self.instance / "REPORT-012.md").exists())

    def test_prior_metrics_survive_manager_and_worker_failures(self):
        self.goal.write_text(self.goal.read_text().replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        self.loop(code=2)
        previous = self.state()
        self.assertEqual(previous["metrics"], {"correctness_pct": 99, "p95_ms": 140})
        self.approve(previous["gate"], "--extra-rounds", "4")
        self.loop(manager=[sys.executable, "-c", "raise SystemExit(7)"], code=2)
        blocked = self.state()
        self.assertEqual(blocked["failure"], "MANAGER/EXIT_7")
        self.assertEqual(blocked["metrics"], previous["metrics"])
        self.approve(blocked["gate"])
        worker = [sys.executable, "-c", """
import json, runpy, sys
runpy.run_path(sys.argv[1])["worker"](json.load(sys.stdin))
raise SystemExit(7)
""", str(EXAMPLE / "adapters.py")]
        self.loop(worker=worker, code=2)
        paused = self.state()
        self.assertEqual(paused["failure"], "WORKER/EXIT_7")
        self.assertNotEqual(paused["gate"]["reviewed_sha"], previous["candidate"])
        for field in ("head", "candidate", "view", "metrics"):
            self.assertEqual(paused[field], previous[field], field)
        self.approve(paused["gate"])
        self.assertEqual(self.state()["candidate"], paused["gate"]["reviewed_sha"])
        self.assertEqual(self.state()["metrics"], {})

    def test_verifier_reads_pinned_snapshot_and_live_drift_discards_evidence(self):
        self.goal.write_text(self.goal.read_text().replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        self.loop(code=2)
        previous = self.state()
        self.approve(previous["gate"], "--extra-rounds", "3")
        snapshots = []

        def change_live_checkout(argv, request, cwd, timeout):
            if "commit" not in request:
                return adapter(argv, request, cwd, timeout)
            snapshot = Path(request["worktree"])
            snapshots.append(snapshot)
            self.assertNotEqual(snapshot, self.worktree)
            self.assertEqual(git(snapshot, "rev-parse", "HEAD").strip(), request["commit"])
            self.assertEqual(git(snapshot, "rev-parse", "--symbolic-full-name", "HEAD").strip(), "HEAD")
            self.commit_mode("batch")
            error, metrics = adapter(argv, request, cwd, timeout)
            self.assertIsNone(error)
            self.assertEqual(metrics, {"correctness_pct": 100, "p95_ms": 111})
            return error, metrics

        args = ["run_stateless_loop.py", "--repo", str(self.repo), "--run", "GOAL-012",
                "--manager", json.dumps([*self.fixture, "manager"]),
                "--worker", json.dumps([*self.fixture, "worker"])]
        with patch.object(sys, "argv", args), \
                patch.object(run_stateless_loop, "adapter", side_effect=change_live_checkout):
            self.assertEqual(run_stateless_loop.main(), 2)
        paused = self.state()
        self.assertEqual(paused["failure"], "VERIFY/CHECKOUT_CHANGED")
        self.assertEqual(len(snapshots), 1)
        self.assertFalse(snapshots[0].exists())
        self.assertNotIn(str(snapshots[0]), git(self.repo, "worktree", "list", "--porcelain"))
        for field in ("head", "candidate", "view", "metrics"):
            self.assertEqual(paused[field], previous[field], field)
        self.cleanup(code=1)
        self.assertFalse((self.instance / "REPORT-012.md").exists())

    def test_approval_requires_new_gate_after_reviewed_sha_changes(self):
        self.spawn()
        manager = [sys.executable, "-c", 'print(\'{"escalate":"Review this commit"}\')']
        self.loop(manager=manager, code=2)
        paused = self.state()
        original = paused["gate"]
        self.loop("--approve", original["id"], "--note", "Missing SHA.", code=1)
        self.approve(dict(original, reviewed_sha=original["reviewed_sha"][:12]), code=1)
        head = self.commit_mode("batch")
        self.approve(original, code=1)
        self.approve(dict(original, reviewed_sha=head), code=1)
        self.assertEqual(self.state(), paused)
        output = self.loop("--refresh-gate", original["id"], code=2)
        fresh = self.state()["gate"]
        self.assertNotEqual(original["id"], fresh["id"])
        self.assertEqual(fresh["reviewed_sha"], head)
        self.assertIn(f"review_sha={head}", output.stdout)
        self.approve(dict(fresh, id=original["id"]), code=1)
        self.loop("--refresh-gate", original["id"], code=1)
        self.approve(fresh)
        ready = self.state()
        self.assertEqual(ready["head"], paused["base"])
        self.assertEqual(ready["candidate"], head)
        self.assertEqual(ready["phase"], "READY")
        self.approve(fresh, code=1)

    def test_approval_requires_expected_clean_worktree(self):
        self.spawn()
        self.loop(manager=[sys.executable, "-c", 'print(\'{"escalate":"Review"}\')'], code=2)
        paused = self.state()
        gate = paused["gate"]
        untracked = self.worktree / "untracked.txt"
        untracked.touch()
        self.assertIn("Dirty worktree", self.approve(gate, code=1).stderr)
        untracked.unlink()
        git(self.worktree, "checkout", "-b", "wrong-branch")
        self.assertIn("Unexpected worktree or branch", self.approve(gate, code=1).stderr)
        git(self.worktree, "checkout", paused["branch"])
        self.assertEqual(self.state(), paused)
        self.approve(gate)

    def test_approval_rejects_unrelated_repository_at_expected_path(self):
        self.spawn()
        self.loop(manager=[sys.executable, "-c", 'print(\'{"escalate":"Review"}\')'], code=2)
        paused = self.state()
        gate = paused["gate"]
        original = self.temp / "original-checkout"
        git(self.repo, "worktree", "move", str(self.worktree), str(original))
        git(self.temp, "init", "-q", "-b", paused["branch"], str(self.worktree))
        objects = self.worktree / ".git" / "objects" / "info" / "alternates"
        objects.write_text(str(self.repo / ".git" / "objects") + "\n")
        git(self.worktree, "reset", "--hard", gate["reviewed_sha"])
        self.assertIn("Worktree belongs to a different repository", self.approve(gate, code=1).stderr)
        self.assertEqual(self.state(), paused)

    def test_reconciled_dirty_checkout_requires_a_new_gate(self):
        self.spawn()
        worker = [sys.executable, "-c", 'from pathlib import Path; Path("dirty").touch()']
        self.loop(worker=worker, code=2)
        paused = self.state()
        self.assertIsNone(paused["gate"]["reviewed_sha"])
        self.loop("--refresh-gate", paused["gate"]["id"], code=1)
        (self.worktree / "dirty").unlink()
        self.approve(dict(paused["gate"], reviewed_sha=paused["head"]), code=1)
        self.loop("--refresh-gate", paused["gate"]["id"], code=2)
        self.approve(self.state()["gate"])

    def test_legacy_unverified_head_requires_fresh_review(self):
        self.spawn()
        legacy = self.state()
        legacy.pop("candidate")
        legacy.update(head=self.commit_mode("batch"), round=1)
        (self.instance / "run.json").write_text(json.dumps(legacy))
        self.loop(code=2)
        paused = self.state()
        self.assertEqual(paused["round"], 1)
        self.assertEqual(paused["head"], legacy["base"])
        self.assertIsNone(paused["candidate"])
        self.assertEqual(paused["gate"]["reviewed_sha"], legacy["head"])
        self.approve(paused["gate"])

    def test_cleanup_resume_keeps_newer_lesson_active(self):
        self.spawn()
        self.loop()
        args = ["cleanup_manager.py", "--repo", str(self.repo), "--run", "GOAL-012"]

        def interrupt_removal(path, *command):
            if command[:2] == ("worktree", "remove"):
                raise OpsError("Fixture interrupted removal")
            return git(path, *command)

        with patch.object(sys, "argv", [*args, "--lesson-trigger", "Same trigger",
                                        "--lesson-action", "Older action"]), \
                patch.object(cleanup_manager, "git", side_effect=interrupt_removal):
            with self.assertRaisesRegex(OpsError, "Fixture interrupted removal"):
                cleanup_manager.main()
        self.assertEqual(self.state()["phase"], "FINALIZING")
        self.assertTrue(self.worktree.exists())
        self.assertIn("Older action", relevant(self.runtime, ["latency"]))

        newer_goal = self.temp / "GOAL-013.md"
        newer_goal.write_text(self.goal.read_text().replace("GOAL-012", "GOAL-013"))
        self.spawn(newer_goal, "wt-newer")
        self.loop(run="GOAL-013")
        self.cleanup("--lesson-trigger", "same trigger", "--lesson-action", "Newer action",
                     run="GOAL-013")
        active = self.runtime / "RETROSPECTIVE.md"
        published = active.read_bytes()
        self.assertIn(b"Newer action", published)
        self.cleanup()
        self.cleanup()
        self.assertEqual(self.state()["phase"], "DISPOSED")
        self.assertEqual(active.read_bytes(), published)
        self.assertFalse(self.worktree.exists())
        self.assertEqual(len(list((self.runtime / "archive").glob("*.md"))), 1)

    def test_compaction_archives_overflow_and_superseded_lessons(self):
        self.spawn()
        for index in range(14):
            add(self.runtime, f"GOAL-{index:03}", "latency", f"Trigger {index}", f"Action {index}")
        add(self.runtime, "GOAL-014", "latency", "trigger 13", "Updated action")
        active = (self.runtime / "RETROSPECTIVE.md").read_text()
        self.assertEqual(len(active.splitlines()), 26)
        self.assertLessEqual(len(active.encode()), 4096)
        self.assertIn("Updated action", active)
        self.assertNotIn("Action 13", active)
        self.assertEqual(len(list((self.runtime / "archive").glob("*.md"))), 3)
        selected = relevant(self.runtime, ["latency"])
        self.assertEqual(len(selected.splitlines()), 8)
        self.assertIn("Updated action", selected)


class ProcessTests(unittest.TestCase):
    def test_adapter_time_and_output_limits(self):
        error, _ = adapter([sys.executable, "-c", "import time; time.sleep(30)"], {}, ROOT, 1)
        self.assertEqual(error, "TIMEOUT")
        error, _ = adapter([sys.executable, "-c", "print('x'*9000)"], {}, ROOT, 5)
        self.assertEqual(error, "OUTPUT_LIMIT")


class LessonRecoveryTests(unittest.TestCase):
    def test_partial_publication_recovers_before_next_run(self):
        for boundary in ("archive", "RETROSPECTIVE.md", "receipt"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                (directory / "archive").mkdir()
                add(directory, "GOAL-010", "latency", "Shared trigger", "Initial action")
                older = (directory, "GOAL-012", "latency", "Shared trigger", "Older action")
                newer = (directory, "GOAL-013", "latency", "shared trigger", "Newer action")
                write = lessons.atomic_write

                def interrupt_write(path, content):
                    if boundary in (path.name, path.parent.name):
                        raise OSError("Fixture interrupted publication")
                    write(path, content)

                if boundary == "receipt":
                    # Intercept only the pending-to-receipt rename, after both projections.
                    replace = lessons.os.replace

                    def interrupt_receipt(source, destination):
                        if Path(source).name == "pending.md":
                            raise OSError("Fixture interrupted publication")
                        replace(source, destination)

                    interruption = patch.object(lessons.os, "replace", side_effect=interrupt_receipt)
                else:
                    interruption = patch.object(lessons, "atomic_write", side_effect=interrupt_write)
                with interruption, self.assertRaisesRegex(OSError, "Fixture interrupted publication"):
                    add(*older)
                self.assertTrue((directory / "lesson-publications" / "pending.md").exists())
                add(*newer)
                active = directory / "RETROSPECTIVE.md"
                published = active.read_bytes()
                self.assertIn(b"Newer action", published)
                archived = list((directory / "archive").glob("*.md"))
                self.assertEqual(len(archived), 2)
                self.assertTrue(any("Older action" in path.read_text() for path in archived))
                add(*older)
                self.assertEqual(active.read_bytes(), published)
                self.assertFalse((directory / "lesson-publications" / "pending.md").exists())


if __name__ == "__main__":
    unittest.main()
