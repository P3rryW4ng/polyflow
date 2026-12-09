import json
from pathlib import Path
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch
import uuid

from common import git, read
from dual_subtasks import run_dual_subtasks
from job_usage import JobMeter, initial, summary


REQUEST = "Change alpha to return first. Change beta to return second."


class DualSubtaskTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.job = self.root / "state" / "jobs" / str(uuid.uuid4())
        self.job.mkdir(parents=True)
        self.config = {"workspace": str(self.repo), "input_root": str(self.repo),
                       "roles": {r: {"backend": "codex", "model": "fixture"}
                                 for r in ("coordinator", "developer", "tester", "reviewer")}}
        self.barrier = Barrier(2)
        self.payloads = {}
        self.raw = initial()
        self.snapshots = []
        self.meter = JobMeter(self.raw, lambda: self.snapshots.append(json.dumps(self.raw)))

    def seed(self, expected="('first', 'second')"):
        files = {
            "pyproject.toml": '[project]\nname="dual-test"\nversion="1.0"\ndependencies=[]\n',
            "src/example/__init__.py": "",
            "src/example/alpha.py": "def value():\n    return 'old'\n",
            "src/example/beta.py": "def value():\n    return 'old'\n",
            "tests/test_existing.py": "import unittest\nfrom example.alpha import value\n"
            "class Existing(unittest.TestCase):\n    def test_type(self):\n        self.assertIsInstance(value(), str)\n",
            "integration/test_delivery.py": "import unittest\nfrom example import alpha, beta\n"
            "class Integration(unittest.TestCase):\n    def test_both(self):\n"
            f"        self.assertEqual((alpha.value(), beta.value()), {expected})\n",
        }
        for name, content in files.items():
            target = self.repo / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
        git(self.repo, "init", "--template=", "-q")
        git(self.repo, "add", "--", ".")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Baseline")
        self.base = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()

    def model(self, backend, model, role, payload, schema):
        receipt = {"model": model, "thread_id": str(uuid.uuid4()),
                   "usage": {"input_tokens": 2, "output_tokens": 1, "total_tokens": 3}}
        if role == "coordinator":
            tasks = []
            for key, feature, result in (("A", "alpha", "first"), ("B", "beta", "second")):
                tasks.append({"id": key, "title": feature, "depends_on": [], "dependency_reason": "",
                              "acceptance": [{"id": key, "verification": "test",
                                              "verification_hint": f"{feature} returns {result}",
                                              "evidence": [{"ref": "chat", "quote": f"Change {feature} to return {result}.",
                                                            "heading_path": []}]}]})
            return {"tasks": tasks, "questions": []}, receipt
        if role == "reviewer":
            self.assertNotIn("private_note", payload["test_evidence"])
            self.assertEqual(payload["commit"], payload["test_evidence"]["regression"]["commit"])
            return {**{k: payload[k] for k in ("commit", "change_id", "evidence_id")},
                    "approved": True, "standards_met": True, "reason": "Both behaviors observed",
                    "test_brief": [], "read_more": [],
                    "maintenance_cost": {"status": "不适用", "explanation": "No added caller choice.",
                                         "code_evidence": [], "observed": [], "inferred": []},
                    "checks": [{"id": k, "passed": True, "reason": "Passed on merge"} for k in ("A", "B")]}, receipt
        feature = payload["contract"]["summary"]
        key, result = ("A", "first") if feature == "alpha" else ("B", "second")
        self.payloads[(key, role)] = payload
        if role == "developer":
            self.barrier.wait(timeout=10)
            return {"files": [{"path": f"src/example/{feature}.py",
                               "content": f"def value():\n    return {result!r}\n"}]}, receipt
        self.assertNotIn("sources", payload)
        self.assertNotIn("developer", payload)
        path = f"tests/test_{feature}.py"
        return {"files": [{"path": path, "content": f"import unittest\nfrom example.{feature} import value\n"
                           f"class Behavior(unittest.TestCase):\n    def test_new(self):\n        self.assertEqual(value(), {result!r})\n"}],
                "cases": [{"source": path, "method_name": "test_new", "acceptance_ids": [key]}]}, receipt

    def run_fixture(self):
        with patch("providers.call_role", side_effect=self.model):
            result = run_dual_subtasks(self.job, self.config, REQUEST, [], 2, meter=self.meter)
        self.meter.finish()
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.decode().strip(), self.base)
        return result

    def test_green_independent_branches_cannot_bypass_failing_integration_case(self):
        self.seed(expected="('first', 'deliberately wrong')")
        result = self.run_fixture()
        self.assertEqual(result["status"], "regression_failed", result)
        self.assertEqual([s["status"] for s in result["steps"]], ["passed", "passed"])
        self.assertEqual([s["tests"]["baseline"] for s in result["steps"]], ["tests_failed", "tests_failed"])
        final = result["final_regression"]
        self.assertEqual(final["commit"], result["merge_commit"])
        self.assertEqual([c["status"] for c in final["integration_test"]["cases"]], ["failed"])
        self.assertEqual([c["role"] for c in result["model_calls"]], ["coordinator"])
        self.assertNotIn("final_commit", result)
        self.assertEqual(git(self.repo, "rev-parse", result["branch"]).stdout.decode().strip(), self.base)

    def test_success_joins_exact_sibling_commits_and_attributes_four_isolated_calls(self):
        self.seed()
        result = self.run_fixture()
        self.assertEqual(result["status"], "dual_subtasks_passed", result)
        self.assertEqual([s["parent_commit"] for s in result["steps"]], [self.base, self.base])
        self.assertEqual(result["final_commit"], result["final_regression"]["commit"])
        self.assertEqual(result["final_commit"], result["review"]["commit"])
        self.assertEqual(result["final_commit"], result["merge_commit"])
        self.assertEqual(git(self.repo, "rev-list", "--parents", "-1", result["merge_commit"]).stdout.decode().split(),
                         [result["merge_commit"], *[s["commit"] for s in result["steps"]]])
        ledger = read(self.job / "worktrees.json")
        self.assertEqual(set(ledger["entries"]), {"A", "B", "integration"})
        markers = [payload["private_note"]["marker"] for payload in self.payloads.values()]
        self.assertEqual(len(set(markers)), 4)
        for payload in self.payloads.values():
            self.assertEqual(sum(m in json.dumps(payload) for m in markers), 1)
        turns = [call for step in result["steps"] for call in step["model_calls"]]
        self.assertEqual(len({call["thread_sha256"] for call in turns}), 4)
        operations = summary({"state": "finished", "_meter": self.raw, "result": result}, details=True)["operations"]
        self.assertEqual({(r["task"], r["role"], r["attempt"]) for r in operations},
                         {("job", "coordinator", 1), ("job", "reviewer", 1),
                          ("A", "developer", 1), ("A", "tester", 1), ("B", "developer", 1), ("B", "tester", 1)})
        by_id = {r["instance"]: r for r in operations}
        self.assertLess(max(by_id[k]["started_at"] for k in ("A:developer", "B:developer")),
                        min(by_id[k]["ended_at"] for k in ("A:developer", "B:developer")))

    def test_dependency_stops_before_creating_worktrees(self):
        self.seed()

        def dependent(*args):
            split, receipt = self.model(*args)
            split["tasks"][1].update(depends_on=["A"], dependency_reason="beta requires alpha")
            return split, receipt

        with patch("providers.call_role", side_effect=dependent):
            result = run_dual_subtasks(self.job, self.config, REQUEST, [], 2, meter=self.meter)
        self.assertEqual(result["status"], "subtask_dependency", result)
        self.assertEqual(result["reason"], "beta requires alpha")
        self.assertFalse((self.job / "worktrees.json").exists())
