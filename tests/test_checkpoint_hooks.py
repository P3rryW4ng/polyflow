"""Bind passed Android checks and the reviewer's input to real Git commits."""
from unittest import TestCase
from unittest.mock import patch

import test_android_bridge as fixture
from common import git, read
from workflow import run_job


class CheckpointHooksTest(TestCase):
    def setUp(self):
        self.flow = fixture.BridgeTest()
        self.flow.setUp()
        self.addCleanup(self.flow.doCleanups)
        self.flow.fixture("android")
        self.events = []

    def exercise(self, *, failing_tests=False, stale_review=False, extra_file=False):
        case = self.flow

        def gradle(snapshot, config, results_dir):
            result = case.gradle(snapshot, config, results_dir)
            if failing_tests:
                result.update(status="tests_failed")
                result["cases"][0]["status"] = "failed"
            self.events.append(("test", result["status"]))
            return result

        def commit(base, change, postimages):
            self.assertEqual(set(postimages), {fixture.JAVA, fixture.JTEST})
            self.assertEqual(base, case.revision)
            git(case.repo, "apply", "--index", "-", data=change)
            if extra_file:
                (case.repo / "unexpected.txt").write_text("not tested")
                git(case.repo, "add", "unexpected.txt")
            git(case.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "checked counter")
            oid = git(case.repo, "rev-parse", "HEAD").stdout.decode().strip()
            self.events.append(("commit", oid))
            return {"commit": oid, "parent_commit": base, "diff": "this text must never reach the reviewer"}

        def model(backend, selected_model, role, docs, schema):
            answer, receipt = case.model(backend, selected_model, role, docs, schema)
            if role == "reviewer":
                self.events.append(("review", docs["commit"]))
                self.assertEqual(docs["parent_commit"], case.revision)
                self.assertEqual(schema["properties"]["commit"]["enum"], [docs["commit"]])
                self.assertEqual(docs["diff"], git(case.repo, "diff", "--full-index", "--binary", case.revision,
                                                  docs["commit"]).stdout.decode())
                answer["commit"] = case.revision if stale_review else docs["commit"]
            return answer, receipt

        with fixture.stub_gradle(gradle), patch("providers.call_role", side_effect=model):
            return run_job(case.config, "Normalize negative counts to zero.", [], case.out, checkpoint=commit)

    def test_checked_commit_is_the_source_of_the_review_diff(self):
        result = self.exercise()
        self.assertEqual(result["status"], "passed", result)
        oid = result["commit"]
        self.assertEqual(self.events, [("test", "tests_failed"), ("test", "passed"), ("commit", oid), ("review", oid)])
        self.assertEqual(read(self.flow.out / "review.json")["commit"], oid)

    def test_failed_test_creates_no_commit_and_stops_before_review(self):
        result = self.exercise(failing_tests=True)
        self.assertEqual(result["status"], "needs_changes", result)
        self.assertEqual(self.events, [("test", "tests_failed"), ("test", "tests_failed")])
        self.assertNotIn("commit", result)
        self.assertEqual(git(self.flow.repo, "rev-parse", "HEAD").stdout.decode().strip(), self.flow.revision)

    def test_review_cannot_approve_the_parent_instead_of_the_tested_child(self):
        result = self.exercise(stale_review=True)
        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual(self.events[-1], ("review", result["commit"]))
        self.assertNotEqual(result["commit"], result["parent_commit"])
        self.assertNotIn("artifact_sha256", result)

    def test_commit_with_an_extra_untested_file_never_reaches_the_reviewer(self):
        result = self.exercise(extra_file=True)
        self.assertEqual(result["status"], "blocked", result)
        self.assertEqual([event for event, _ in self.events], ["test", "test", "commit"])
