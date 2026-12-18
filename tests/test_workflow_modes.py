"""Both ordinary workflows use the real sandboxed unittest runner on the same sample."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from common import HERE, ROLES, canonical, read, sha
import project
import workflow


TITLE = "整数 0 天显示今天发货，其余输入沿用原规则。"
SOURCE = "src/dispatch/labels.py"
TEST = "tests/test_today.py"
CASE = """import unittest
from dispatch.labels import shipping_label

class Today(unittest.TestCase):
    def test_today(self):
        self.assertEqual(shipping_label(0), "今天发货")
"""


class WorkflowModesTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.out = root / "artifacts"
        self.repo = root / "project"
        shutil.copytree(HERE / "sample-project", self.repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        self.config = {"workspace": str(self.repo), "input_root": str(HERE / "sample-inputs"),
                       "roles": {r: {"backend": "codex", "model": "fixture"} for r in ROLES}}
        original = (self.repo / SOURCE).read_text()
        self.fix = original.replace("    if days < 0:",
                                    '    if type(days) is int and days == 0:\n        return "今天发货"\n    if days < 0:')
        self.test_body = CASE
        self.reject_once = False
        self.supplement = None
        self.events = []
        self.test_hashes = []
        self.reviews = []

    def model(self, backend, model, role, docs, schema):
        self.events.append(role)
        if role == "coordinator":
            result = dict(summary=TITLE, terms=[], bindings=[], questions=[], acceptance=[
                dict(id="A", verification="test", verification_hint=TITLE, evidence=[dict(ref="chat", quote=TITLE)])])
        elif role == "tester":
            self.assertNotIn("sources", docs)
            self.assertNotIn("diff", docs)
            path, body = TEST, self.test_body
            if self.reviews:
                self.assertTrue(docs["additional_tests_only"])
                self.assertEqual(docs["retained_tests"], [TEST])
                self.assertNotIn("public_review_feedback", docs)
                path = self.supplement
                body = CASE.replace("shipping_label(0)", "shipping_label(2)").replace("今天发货", "2 天后")
            result = dict(files=[dict(path=path, content=body)],
                          cases=[dict(source=path, method_name="Today.test_today", acceptance_ids=["A"])])
        elif role == "developer":
            first = self.reject_once and not self.reviews
            # Both variants pass the behavior check. The second simplifies the condition.
            content = self.fix.replace("days == 0:", "days == 0 and days <= 0:") if first else self.fix
            result = dict(files=[dict(path=SOURCE, content=content)])
        elif role == "reviewer":
            approved = not self.reject_once or bool(self.reviews)
            self.reviews.append(docs)
            brief = ["Check that two days keeps the original wording."] if self.supplement and not approved else []
            result = dict(approved=approved, standards_met=approved, test_brief=brief,
                          reason="OK" if approved else "Remove the redundant days <= 0 check.",
                          checks=[dict(id="A", passed=True, reason="Observed the expected label.")],
                          change_id=docs["change_id"], evidence_id=docs["evidence_id"],
                          maintenance_cost=dict(status="不适用", explanation="No new entry point.",
                                                code_evidence=[], observed=[], inferred=[]))
        else:
            self.fail(f"Unknown role {role}")
        return result, {"fixture": True}

    def observe_tests(self, snapshot, plan, out):
        result = project.run_checks(snapshot, plan, out)
        if (snapshot / TEST).is_file():
            self.events.append(result["status"])
            self.test_hashes.append(sha((snapshot / TEST).read_bytes()))
        return result

    def execute(self, expected, *, mode="bugfix"):
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()}
        options = {"workflow": mode} if mode else {}
        with patch("providers.call_role", side_effect=self.model), \
             patch("workflow.run_checks", side_effect=self.observe_tests):
            report = workflow.run_job(self.config, TITLE, [], self.out, **options)
        self.assertEqual(report["status"], expected, report.get("reason"))
        self.assertEqual({p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()}, before)
        self.assertEqual(set(self.test_hashes), {sha(self.test_body.encode())})
        if expected == "passed":
            evidence = read(self.out / "evidence.json")
            self.assertEqual(evidence["baseline"]["status"], "tests_failed")
            self.assertEqual(evidence["candidate"]["status"], "passed")
            self.assertTrue(evidence["tests"][0]["failed_before"])
            self.assertEqual(self.reviews[-1]["test_evidence"], evidence)
            self.assertEqual(self.reviews[-1]["evidence_id"], sha(canonical(evidence)))
            self.assertEqual(self.reviews[-1]["change_id"], report["change_id"])
            self.assertEqual(self.reviews[-1]["diff"], (self.out / "change.patch").read_text())
        else:
            self.assertFalse((self.out / "review.json").exists())
            self.assertFalse(report.get("review_passed"))

    def test_default_feature_preserves_the_existing_order(self):
        self.execute("passed", mode=None)
        self.assertEqual(self.events, ["coordinator", "developer", "tester", "tests_failed", "passed", "reviewer"])

    def test_bugfix_requires_observed_failure_before_development(self):
        self.execute("passed")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed", "developer", "passed", "reviewer"])

    def test_already_fixed_stops_before_development(self):
        (self.repo / SOURCE).write_text(self.fix)
        self.execute("not_reproduced")
        self.assertEqual(self.events, ["coordinator", "tester", "passed"])
        self.assertFalse((self.out / "change.patch").exists())

    def test_unmatched_case_cannot_use_an_unrelated_failure(self):
        self.test_body = CASE.replace("test_today(self)", "test_something_else(self)")
        self.execute("blocked")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed"])

    def test_skipped_case_does_not_prove_the_issue_is_absent(self):
        self.test_body = CASE.replace('self.assertEqual(shipping_label(0), "今天发货")', 'self.skipTest("offline")')
        self.execute("blocked")
        self.assertEqual(self.events, ["coordinator", "tester", "passed"])

    def test_test_error_does_not_reproduce_a_bug(self):
        self.test_body = CASE.replace("shipping_label(0)", "1 / 0")
        self.execute("blocked")
        self.assertEqual(self.events, ["coordinator", "tester", "error"])

    def test_failed_candidate_never_reaches_reviewer(self):
        self.fix = self.fix.replace("今天发货", "昨天发货")
        self.execute("needs_changes")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed", "developer", "tests_failed"])

    def test_review_rework_keeps_original_reproducer_and_rebinds_verdict(self):
        self.reject_once = True
        self.execute("passed")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed", "developer", "passed", "reviewer",
                                       "tests_failed", "developer", "passed", "reviewer"])
        old, new = self.reviews
        self.assertNotEqual(old["change_id"], new["change_id"])
        self.assertNotEqual(old["evidence_id"], new["evidence_id"])
        self.assertFalse(read(self.out / "attempts/01/review.json")["approved"])
        self.assertTrue(read(self.out / "review.json")["approved"])

    def test_supplement_keeps_the_original_case_on_both_versions(self):
        self.reject_once = True
        self.supplement = "tests/test_two_days.py"
        self.execute("passed")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed", "developer", "passed", "reviewer",
                                       "tester", "tests_failed", "developer", "passed", "reviewer"])
        evidence = self.reviews[-1]["test_evidence"]
        results = {case["source"]: (case["failed_before"], case["candidate"]) for case in evidence["tests"]}
        self.assertEqual(results, {TEST: (True, "passed"), self.supplement: (False, "passed")})

    def test_supplement_cannot_overwrite_the_original_reproducer(self):
        self.reject_once = True
        self.supplement = TEST
        self.execute("blocked")
        self.assertEqual(self.events, ["coordinator", "tester", "tests_failed", "developer", "passed", "reviewer", "tester"])

    def test_new_cases_need_only_cover_the_remaining_acceptance_ids(self):
        old = {(TEST, "test_today"): ["A"]}
        cases = [{"source": "tests/test_more.py", "method_name": "test_two_days", "acceptance_ids": ["B"]}]
        extra = workflow.expected_cases({"cases": cases}, {"tests/test_more.py": CASE},
                                        [{"id": "A"}, {"id": "B"}], retained=old)
        self.assertEqual(extra, {("tests/test_more.py", "test_two_days"): ["B"]})
