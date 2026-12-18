"""Only a verified Vitest patch may contribute a baseline call trace to status."""
from pathlib import Path
import tempfile
import unittest

from chat_session import control
from common import canonical, save, sha
from server import _live_status


class VitestHandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.job = self.root / "job"
        self.out = self.job / "artifacts"
        self.config = {"workspace": str(self.root / "project")}
        base = "a" * 40
        patch = b"vitest patch"
        contract = {"summary": "Label", "bindings": [], "acceptance": [{"id": "A"}, {"id": "B"}]}
        save(self.out / "contract.json", contract)
        save(self.out / "sources.json", [])
        save(self.out / "standards.json", {})
        save(self.out / "project.json", {"test_files": ["old.spec.ts"]})
        (self.out / "change.patch").write_bytes(patch)
        change = sha(canonical([base, sha(patch), contract, {}]))
        self.report = {"profile": "typescript-vitest", "status": "passed", "base_commit": base,
                       "change_id": change, "patch_sha256": sha(patch)}
        self.evidence = {
            "base_commit": base, "change_id": change, "patch_sha256": sha(patch), "gate": True,
            "call_trace": {"state": "resolved",
                           "functions": ["pageText", "buttonText", "serviceLabel", "lookupLabel", "refundLabel"]},
            "deliveries": {"tester": {"paths": ["new.spec.ts"]}, "developer": {"paths": ["label.ts"]}},
            "tests": [{"source": "new.spec.ts", "method": name, "acceptance_ids": ids,
                       "candidate": "passed", "failed_before": name == "expired"}
                      for name, ids in (("expired", ["A", "B"]), ("valid", ["A"]), ("used", ["B"]))],
            "baseline": {"status": "tests_failed", "executed": 7, "failures": 1, "errors": 0, "skipped": 0},
            "candidate": {"status": "passed", "executed": 7, "failures": 0, "errors": 0, "skipped": 0},
        }

    def status(self):
        save(self.out / "evidence.json", self.evidence)
        self.report["evidence_id"] = sha(canonical(self.evidence))
        save(self.out / "review.json", {"approved": True, "standards_met": True,
             "change_id": self.report["change_id"], "evidence_id": self.report["evidence_id"]})
        self.report["artifact_sha256"] = {p.name: sha(p.read_bytes()) for p in self.out.iterdir()}
        save(self.job / "status.json", {"state": "finished", "result": self.report})
        return _live_status(self.job, self.config, {"config": self.config})

    def test_chat_and_status_show_added_cases_separately_from_the_whole_suite(self):
        snapshot = self.status()
        self.assertEqual(snapshot["delivery"]["call_trace"], self.evidence["call_trace"])
        identity = "a85b4f58-19ca-4c13-a67e-c7ca08bdc31a"
        save(self.root / "chats" / (identity + ".json"), {"enabled": True, "run_id": "job"})
        (self.root / "chats" / (identity + ".lock")).touch()
        chat = control("chat_status", self.root, identity, lambda _: snapshot)
        reply = snapshot["handoff"]["reply"]
        self.assertIn(reply, chat["reply"])
        self.assertIn("执行 7 项，全部通过", reply)
        self.assertIn("关联验收项的新增 Vitest 用例 3 项，关联 2 条验收项，基线失败 1 项，候选通过 3 项。已登记的原有测试入口文件未修改。", reply)
        self.assertIn("基线调用链（静态分析） pageText → buttonText → serviceLabel → lookupLabel → refundLabel", reply)
        self.assertNotIn("new.spec.ts", reply)

    def test_unresolved_or_malformed_trace_cannot_splice_text_into_status(self):
        for names in (None, ["a", "b\nforged"], ["a", "/private/file"], ["a", "b" * 100],
                      ["a", {}], ["a"] * 1000):
            with self.subTest(names=type(names)):
                trace = {"state": "unresolved"} if names is None else {"state": "resolved", "functions": names}
                self.evidence["call_trace"] = {**trace, "path": "/private/file"}
                snapshot = self.status()
                self.assertEqual(snapshot["delivery"]["call_trace"], {"state": "unresolved"})
                reply = snapshot["handoff"]["reply"]
                self.assertIn("基线调用链未能确认", reply)
                self.assertNotIn("/private/file", reply)
                self.assertNotIn("forged", reply)

    def test_old_receipts_other_adapters_and_unapproved_work_have_no_trace(self):
        trace = self.evidence.pop("call_trace")
        legacy = self.status()
        self.evidence["call_trace"] = trace
        self.report["profile"] = "python-unittest"
        other = self.status()
        self.report.update(profile="typescript-vitest", status="needs_changes")
        for snapshot in (legacy, other, self.status()):
            self.assertNotIn("call_trace", snapshot.get("delivery", {}))
            self.assertNotIn("基线调用链", snapshot["handoff"]["reply"])
            self.assertNotIn("新增 Vitest", snapshot["handoff"]["reply"])

    def test_incomplete_case_evidence_or_edits_to_old_tests_prevent_additions_claim(self):
        case = self.evidence["tests"][0]
        case["failed_before"] = None
        self.assertNotIn("新增 Vitest", self.status()["handoff"]["reply"])
        case["failed_before"] = True
        self.evidence["deliveries"]["tester"]["paths"].append("old.spec.ts")
        self.assertNotIn("已登记的原有测试入口文件未修改", self.status()["handoff"]["reply"])

    def test_trace_change_after_review_invalidates_the_receipt(self):
        self.status()
        self.evidence["call_trace"]["functions"][0] = "other"
        save(self.out / "evidence.json", self.evidence)
        with self.assertRaisesRegex(ValueError, "交付材料在验收后有变化"):
            _live_status(self.job, self.config, {"config": self.config})
