"""Run two subtask checkpoints through the public delivery path, using a disposable project."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import project
import server
import subtask_flow
import test_archive
import test_workflow_rules
from common import git, read, save


class SubtaskTests(test_archive.ArchiveFixture):
    def setUp(self):
        flow = test_workflow_rules.RulesTests()
        flow.setUp()
        flow.config["require_red"] = True
        self.register(flow, "新增收藏 Tab")
        self.titles = ["取得收藏列表", "从主页打开收藏"]
        self.documents = ["tab.md"]
        (self.source_inputs / self.documents[0]).write_text("收藏列表初始显示 One。")
        save(self.job / "request.json", {"title": self.title, "files": self.documents,
                                       "config": self.flow.config, "subtasks": self.titles})
        git(self.repo, "init", "-q", "--template=")
        self.base = self.commit("base")
        self.coordinated = []
        self.reviewed = []
        self.reject_review = False
        self.broken_implementation = False

    def role(self, backend, model, role, doc, schema):
        if role == "coordinator":
            step = len(self.coordinated)
            self.assertLess(step, len(self.titles))
            self.assertIn(self.titles[step], str(doc["requirement_sources"]))
            self.assertIn("One", str(doc["requirement_sources"]))
            self.coordinated.append(step)
            refs = [source["segments"][0]["id"] for source in doc["requirement_sources"]]
            result = dict(summary=self.titles[step], terms=[], questions=[], bindings=[],
                          acceptance=[dict(id="A", check=self.titles[step], refs=refs)])
        else:
            step = self.coordinated[-1]
            name = ["favorites", "open_tab"][step]
            test = "tests/test_" + name + ".py"
            method = "test_" + name
            if role == "developer":
                body = "def favorites():\n    return ['One']\n"
                if step == 1:
                    body = "from dispatch.favorites import favorites\n\ndef open_tab():\n    return favorites()\n"
                if self.broken_implementation:
                    body = body.replace("['One']", "[]")
                result = dict(files=[dict(path=f"src/dispatch/{name}.py", content=body)])
            elif role == "tester":
                body = (f"import unittest\n\nclass Behavior(unittest.TestCase):\n    def {method}(self):\n"
                        f"        try:\n            from dispatch.{name} import {name}\n"
                        f"        except ImportError:\n            self.fail('missing feature')\n"
                        f"        self.assertEqual({name}(), ['One'])\n")
                result = dict(files=[dict(path=test, content=body)],
                              cases=[dict(source=test, method_name=method, acceptance_ids=["A"])])
            else:
                oid = doc["commit"]
                parent = doc["parent_commit"]
                self.reviewed.append(oid)
                self.assertEqual(self.rev(oid + "^"), parent)
                actual = git(self.repo, "diff", "--no-renames", "--binary", "--full-index", parent, oid).stdout
                self.assertEqual(doc["diff"], actual.decode())
                self.assertEqual(self.rev("HEAD"), self.base)
                accepted = not self.reject_review
                result = dict(test_brief=[], approved=accepted, standards_met=accepted, reason="scope verified",
                              checks=[dict(id="A", passed=accepted, reason="scope verified")],
                              change_id=doc["change_id"], evidence_id=doc["evidence_id"], commit=oid)
        return result, {"fixture": True}

    def rev(self, ref):
        return git(self.repo, "rev-parse", "--verify", ref).stdout.decode().strip()

    def run_batch(self):
        with patch("providers.call_role", side_effect=self.role):
            return subtask_flow.run_subtasks(self.job, self.flow.config, self.title, self.documents, self.titles)

    def test_reviewed_chain_regression_and_release_archive(self):
        server.set_coordinator_strategy("extract-check-v1")
        request = read(self.job / "request.json")
        request["config"] = server.load_config()
        save(self.job / "request.json", request)

        def role(backend, model, name, doc, schema):
            if name == "coordinator" and "requirements" in schema["properties"]:
                # The next job switches back while the first child is still extracting.
                if not self.coordinated:
                    server.set_coordinator_strategy("classic-v1")
                evidence = [{"ref": source["segments"][0]["id"], "quote": source["segments"][0]["text"]}
                            for source in doc["requirement_sources"]]
                return {"requirements": [{"statement": self.title, "evidence": evidence}]}, {"fixture": True}
            return self.role(backend, model, name, doc, schema)

        with patch("providers.call_role", side_effect=role):
            result = subtask_flow.run_subtasks(self.job, request["config"], self.title, self.documents, self.titles)
        self.assertEqual(result["status"], "subtasks_passed", result)
        self.assertEqual(result["coordinator_strategy"], "extract-check-v1")
        first, second = result["steps"]
        self.assertEqual(self.reviewed, [first["commit"], second["commit"]])
        self.assertEqual(self.rev(first["commit"] + "^"), self.base)
        self.assertEqual(self.rev(second["commit"] + "^"), first["commit"])
        self.assertEqual(self.rev(result["branch"]), second["commit"])
        self.assertEqual(self.rev("HEAD"), self.base)
        for step in result["steps"]:
            self.assertEqual(step["coordinator_strategy"], "extract-check-v1")
            trace = read(self.out / step["artifact_dir"] / "report.json")["coordinator_run"]
            self.assertEqual((trace["strategy"], [stage["name"] for stage in trace["stages"]]),
                             ("extract-check-v1", ["extract", "check_conflicts"]))
            self.assertEqual(step["commit"], step["review"]["commit"])
            self.assertEqual(step["tests"]["baseline"], "tests_failed")
            self.assertEqual(step["tests"]["candidate"], "passed")
        final = result["final_regression"]
        self.assertEqual((final["commit"], final["status"], final["missing_cases"]), (second["commit"], "passed", []))
        self.assertEqual(final["executed"], 6)
        self.assertEqual(self.run_batch(), result)
        self.assertEqual(len(self.reviewed), 2)
        save(self.job / "status.json", {"state": "finished", "run_id": self.run_id, "result": result})
        with self.assertRaises(ValueError):
            self.archive(self.base)
        git(self.repo, "merge", "--ff-only", result["branch"])
        raw = self.out / "regression/suite/unittest.json"
        intact = raw.read_bytes()
        raw.write_bytes(intact + b" ")
        with self.assertRaises(ValueError):
            self.archive(second["commit"], True)
        raw.write_bytes(intact)
        preview = self.archive(second["commit"])
        self.assertIn("artifacts/regression/suite/unittest.json", preview["files"])
        self.assertEqual(self.archive(second["commit"], True)["state"], "archived")
        self.assertEqual(server.status(self.run_id)["coordinator_strategy"], "extract-check-v1")
        self.assertEqual(server.start_job(self.title, self.documents, self.request_id, self.titles)["run_id"], self.run_id)
        self.assertEqual(self.rev(result["branch"]), second["commit"])
        self.assertEqual(len(git(self.repo, "worktree", "list", "--porcelain").stdout.split(b"worktree ")) - 1, 1)

    def test_red_tests_stop_before_commit_and_review(self):
        self.broken_implementation = True
        result = self.run_batch()
        self.assertEqual(result["status"], "needs_changes", result)
        self.assertEqual(self.rev(result["branch"]), self.base)
        self.assertEqual((self.coordinated, self.reviewed), ([0], []))
        self.assertNotIn("commit", result["steps"][0])

    def test_refused_review_retains_the_one_commit(self):
        self.reject_review = True
        result = self.run_batch()
        self.assertEqual(result["status"], "needs_changes", result)
        self.assertEqual(self.reviewed, [self.rev(result["branch"])])
        self.assertEqual(self.coordinated, [0])
        self.assertFalse((self.out / "regression").exists())

    def test_final_gate_detects_disappeared_preexisting_test(self):
        original = project.run_checks
        def omit_case(snapshot, plan, out):
            result = original(snapshot, plan, out)
            result["cases"] = [c for c in result["cases"] if c["method_name"] != "test_future"]
            save(out / "checks.json", result)
            return result
        with patch("project.run_checks", side_effect=omit_case):
            result = self.run_batch()
        self.assertEqual(result["status"], "regression_failed", result)
        self.assertIn(["tests/test_labels.py", "test_labels.ShippingLabelTests", "test_future"],
                      result["final_regression"]["missing_cases"])
        self.assertEqual(self.rev("HEAD"), self.base)

    def test_changed_evidence_after_approval_blocks_final_regression(self):
        original = subtask_flow.workflow.run_job
        def replace_evidence(config, title, files, out, **kwargs):
            report = original(config, title, files, out, **kwargs)
            data = read(out / "evidence.json")
            data["candidate"]["cases"] = []
            save(out / "evidence.json", data)
            return report
        with patch("workflow.run_job", side_effect=replace_evidence):
            result = self.run_batch()
        self.assertEqual(result["status"], "blocked", result)
        self.assertIn("测试证据", result["reason"])
        self.assertEqual(self.reviewed, [self.rev(result["branch"])])
        self.assertFalse((self.out / "regression").exists())

    def test_stopped_android_step_retains_available_evidence(self):
        step = self.out / "steps/01"
        report = {"status": "needs_changes", "profile": "android"}
        self.assertIsNone(subtask_flow._step_evidence(step, report))
        rows = [dict(task=":app:testDebugUnitTest", baseline=None, candidate="tests_failed"),
                dict(task=":lib:test", baseline="error", candidate=None)]
        evidence = {"tasks": [{"candidate": {"executed": 2}}, {"baseline": {"executed": 0}}],
                    "checks": {"tasks": rows}}
        save(step / "android/gradle-evidence.json", evidence)
        result = subtask_flow._step_tests(subtask_flow._step_evidence(step, report))
        self.assertEqual(result, {"executed": 2, "tasks": rows})

    def test_altered_approval_keeps_commit_but_stops_dispatch(self):
        original = subtask_flow.workflow.run_job
        def edit_reason(config, title, files, out, **kwargs):
            report = original(config, title, files, out, **kwargs)
            review = read(out / "review.json")
            review["reason"] = "different opinion, same approval and commit"
            save(out / "review.json", review)
            return report
        with patch("workflow.run_job", side_effect=edit_reason):
            result = self.run_batch()
        self.assertEqual(result["status"], "blocked", result)
        self.assertIn("评审意见", result["reason"])
        self.assertEqual(self.reviewed, [self.rev(result["branch"])])
        self.assertFalse((self.out / "steps/02").exists())

    def test_branch_collision_refuses_to_adopt_user_branch(self):
        branch = "polyflow/" + self.run_id
        git(self.repo, "branch", branch, self.base)
        result = self.run_batch()
        self.assertEqual(result["status"], "blocked", result)
        self.assertIn("已存在", result["reason"])
        self.assertEqual(self.rev(branch), self.base)
        self.assertEqual(self.coordinated, [])


if __name__ == "__main__":
    unittest.main()
