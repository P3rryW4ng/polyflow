"""Real scheduler, Git worktrees, unittest sandbox and final merge, with deterministic roles."""
import importlib.util
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from archive_job import job_lock
from common import git, read, sha
import managed_worktrees


PATH = Path(__file__).resolve().parents[1] / "examples" / "task-graph" / "demo.py"
SPEC = importlib.util.spec_from_file_location("task_graph_demo", PATH)
demo = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(demo)


class TaskGraphTests(unittest.TestCase):
    def fixture(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        return demo.Fixture(root.name)

    def test_serial_and_parallel_use_the_same_plan_and_produce_the_same_tree(self):
        comparison = demo.compare()
        for mode in ("serial", "parallel"):
            row = comparison[mode]
            self.assertEqual(row["regression"]["executed"], 5)
            self.assertEqual(row["regression"]["integration_test"]["cases"][0]["status"], "passed")
            self.assertEqual(row["usage"]["total"]["calls"], 8)
            self.assertIsNone(row["usage"]["total"]["total_tokens"])
            self.assertEqual(row["usage"]["total"]["missing_usage_calls"], 8)
            self.assertEqual((row["rework_rounds"], row["technical_retries"]), (0, 0))
            self.assertEqual(len(row["worktrees"]["result"]), 4)
            a, b, c = row["steps"]
            self.assertLessEqual(a["ended_at"], min(b["started_at"], c["started_at"]))
            if mode == "serial":
                self.assertLessEqual(b["ended_at"], c["started_at"])
            for step in row["steps"]:
                self.assertEqual(step["tests"]["baseline"], "tests_failed")
                self.assertEqual(step["tests"]["candidate"], "passed")
                self.assertTrue(step["tests"]["declared"][0]["failed_before"])

    def test_independent_contexts_and_checkout_retention(self):
        sample = self.fixture()
        job = sample.job()
        personal = sample.root / "unregistered"
        git(sample.repo, "worktree", "add", "--detach", str(personal), sample.base)
        barrier = Barrier(2)
        private = {}

        def model(backend, model, role, payload, schema):
            if role in {"developer", "tester"}:
                feature = payload["contract"]["summary"]
                private[(feature, role)] = payload["private_note"]["marker"]
                if feature != "label":
                    barrier.wait(timeout=10)  # Both developers, then both testers, must actually overlap.
            return sample.model(backend, model, role, payload, schema)

        result, usage, _ = sample.run(job, 2, model=model)
        self.assertEqual(result["status"], "dual_subtasks_passed", result)
        self.assertEqual(result["waves"], [["A"], ["B", "C"]])
        self.assertEqual(result["integration"]["id"], "D")
        self.assertEqual(result["integration"]["depends_on"], ["B", "C"])
        self.assertEqual(len(set(private.values())), 6)
        calls = [turn for step in result["steps"] for turn in step["model_calls"]]
        self.assertEqual(len({row["thread_sha256"] for row in calls}), 6)
        self.assertEqual({row["private_marker_sha256"] for row in calls},
                         {sha(token.encode()) for token in private.values()})
        self.assertEqual({r["instance"] for r in usage["operations"]},
                         {f"{node}:{role}" for node in "ABC" for role in ("developer", "tester")}
                         | {"job:coordinator", "job:reviewer"})
        for token in private.values():
            self.assertNotIn(token, str(result))

        commit = result["final_commit"]
        self.assertEqual(result["integration"]["commit"], commit)
        self.assertEqual(result["review"]["commit"], commit)
        self.assertEqual(read(job/"artifacts"/"evidence.json")["candidate_commit"], commit)
        with job_lock(job):
            rows = managed_worktrees.preview(job, sample.config, commit)
            self.assertEqual({r["action"] for r in rows}, {"remove"})
            self.assertNotIn(str(personal), {r["path"] for r in rows})
            dirty = Path(next(r["path"] for r in rows if r["key"] == "B")) / "local.txt"
            dirty.write_text("kept")
            cleaned = managed_worktrees.cleanup(job, sample.config, commit)
        self.assertTrue(personal.is_dir())
        self.assertEqual(dirty.read_text(), "kept")
        self.assertEqual({r["key"]: r["action"] for r in cleaned},
                         {"A":"removed", "B":"keep", "C":"removed", "integration":"removed"})
        self.assertEqual(sample.rev("HEAD"), sample.base)
        self.assertFalse(git(sample.repo, "status", "--porcelain").stdout)

    def test_failed_integration_blocks_review_and_branch_publication(self):
        files = demo._baseline()
        path = "integration/test_delivery.py"
        files[path] = files[path].replace("详情｜今天发货", "deliberately wrong")
        with patch.object(demo, "_baseline", return_value=files):
            sample = self.fixture()
        result, usage, _ = sample.run(sample.job(), 2)
        self.assertEqual(result["status"], "regression_failed", result)
        self.assertEqual([s["status"] for s in result["steps"]], ["passed"] * 3)
        self.assertEqual(result["final_regression"]["integration_test"]["cases"][0]["status"], "failed")
        self.assertEqual(usage["roles"]["reviewer"]["calls"], 0)
        self.assertNotIn("final_commit", result)
        self.assertEqual(sample.rev(result["branch"]), sample.base)
