"""Candidate-bound reviewer reads, using real Git objects and the same Rooms isolation as production."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from common import ROLES, WorkflowError, canonical, git, read, sha
from review_context import review_with_sources
from rooms import Rooms
from workflow import check_review, review_schema


class ReviewerSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        files = {"src/model.py": b"count = 1\n", "src/caller.py": b"from model import count\n",
                 "src/binary.py": b"\xff", "src/big1.py": b"a" * 65_000, "src/big2.py": b"b" * 65_000,
                 "tests/test_model.py": b"test file\n", "private/prompt.py": b"private file\n"}
        for path, content in files.items():
            p = self.repo / path
            p.parent.mkdir(exist_ok=True)
            p.write_bytes(content)
        (self.repo / "src/link.py").symlink_to("../private/prompt.py")
        git(self.repo, "init", "--template=", "-qb", "main")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "parent")
        self.base = git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()
        (self.repo / "src/model.py").write_text("count = 2\n")
        self.patch = git(self.repo, "diff", "--full-index", "--binary").stdout
        (self.repo / "src/model.py").write_text("UNTESTED WORKTREE")
        (self.repo / "src/caller.py").write_text("UNTESTED WORKTREE")
        self.allowed = set(files) - {"tests/test_model.py"} | {"src/link.py"}
        self.contract = {"acceptance": [{"id": "A"}]}
        standards = {"project": {}}
        change = sha(canonical([self.base, sha(self.patch), self.contract, standards]))
        evidence = {"base_commit": self.base, "change_id": change, "gate": True}
        self.eid = sha(canonical(evidence))
        self.schema = review_schema(self.contract, change, self.eid)
        self.docs = {"change_id": change, "evidence_id": self.eid, "contract": self.contract, "standards": standards,
                     "test_evidence": evidence, "diff": self.patch.decode()}
        self.rooms = Rooms(self.repo, {r: {"backend": "codex", "model": "test"} for r in ROLES})
        self.audit = self.root / "review-context.json"

    def run_review(self, handler):
        with patch("providers.call_role", side_effect=handler):
            return review_with_sources(self.rooms, self.docs, self.schema, repo=self.repo, base=self.base,
                                       patch=self.patch, production_paths=self.allowed, audit_path=self.audit)

    def verdict(self):
        return dict(approved=True, standards_met=True, reason="Verified", test_brief=[],
                    maintenance_cost={"status": "不适用", "explanation": "No new caller choice.",
                                      "code_evidence": [], "observed": [], "inferred": []},
                    checks=[dict(id="A", passed=True, reason="Checked")], change_id=self.docs["change_id"], evidence_id=self.eid)

    def test_scoped_reads_use_candidate_blobs_and_bind_both_real_turns(self):
        def model(backend, name, role, docs, schema):
            self.assertEqual(role, "reviewer")
            self.assertNotIn("src/link.py", docs["source_selection"].get("available_files", []))
            self.assertNotIn("private/prompt.py", docs["source_selection"].get("available_files", []))
            if "read_more" in schema["properties"]:
                self.assertNotIn("review_sources", docs)
                return {**self.verdict(), "approved": False, "read_more": ["src/model.py", "src/caller.py"]}, {"turn_id": "ask"}
            self.assertEqual(docs["review_sources"], {"src/model.py": "count = 2\n", "src/caller.py": "from model import count\n"})
            return self.verdict(), {"turn_id": "decide"}
        review = self.run_review(model)
        self.assertTrue(check_review(review, self.contract, self.docs["change_id"], self.eid))
        audit = read(self.audit)
        self.assertEqual(audit["review_sha256"], sha(canonical(review)))
        self.assertEqual(audit["requests"], ["src/model.py", "src/caller.py"])
        self.assertEqual(audit["deliveries"]["src/model.py"], dict(bytes=10, sha256=sha(b"count = 2\n")))
        self.assertEqual([c["receipt"]["turn_id"] for c in audit["calls"]], ["ask", "decide"])
        self.assertNotIn("from model import count", self.audit.read_text())
        self.assertEqual((self.repo / "src/model.py").read_text(), "UNTESTED WORKTREE")

    def test_direct_verdict_without_source_request_needs_no_extra_turn(self):
        self.assertEqual(self.run_review(lambda *a: (self.verdict(), {"turn_id": "old"})), self.verdict())
        audit = read(self.audit)
        self.assertEqual((len(audit["calls"]), audit["requests"], audit["deliveries"]), (1, [], {}))

    def test_maintenance_cost_is_required_in_new_schema_and_separate_from_approval(self):
        from providers import check_shape
        verdict = self.verdict()
        change = self.docs["change_id"]
        schema = review_schema(self.contract, change, self.eid)
        verdict["maintenance_cost"] = {
            "status": "有遗漏",
            "explanation": "The explanation omits future callers' choice of entry point.",
            "code_evidence": ["The caller has two public entry points available."],
            "observed": ["The existing caller uses the intended entry point."],
            "inferred": ["A new caller using the other entry point can observe different behavior."],
        }
        self.assertTrue(check_shape(schema, verdict))
        self.assertTrue(check_review(verdict, self.contract, change, self.eid))
        verdict["maintenance_cost"]["status"] = "unknown"
        self.assertFalse(check_shape(schema, verdict))
        with self.assertRaisesRegex(WorkflowError, "维护成本"):
            check_review(verdict, self.contract, change, self.eid)
        del verdict["maintenance_cost"]
        self.assertFalse(check_shape(schema, verdict))
        self.assertTrue(check_review(verdict, self.contract, change, self.eid))

    def test_private_marker_in_offered_path_never_reaches_public_audit(self):
        marker = self.rooms.read_note("developer", "developer")["marker"]
        hidden = "src/" + marker + ".py"
        with patch("review_context._directory", return_value={hidden: ("unused", 1)}):
            with self.assertRaisesRegex(WorkflowError, "私有"):
                self.run_review(lambda *args: self.fail("Private path must be stopped before dispatch"))
        self.assertFalse(self.audit.exists())

    def test_truncated_directory_still_allows_direct_review_but_not_an_unlisted_file(self):
        def direct(backend, name, role, docs, schema):
            directory = docs["source_selection"]
            self.assertTrue(directory["directory_truncated"])
            self.assertLess(len(directory["available_files"]), directory["total_eligible_files"])
            self.assertNotIn("src/model.py", directory["available_files"])
            return {**self.verdict(), "read_more": []}, {}
        with patch("review_context.MAX_DIRECTORY_BYTES", 25):
            self.assertTrue(self.run_review(direct)["approved"])
            with self.assertRaisesRegex(WorkflowError, "获准生产源码"):
                self.run_review(lambda *args: ({**self.verdict(), "approved": False, "read_more": ["src/model.py"]}, {}))

    def test_refuse_private_unknown_unsafe_binary_overbudget_or_duplicate_requests(self):
        for requested in (["src/link.py"], ["private/prompt.py"], ["/etc/hosts"], ["tests/test_model.py"], ["src/binary.py"],
                          ["src/model.py"] * 2, ["src/big1.py", "src/big2.py"], ["src/model.py"] * 13):
            with self.subTest(request=requested):
                result = {**self.verdict(), "approved": False, "read_more": requested}
                with self.assertRaises(WorkflowError):
                    self.run_review(lambda *a: (result, {"turn_id": "rejected"}))
                audit = read(self.audit)
                self.assertEqual((audit["status"], len(audit["calls"]), audit["deliveries"]), ("denied", 1, {}))
                self.assertEqual(audit["request_sha256"], sha(canonical(requested)))

    def test_mismatched_version_cannot_trigger_read_or_final_approval(self):
        def stale(*args):
            return {**self.verdict(), "change_id": "f" * 64, "approved": False, "read_more": ["src/caller.py"]}, {}
        with self.assertRaisesRegex(WorkflowError, "候选版本"):
            self.run_review(stale)
        self.assertEqual(read(self.audit)["deliveries"], {})
        self.docs["evidence_id"] = "a" * 64
        with self.assertRaisesRegex(WorkflowError, "测试证据的版本"):
            self.run_review(lambda *args: self.fail("Evidence mismatch should fail before dispatch"))

    def test_commit_must_name_candidate_tree_with_the_expected_parent(self):
        self.docs.update(commit=self.base, parent_commit=self.base)
        with self.assertRaisesRegex(WorkflowError, "子任务提交"):
            self.run_review(lambda *args: self.fail("Commit mismatch should fail before dispatch"))

    def test_tree_or_diff_mismatch_is_detected_before_request(self):
        changed = {**self.docs["test_evidence"], "tree": "0" * 40}
        with patch.dict(self.docs, test_evidence=changed, evidence_id=sha(canonical(changed))):
            with self.assertRaisesRegex(WorkflowError, "测试记录标注"):
                self.run_review(lambda *args: self.fail("Tree mismatch should fail before dispatch"))
        with patch.dict(self.docs, diff="different patch"):
            with self.assertRaisesRegex(WorkflowError, "送审差异"):
                self.run_review(lambda *args: self.fail("Diff mismatch should fail before dispatch"))


class GenericDeliveryIntegrityTests(unittest.TestCase):
    def test_regular_job_blocks_replacement_of_either_tested_artifact_during_review(self):
        import test_android_bridge as fixture
        for name in ("change.patch", "evidence.json"):
            with self.subTest(artifact=name):
                flow = fixture.BridgeTest()
                flow.setUp()
                self.addCleanup(flow.doCleanups)
                flow.fixture("node")
                def replace_during_review(_):
                    path = flow.out / name
                    path.write_bytes(path.read_bytes() + b"\n")
                flow.tamper = replace_during_review
                report = flow.run_case()
                self.assertEqual((report["status"], report["failed_stage"]), ("blocked", "reviewer"), report)
                self.assertIn("评审期间已改变", report["reason"])
                self.assertNotIn("artifact_sha256", report)
                self.assertFalse((flow.out / "review.json").exists())
