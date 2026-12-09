"""Exercise real job/room/adapter and Git boundaries. Only model and Gradle are doubles."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import android_bridge
import workflow
from common import ROLES, canonical, git, read, sha
from apply_change import apply_job


JAVA = "app/src/main/java/product/Counter.java"
JTEST = "app/src/test/java/product/NegativeTest.java"
SOURCE = "src/counter.mjs"
NTEST = "test/negative.test.mjs"
ROLE_MAP = {role: {"backend": "codex" if role != "tester" else "claude", "model": "explicit-" + role}
            for role in ROLES}


@contextmanager
def stub_gradle(fake):
    sys.path.insert(0, str(android_bridge.ANDROID_MODULES))
    try:
        import gradle_runner
        with patch.object(gradle_runner, "run_gradle", side_effect=fake):
            yield
    finally:
        sys.path.remove(str(android_bridge.ANDROID_MODULES))


class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.out = self.root / "job"
        self.config = {"workspace": str(self.repo), "input_root": str(self.root),
                       "require_red": True, "roles": ROLE_MAP, "private_root": str(self.root / "private")}
        for role in ROLES:
            self.write(self.root, "private/" + role + ".md", "Independent instructions for the " + role + " only.")
        self.variant = "android"
        self.replies = {}
        self.observed = {}
        self.revision = None
        self.tamper = None
        self.review_checks_pass = True

    @staticmethod
    def write(directory, rel, body):
        name = directory / rel
        name.parent.mkdir(parents=True, exist_ok=True)
        name.write_text(body)

    def fixture(self, variant):
        self.variant = variant
        self.write(self.repo, "AGENTS.md", "Every role must preserve the public API.")
        if variant == "android":
            self.write(self.repo, "settings.gradle", "include ':app'\n")
            self.write(self.repo, "app/build.gradle", "plugins { id 'com.android.library' }\n")
            self.write(self.repo, "app/PUBLIC-API.md", "product.Counter.normalize(int) returns a normalized count.")
            self.write(self.repo, JAVA, "package product;\npublic class Counter { public static int normalize(int n) { return n; } }\n")
            self.write(self.repo, "app/src/test/java/product/ExistingTest.java", "package product;\npublic class ExistingTest {}\n")
        else:
            self.write(self.repo, "package.json", '{"name":"counter","type":"module","scripts":{"test":"node --test"}}')
            self.write(self.repo, "PUBLIC-API.md", "Import normalize(n) from src/counter.mjs; it returns a normalized count.")
            self.write(self.repo, SOURCE, "export function normalize(n) { return n; }\n")
            self.write(self.repo, "test/existing.test.mjs", "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
                       "import { normalize } from '../src/counter.mjs';\ntest('keeps positives', () => assert.equal(normalize(3), 3));\n")
        git(self.repo, "init", "--template=", "-q")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "baseline")
        self.revision = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()

    def model(self, backend, model, role, documents, schema):
        self.assertEqual({"backend": backend, "model": model}, ROLE_MAP[role])
        self.assertEqual(documents["private_note"]["text"], "Independent instructions for the " + role + " only.")
        serialized = json.dumps(documents)
        self.assertNotIn("Independent instructions for the " + next(r for r in ROLES if r != role) + " only.", serialized)
        self.assertTrue(documents["standards"]["user"])
        self.assertEqual(documents["standards"]["project"], {"AGENTS.md": "Every role must preserve the public API."})
        self.observed[role] = deepcopy(documents)
        if role == "coordinator":
            target = documents["project"]["public_symbols"][0]["id"]
            summary = "For :app normalize negative counts to zero." if self.variant == "android" else "Normalize negative counts to zero."
            value = {"summary": summary, "terms": [], "questions": [], "acceptance": [
                {"id": "A1", "verification": "test", "verification_hint": "Negative inputs return zero",
                 "evidence": [{"ref": "chat", "quote": "Normalize negative counts to zero."}]}],
                "bindings": [{"term": "counter", "target_id": target, "reason": "The public counter normalizes counts.", "refs": ["chat"]}]}
        elif role == "developer":
            source = JAVA if self.variant == "android" else SOURCE
            original = documents.get("production_sources", documents.get("sources", {}))[source]
            after = original.replace("return n;", "return Math.max(0, n);")
            value = {"files": [{"path": source, "content": after}]}
        elif role == "tester":
            self.assertFalse({"production_sources", "sources", "diff", "test_evidence"} & set(documents))
            if self.variant == "android":
                value = {"files": [{"path": JTEST, "content":
                         "package product;\nimport org.junit.Test;\nimport static org.junit.Assert.assertEquals;\n"
                         "public class NegativeTest { @Test public void negativesToZero() { assertEquals(0, Counter.normalize(-1)); } }\n"}],
                         "gradle_tasks": [":app:testDebugUnitTest"], "expected_tests": [
                             {"task": ":app:testDebugUnitTest", "class_name": "product.NegativeTest", "method_name": "negativesToZero",
                              "acceptance_ids": ["A1"]}]}
            else:
                value = {"files": [{"path": NTEST, "content": "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
                         "import { normalize } from '../src/counter.mjs';\ntest('handles negatives', () => assert.equal(normalize(-1), 0));\n"}],
                         "cases": [{"source": NTEST, "method_name": "handles negatives", "acceptance_ids": ["A1"]}]}
        else:
            self.assertIn("Math.max(0, n)", documents["diff"])
            value = {"test_brief": [], "approved": True, "standards_met": True, "reason": "Checked actual change.", "checks": [
                {"id": "A1", "passed": self.review_checks_pass, "reason": "Observed before/after."}],
                "maintenance_cost": {"status": "不适用", "explanation": "No added caller choice.",
                                     "code_evidence": [], "observed": [], "inferred": []},
                "change_id": documents["change_id"], "evidence_id": documents["evidence_id"]}
            if "read_more" in schema["required"]:
                value["read_more"] = []
            if self.tamper:
                self.tamper(value)
        self.replies[role] = deepcopy(value)
        return value, {"backend": backend, "model": model, "role": role, "response_id": "fixture-" + role}

    def gradle(self, snapshot, config, results_dir):
        self.assertEqual(config["gradle_task"], ":app:testDebugUnitTest")
        self.assertTrue((snapshot / JTEST).is_file())
        passed = "Math.max(0, n)" in (snapshot / JAVA).read_text()
        (results_dir / "junit-1.xml").write_text("<testsuite tests='1'/>\n")
        return {"status": "passed" if passed else "tests_failed", "task": config["gradle_task"], "module_dir": "app",
                "cases": [{"class_name": "product.NegativeTest", "method_name": "negativesToZero",
                           "status": "passed" if passed else "failed"}], "xml_files": ["junit-1.xml"]}

    def run_case(self):
        with patch("providers.call_role", side_effect=self.model), stub_gradle(self.gradle):
            return workflow.run_job(self.config, "Normalize negative counts to zero.", [], self.out)

    def test_android_full_handoff_and_bound_bytes(self):
        self.fixture("android")
        report = self.run_case()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(list(self.observed), list(ROLES))
        sent = self.observed["developer"]
        receipt = next(c["file_inputs"] for c in report["model_calls"] if c["role"]=="developer")
        self.assertEqual(receipt["production"], {p:len(s.encode()) for p,s in sent["production_sources"].items()})
        self.assertEqual(receipt["public_context"], {p:len(s.encode()) for p,s in sent["public_context"].items()
                                                      if p!="api_signatures"})
        self.assertEqual(receipt["project_standards"], {p:len(s.encode()) for p,s in sent["standards"]["project"].items()})
        self.assertEqual(len({r["private_note"]["marker"] for r in self.observed.values()}), 4)
        self.assertEqual(sum(not row["allowed"] for row in report["isolation"]), 12)
        for role, documents in self.observed.items():
            self.assertEqual(documents["standards"], self.observed["coordinator"]["standards"])
            for other in set(ROLES) - {role}:
                self.assertNotIn(self.observed[other]["private_note"]["marker"], json.dumps(documents))
        contract = read(self.out / "contract.json")
        for role in ("developer", "tester", "reviewer"):
            self.assertEqual(self.observed[role]["contract"], contract)
            self.assertEqual(self.observed[role]["task"]["requirement"], "Normalize negative counts to zero.")
        self.assertEqual(self.observed["reviewer"]["requirement_sources"], self.observed["coordinator"]["requirement_sources"])
        patch_bytes = (self.out / "change.patch").read_bytes()
        self.assertEqual(patch_bytes.decode(), self.observed["reviewer"]["diff"])
        evidence = read(self.out / "evidence.json")
        self.assertEqual(evidence, self.observed["reviewer"]["gradle_evidence"])
        self.assertEqual(evidence["tests"], [{"task": ":app:testDebugUnitTest", "class_name": "product.NegativeTest",
                                            "method_name": "negativesToZero", "acceptance_ids": ["A1"]}])
        self.assertEqual(sha(patch_bytes), report["patch_sha256"])
        self.assertEqual(sha(canonical(evidence)), report["evidence_id"])
        self.assertEqual(sha(canonical({"base_commit": self.revision, "patch_sha256": sha(patch_bytes)})), report["change_id"])
        self.assertEqual(evidence["checks"]["tasks"][0]["baseline"], "tests_failed")
        self.assertEqual(evidence["checks"]["tasks"][0]["candidate"], "passed")
        self.assertTrue(read(self.out / "review.json")["checks"][0]["passed"])
        self.assertNotIn("Math.max", (self.repo / JAVA).read_text())
        self.assertEqual(apply_job(self.config, self.out)["status"], "applied")
        self.assertIn("Math.max", (self.repo / JAVA).read_text())
        self.assertTrue((self.repo / JTEST).is_file())

    def test_only_the_owning_module_is_selected_from_a_bound_symbol_path(self):
        from adapters.android.android_discovery import choose_modules
        directories = {":app": "features/app", ":parent": "features", ":core": "core"}
        sources = {module: set() for module in directories}
        docs = {module: "" for module in directories}
        bound = "features/app/src/main/java/sample/core/Favorites.java"
        selected, reasons = choose_modules("请处理", [], directories, sources, docs, bound_paths=[bound])
        self.assertEqual(selected, [":app"])
        self.assertIn(bound, reasons[0])
        selected, reasons = choose_modules("调整 :core", [], directories, sources, docs, bound_paths=[bound])
        self.assertEqual(selected, [":core"])
        self.assertNotIn(bound, str(reasons))

    def test_android_refuses_test_without_a_matching_behavior(self):
        self.fixture("android")
        def unrelated(backend, model, role, docs, schema):
            answer, receipt = self.model(backend, model, role, docs, schema)
            if role == "tester":
                answer["expected_tests"][0]["acceptance_ids"] = ["QUALITY-EXAMPLE"]
            return answer, receipt
        with patch("providers.call_role", side_effect=unrelated), stub_gradle(self.gradle):
            report = workflow.run_job(self.config, "Normalize negative counts to zero.", [], self.out)
        self.assertEqual(report["failed_stage"], "tester")
        self.assertNotIn("reviewer", self.observed)

    def exercise_source_review(self, *, checkpoint=False, rejected_path=None, invalid_binding=False):
        self.fixture("android")
        caller = "shell/src/main/kotlin/ui/CountBadge.kt"
        outside = "unrelated/src/main/java/Other.java"
        caller_body = "package ui\nfun normalized(n: Int) = product.Counter.normalize(n)\n"
        self.write(self.repo, "settings.gradle", "include ':app', ':shell', ':unrelated'\n")
        self.write(self.repo, "shell/build.gradle",
                   "plugins { id 'com.android.library' }\ndependencies { implementation project(':app') }\n")
        self.write(self.repo, caller, caller_body)
        self.write(self.repo, "unrelated/build.gradle", "plugins { id 'com.android.library' }\n")
        self.write(self.repo, outside, "class Other { }\n")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "add dependent and unrelated modules")
        self.revision = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        calls = []

        def gradle(snapshot, config, out):
            if config["module_dir"] == "app":
                return self.gradle(snapshot, config, out)
            self.assertEqual(config["gradle_task"], ":shell:testDebugUnitTest")
            (out/"junit-1.xml").write_text("<testsuite tests='1'/>")
            return {"status":"passed", "task":config["gradle_task"], "module_dir":"shell",
                    "cases":[{"class_name":"ui.BadgeTest", "method_name":"count", "status":"passed"}],
                    "xml_files":["junit-1.xml"]}

        def commit(base, patch_bytes, postimages):
            self.assertEqual(set(postimages), {JAVA, JTEST})
            git(self.repo, "apply", "--index", "-", data=patch_bytes)
            git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                "commit", "-qm", "tested child")
            return {"parent_commit":base,"commit":git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()}

        def model(backend, selected, role, docs, schema):
            answer, receipt = self.model(backend, selected, role, docs, schema)
            if role != "reviewer":
                self.assertNotIn("review_sources", docs)
                return answer, receipt
            if checkpoint:
                answer["commit"] = docs["commit"]
            calls.append(deepcopy(docs))
            if len(calls) == 1:
                self.assertNotIn("review_sources", docs)
                eligible = docs["source_selection"]["available_files"]
                self.assertIn(JAVA, eligible)
                self.assertIn(caller, eligible)
                for path in (outside, JTEST, "app/build.gradle", "private-roles/tester.md"):
                    self.assertNotIn(path, eligible)
                answer.update(approved=False,standards_met=False,checks=[],reason="Inspect the caller.",
                              read_more=[JAVA, rejected_path or caller])
                if invalid_binding:
                    answer["change_id"] = "stale"
                if not rejected_path and not invalid_binding:
                    # The workspace changes between requests. The reply must use the pinned tree.
                    (self.repo / caller).write_text("UNTESTED LIVE WORKTREE CONTENT")
            else:
                self.assertEqual(len(calls), 2)
                sent = docs["review_sources"]
                self.assertEqual(set(sent), {JAVA, caller})
                self.assertEqual(sent[caller], caller_body)
                self.assertIn("Math.max(0, n)", sent[JAVA])
                self.assertEqual(docs["diff"], calls[0]["diff"])
                self.assertEqual(docs["gradle_evidence"], calls[0]["gradle_evidence"])
                self.assertEqual(docs["change_id"], calls[0]["change_id"])
                self.assertEqual(docs["evidence_id"], calls[0]["evidence_id"])
                if checkpoint:
                    self.assertEqual(docs["commit"], calls[0]["commit"])
                (self.repo / caller).write_text(caller_body)
            receipt["response_id"] += "-" + str(len(calls))
            return answer, receipt

        with stub_gradle(gradle), patch("providers.call_role", side_effect=model):
            report = workflow.run_job(self.config, "Normalize negative counts to zero.", [], self.out,
                                      checkpoint=commit if checkpoint else None)
        return report, calls, caller

    def test_reviewer_reads_pinned_candidate_and_unchanged_dependent(self):
        report, calls, caller = self.exercise_source_review()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("commit", calls[0])
        self.assertNotIn(caller, self.observed["developer"]["production_sources"])
        self.assertNotIn("Math.max", (self.repo / JAVA).read_text())
        audit = read(self.out/"review-context.json")
        self.assertEqual(audit["deliveries"][JAVA]["sha256"], sha(calls[1]["review_sources"][JAVA].encode()))
        self.assertEqual(audit["deliveries"][caller]["sha256"], sha((self.repo / caller).read_bytes()))
        self.assertEqual([c["receipt"]["response_id"] for c in report["model_calls"] if c["role"]=="reviewer"],
                         ["fixture-reviewer-1","fixture-reviewer-2"])

    def test_commit_review_reads_the_tested_child_and_its_caller(self):
        report, calls, caller = self.exercise_source_review(checkpoint=True)
        self.assertEqual(report["status"], "passed", report)
        commit = report["commit"]
        self.assertNotEqual(self.revision, commit)
        self.assertEqual(calls[0]["parent_commit"], self.revision)
        self.assertEqual(read(self.out/"review.json")["commit"], commit)
        self.assertEqual(read(self.out/"review-context.json")["binding"]["commit"], commit)
        for path in (caller, JAVA):
            self.assertEqual(calls[1]["review_sources"][path].encode(),
                             git(self.repo, "show", commit + ":" + path).stdout)

    def test_request_cannot_obtain_role_private_file(self):
        report, calls, _ = self.exercise_source_review(rejected_path="private-roles/tester.md")
        self.assertEqual(report["status"], "blocked", report)
        self.assertEqual(report["failed_stage"], "reviewer")
        self.assertEqual(len(calls), 1)
        self.assertNotIn("artifact_sha256", report)

    def test_request_must_be_bound_to_the_current_candidate_before_reading(self):
        report, calls, _ = self.exercise_source_review(invalid_binding=True)
        self.assertEqual(report["status"], "blocked", report)
        self.assertEqual(report["failed_stage"], "reviewer")
        self.assertEqual(len(calls), 1)

    def test_android_requires_every_acceptance_and_both_version_ids(self):
        self.fixture("android")
        for key, value in [("change_id", "older"), ("evidence_id", "older"), ("checks", [])]:
            with self.subTest(key=key):
                self.out = self.root / ("job-" + key)
                self.tamper = lambda review: review.update({key: value})
                report = self.run_case()
                self.assertNotEqual(report["status"], "passed", report)
                self.assertFalse((self.out / "change.patch").exists())

    def test_android_applies_machine_rules_to_developer_and_tester(self):
        self.fixture("android")
        for role, path in [("developer", JAVA), ("tester", JTEST)]:
            with self.subTest(role=role):
                self.out = self.root / ("blocked-" + role)
                self.config["policy_file"] = str(self.root / "policy.json")
                self.write(self.root, "policy.json", json.dumps({"protected_paths": [path]}))
                report = self.run_case()
                self.assertEqual(report["status"], "blocked")
                self.assertEqual(report["failed_stage"], role)
                self.assertIn("保护的路径", report["reason"])
                self.assertEqual(read(self.out / "android/report.json")["failed_stage"], role)
                self.assertNotIn("reviewer", [c["role"] for c in report["model_calls"]])
                self.assertFalse((self.out / "change.patch").exists())

    def test_android_positive_verdict_does_not_override_failed_item(self):
        self.fixture("android")
        self.review_checks_pass = False
        report = self.run_case()
        self.assertEqual(report["status"], "needs_changes", report)
        self.assertFalse(read(self.out / "review.json")["checks"][0]["passed"])
        self.assertFalse((self.out / "change.patch").exists())

    def test_android_rechecks_promoted_artifact_if_it_changes_after_inner_gate(self):
        self.fixture("android")
        with stub_gradle(self.gradle):
            import android_engine
            real_dispatch = android_engine.run_android
            for artifact in ("change.patch", "gradle-evidence.json"):
                with self.subTest(artifact=artifact):
                    self.out = self.root / ("job-" + artifact)

                    def alter_after_review(*args, **kwargs):
                        result = real_dispatch(*args, **kwargs)
                        self.assertEqual(result["status"], "passed", result)
                        path = self.out / "android" / artifact
                        if artifact == "change.patch":
                            path.write_bytes(path.read_bytes().replace(b"Math.max(0, n)", b"Math.max(1, n)"))
                        else:
                            data = read(path)
                            data["checks"]["passed"] = False
                            path.write_text(json.dumps(data))
                        return result

                    with patch.object(android_engine, "run_android", side_effect=alter_after_review):
                        report = self.run_case()
                    self.assertEqual(report["status"], "blocked", report)
                    self.assertIn("版本不符", report["reason"])
                    self.assertFalse((self.out / "change.patch").exists())

    def test_node_workflow_honors_same_rules_and_observes_actual_new_test(self):
        if sys.platform != "darwin" or not shutil.which("node"):
            self.skipTest("Real isolated node:test runner requires macOS and Node")
        self.fixture("node")
        report = self.run_case()
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["profile"], "node-test")
        self.assertEqual(list(self.observed), list(ROLES))
        self.assertEqual(report["changed_sources"], [SOURCE])
        self.assertEqual(report["changed_tests"], [NTEST])
        evidence = read(self.out / "evidence.json")
        self.assertEqual(evidence["candidate"]["status"], "passed")
        self.assertEqual(evidence["baseline"]["status"], "tests_failed")
        self.assertTrue(evidence["tests"][0]["failed_before"])
        self.assertEqual(self.observed["reviewer"]["test_evidence"], evidence)
        self.assertFalse((self.repo / NTEST).exists())


if __name__ == "__main__":
    unittest.main()
