#!/usr/bin/env python3
"""Smoke tests: python3 -m unittest discover -s tests -v"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CLI = [sys.executable, str(ROOT / "agent_lane_guard.py")]


def run(*args, cwd):
    return subprocess.run(CLI + list(args), cwd=cwd,
                          capture_output=True, text=True)


class LaneGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def brief(self, name, role, writes):
        p = self.dir / name
        p.write_text(f"ROLE: {role}\nWRITE: [{', '.join(writes)}]\n")
        return str(p)

    def criteria(self):
        p = self.dir / "criteria.json"
        p.write_text(json.dumps([
            {"id": "a", "criterion": "thing works",
             "check": "run the exact command and see exit 0"},
            {"id": "b", "criterion": "no regressions",
             "check": "run the full test suite, exit 0"},
            {"id": "c", "criterion": "docs updated",
             "check": "grep the README for the new flag name"},
        ]))
        return str(p)

    def test_disjoint_briefs_clean(self):
        a = self.brief("a.md", "worker", ["src/a.py"])
        b = self.brief("b.md", "worker", ["src/b.py"])
        self.assertEqual(run("check-writeset", a, b, cwd=self.dir).returncode, 0)

    def test_collision_rejected(self):
        a = self.brief("a.md", "worker", ["src/a.py"])
        b = self.brief("b.md", "worker", ["src/a.py"])
        self.assertEqual(run("check-writeset", a, b, cwd=self.dir).returncode, 3)

    def test_duplicate_write_path_rejected(self):
        a = self.brief("a.md", "worker", ["src/a.py", "./src/a.py"])
        self.assertEqual(run("check-writeset", a, cwd=self.dir).returncode, 3)

    def test_worker_writing_shared_rejected(self):
        a = self.brief("a.md", "worker", ["README.md"])
        self.assertEqual(run("check-writeset", a, cwd=self.dir).returncode, 3)

    def test_coordinator_may_write_shared(self):
        a = self.brief("a.md", "coordinator", ["README.md"])
        self.assertEqual(run("check-writeset", a, cwd=self.dir).returncode, 0)

    def test_missing_write_rejected(self):
        p = self.dir / "a.md"
        p.write_text("ROLE: worker\nTASK: stuff\n")
        self.assertEqual(run("check-writeset", str(p), cwd=self.dir).returncode, 3)

    def test_protected_path_exit4(self):
        r = run("check-paths", ".env", cwd=self.dir)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(run("check-paths", "src/a.py", cwd=self.dir).returncode, 0)

    def test_evaluator_packet_and_verdict(self):
        spec = self.dir / "spec.md"
        spec.write_text("# Spec\nDo the thing.\n")
        art = self.dir / "out.txt"
        art.write_text("result\n")
        out = self.dir / "packet.md"
        r = run("make-evaluator", "--task-id", "t1", "--spec", str(spec),
                "--criteria", self.criteria(), "--artifacts", str(art),
                "--out", str(out), cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Blind evaluator packet", out.read_text())
        verdict = self.dir / "verdict.json"
        verdict.write_text(json.dumps({
            "task_id": "t1", "reviewer": "r", "overall_verdict": "pass",
            "per_criterion": [{"id": i, "verdict": "pass", "evidence": "ran it"}
                              for i in "abc"]}))
        r = run("validate-verdict", "--criteria", self.criteria(),
                "--verdict", str(verdict), cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_builder_conclusion_rejected(self):
        spec = self.dir / "spec.md"
        spec.write_text("Builder report: everything is perfect.\n")
        art = self.dir / "out.txt"
        art.write_text("x\n")
        r = run("make-evaluator", "--task-id", "t1", "--spec", str(spec),
                "--criteria", self.criteria(), "--artifacts", str(art),
                "--out", str(self.dir / "p.md"), cwd=self.dir)
        self.assertEqual(r.returncode, 3)

    def test_record_and_summary(self):
        ledger = str(self.dir / "runs.jsonl")
        r = run("record", "--ledger", ledger, "--role", "worker",
                "--task-id", "t1", "--title", "x", cwd=self.dir)
        self.assertEqual(r.returncode, 3)  # single writer
        r = run("record", "--ledger", ledger, "--role", "coordinator",
                "--task-id", "t1", "--title", "x", "--first-pass",
                "--evaluator-verdict", "pass", cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stdout)
        r = run("summary", "--ledger", ledger, cwd=self.dir)
        self.assertIn("First-pass rate: 1/1", r.stdout)

    def test_second_failure_requires_escalation(self):
        ledger = str(self.dir / "runs.jsonl")
        r = run("record", "--ledger", ledger, "--role", "coordinator",
                "--task-id", "t1", "--title", "x", "--round", "2",
                "--evaluator-verdict", "fail", cwd=self.dir)
        self.assertEqual(r.returncode, 3)

    def test_serial_integration_blocks_next_lane(self):
        ledger = str(self.dir / "runs.jsonl")
        r = run("integrate", "--ledger", ledger, "--task-id", "t1",
                "--lane", "a", "--check-cmd", "false", cwd=self.dir)
        self.assertEqual(r.returncode, 3)
        r = run("integrate", "--ledger", ledger, "--task-id", "t1",
                "--lane", "b", "--check-cmd", "true", cwd=self.dir)
        self.assertEqual(r.returncode, 3)  # blocked until lane a fixed
        r = run("integrate", "--ledger", ledger, "--task-id", "t1",
                "--lane", "a", "--check-cmd", "true", "--fix", cwd=self.dir)
        self.assertEqual(r.returncode, 0, r.stdout)


if __name__ == "__main__":
    unittest.main()
