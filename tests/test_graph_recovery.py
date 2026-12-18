"""Real Git, dependency probes and sandbox regression with deterministic role responses."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from common import HERE, WorkflowError, read, save
from dual_subtasks import run_dual_subtasks


def _fixture(relative):
    spec = importlib.util.spec_from_file_location(Path(relative).stem, HERE/"examples"/relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


demo = _fixture("task-graph/demo.py")
cases = _fixture("dual-conflicts/cases.py")


class ResumeGraph(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = demo.Fixture(Path(tmp.name))
        self.job = self.fixture.job()
        self.calls = []

    def interrupt(self):
        def broken(backend, model, role, docs, schema):
            if role == "developer" and docs["contract"]["summary"] == "detail":
                raise WorkflowError("simulated interruption")
            return self.fixture.model(backend, model, role, docs, schema)
        first, _, _ = self.fixture.run(self.job, 2, model=broken)
        self.assertEqual(first["status"],"blocked",first.get("reason"))
        self.assertEqual([s["status"] for s in first["steps"]], ["passed","passed","blocked"])
        return first

    def resume(self):
        def observe(backend, model, role, docs, schema):
            self.calls.append((role, docs.get("contract",{}).get("summary")))
            return self.fixture.model(backend, model, role, docs, schema)
        with patch("providers.call_role",side_effect=observe):
            return run_dual_subtasks(self.job,self.fixture.config,demo.REQUEST,[],2,graph=True,retry=True)

    def test_retry_only_runs_unfinished_branch_and_final_gate(self):
        first = self.interrupt()
        second = self.resume()
        self.assertEqual(second["status"],"dual_subtasks_passed",second.get("reason"))
        self.assertEqual(first["steps"][:2],second["steps"][:2])
        self.assertEqual(self.calls[:2],[("developer","detail"),("tester","detail")])
        self.assertEqual([role for role,_ in self.calls],["developer","tester","reviewer"])
        self.assertEqual(second["final_commit"],second["review"]["commit"])
        self.assertEqual(second["final_commit"],second["final_regression"]["commit"])
        self.assertEqual(second["technical_retries"],1)
        # Simulate death between writing the completed journal and publishing status.
        self.calls.clear()
        self.assertEqual(self.resume(), second)
        self.assertFalse(self.calls)
        from task_graph import verify_delivery
        folder = verify_delivery(self.job,self.fixture.config,second)
        path = folder/"review.json"
        save(path,{**read(path),"commit":self.fixture.base})
        with self.assertRaises(WorkflowError):
            verify_delivery(self.job,self.fixture.config,second)
        with self.assertRaises(WorkflowError):
            self.resume()
        self.assertFalse(self.calls)

    def test_changed_evidence_rejects_checkpoint_before_calling_workers(self):
        self.interrupt()
        path = self.job/"artifacts/A/evidence.json"
        save(path,{**read(path),"gate":False})
        result = self.resume()
        self.assertEqual(result["status"],"blocked")
        self.assertIn("证据",result["reason"])
        self.assertFalse(self.calls)
        self.assertNotIn("final_commit",result)


class GraphConflictTests(unittest.TestCase):
    def exercise(self, case, interrupted=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo, inputs = Path(tmp.name).resolve()/"project", Path(tmp.name).resolve()/"inputs"
        cases.seed(HERE, repo, inputs, case)
        job = repo.parent/"state"/"jobs"/"12066a96-20ad-4f25-8cf6-b41217c9a548"
        job.mkdir(parents=True)
        config={"workspace":str(repo),"input_root":str(inputs),
                "roles":{r:{"backend":"codex","model":"fixture"} for r in ("coordinator","developer","tester","reviewer")}}
        def respond(backend, model, role, docs, schema):
            return cases.fixture_role(case, role, docs)
        with patch("providers.call_role",side_effect=respond):
            run = lambda **options: run_dual_subtasks(job, config, cases.TITLE, ["card.txt"] if case in cases.ANSWERS else [],
                                                     2,graph=True,**options)
            result = run()
            if case in cases.ANSWERS:
                self.assertEqual(result["status"], "needs_clarification")
                self.assertFalse((job/"worktrees.json").exists())
                answer = {"answer":cases.ANSWERS[case], "question_id":result["question_id"]}
                if interrupted:
                    self.assertEqual(run(retry=True), result)
                    save(job/"artifacts/dual-subtasks.json",dict(result,status="running",pending_answer=answer))
                    result = run(retry=True)
                else:
                    result = run(answer=answer)
        self.assertEqual(result["status"],"dual_subtasks_passed",result.get("reason"))
        self.assertEqual(result["final_commit"],result["review"]["commit"])
        return result

    def test_new_dependency_requires_the_retained_patch_and_retest(self):
        result = self.exercise("dependency")
        self.assertEqual(result["steps"][1]["added_dependency"],"A")
        self.assertEqual(result["steps"][1]["parent_commit"],result["steps"][0]["commit"])
        self.assertEqual(result["recoveries"][0]["retest"]["status"],"passed")

    def test_same_line_conflict_is_resolved_and_retested(self):
        result = self.exercise("content-conflict")
        self.assertIn("resolution",result["joins"][0])

    def test_business_priority_pauses_before_any_checkout(self):
        result = self.exercise("priority-package")
        self.assertEqual(result["clarifications"][0]["answer"],cases.ANSWERS["priority-package"])

    def test_interrupted_answer_is_consumed_exactly_once(self):
        result = self.exercise("priority-package",interrupted=True)
        self.assertEqual([a["answer"] for a in result["clarifications"]],[cases.ANSWERS["priority-package"]])
        self.assertNotIn("pending_answer",result)
