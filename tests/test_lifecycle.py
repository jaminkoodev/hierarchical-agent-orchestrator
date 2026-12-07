"""Integration checks for durable gates and the Git lifecycle."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".agent-ops" / "scripts"
EXAMPLE = ROOT / "examples" / "sample-goal-latency"
sys.path[:0] = [str(SCRIPTS), str(EXAMPLE)]

from demo import seed
from lessons import add, relevant
from ops import adapter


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

    def spawn(self):
        self.invoke("spawn_manager.py", "--goal", str(self.goal), "--worktree", "wt-latency")

    def loop(self, *args, code=0, manager=None, worker=None):
        return self.invoke(
            "run_stateless_loop.py", "--run", "GOAL-012",
            "--manager", json.dumps(manager or [*self.fixture, "manager"]),
            "--worker", json.dumps(worker or [*self.fixture, "worker"]),
            *args, code=code,
        )

    def state(self):
        return json.loads((self.instance / "run.json").read_text())

    def cleanup(self, *args, code=0):
        self.invoke("cleanup_manager.py", "--run", "GOAL-012", *args, code=code)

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
        self.loop("--approve", "stale", "--note", "Try cache.", code=1)
        self.loop("--approve", paused["gate"]["id"], "--note", "Inspect batch first.")
        self.loop()
        self.assertEqual(self.state()["phase"], "VERIFIED")
        self.assertEqual(self.state()["round"], 4)

    def test_max_rounds_persists_and_requires_budget_extension(self):
        self.goal.write_text(self.goal.read_text().replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        self.loop(code=2)
        gate = self.state()["gate"]
        self.assertEqual(gate["reason"], "Maximum rounds reached")
        self.loop("--approve", gate["id"], "--note", "Try the fallback.", code=1)
        self.loop("--approve", gate["id"], "--extra-rounds", "50", "--note", "Try again.", code=1)
        self.loop("--approve", gate["id"], "--extra-rounds", "2", "--note", "Try the fallback.")
        self.loop()
        self.assertEqual(self.state()["phase"], "VERIFIED")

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
        self.loop("--approve", gate["id"], "--note", "Unexpected verifier edit.", code=1)
        self.cleanup(code=1)
        self.assertTrue(self.worktree.exists())

    def test_pinned_verifier_survives_candidate_verifier_change(self):
        goal = self.goal.read_text().replace('["serving.json"]', '["serving.json", "verify.py"]')
        self.goal.write_text(goal.replace('"max_rounds": 4', '"max_rounds": 1'))
        self.spawn()
        worker = [sys.executable, "-c", """
from pathlib import Path
import json, subprocess, sys
request = json.load(sys.stdin)
Path("verify.py").write_text("print(" + repr(json.dumps({"p95_ms": 1, "correctness_pct": 100})) + ")")
subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-m", "Change verifier", "--", "verify.py"],
               check=True, stdout=subprocess.DEVNULL)
Path(request["snapshot"]).write_text("# STATE\\n- Progress: Replaced verifier.\\n- Next: Check.\\n")
print(json.dumps({"status": "done"}))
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


if __name__ == "__main__":
    unittest.main()
