"""Use the real preview, worker, two Vitest controls and copy gate. Only role replies are fixtures."""
import os
from pathlib import Path
import shutil
import sys
import unittest
from unittest.mock import patch

import chat_session
from common import git, read
import impact_execution
import server
import test_compatibility as gap
import test_copy_business_integration as previous
import test_impact_writeback as copies


@unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                     and shutil.which("node") and shutil.which("npm"), "requires macOS Vitest fixture")
class DiscoverBeforeCopy(unittest.TestCase):
    setUp = copies.CopyWritebackTests.setUp
    runner = copies.CopyWritebackTests.runner
    confirm = copies.CopyWritebackTests.confirm
    begin_vitest = copies.CopyWritebackTests.begin_vitest
    preview = copies.CopyWritebackTests.preview
    variant = "broken"

    def start(self):
        request = dict(workflow="impact-preview", title=gap.TITLE, request_id="one")
        return chat_session.dispatch_job(self.state, self.identity, None, request, server.start_job)

    def model(self, backend, model, role, docs, schema):
        if "requirement_sources" in docs and role == "coordinator":
            self.calls.append(role)
            contract = gap.contract()
            for item in contract["acceptance"]:
                item.update(verification="test", verification_hint=gap.TITLE)
            return dict(contract, summary=gap.TITLE, bindings=[], terms=[], questions=[]), {}
        if role == "reviewer":
            self.calls.append(role)
            e = docs["test_evidence"]
            self.assertIn('refundLabel(null!, "expired", true)', docs["diff"])
            self.assertEqual(e["candidate"]["failures"], 0)
            self.assertEqual(e["confirmed_plan"]["counts"], dict(update=3, add=6, keep=10))
            return dict(approved=True, reason="ok", checks=[dict(id=i, passed=True, reason="OK") for i in "AB"],
                        test_brief=[], standards_met=True, read_more=[], change_id=docs["change_id"],
                        evidence_id=docs["evidence_id"], maintenance_cost=dict(status="不适用",
                        explanation="no new paths", code_evidence=[], observed=[], inferred=[])), {}
        if role == "developer" and "prewrite_failure" in docs:
            self.calls.append(role)
            self.assertEqual(docs["prewrite_failure"]["actual"], "窗口复核")
            body = docs["sources"][gap.CORE]
            if self.variant == "again":
                body += "\n"
            else:
                body = body.replace(previous.TWO_CHANNELS, previous.WITH_FALLBACK)
            return dict(files=[dict(path=gap.CORE, content=body)], reason="保留旧调用"), {}
        result, receipt = copies.CopyWritebackTests.model(self, backend, model, role, docs, schema)
        if "compatibility" in schema["properties"]:
            result["compatibility"] = [gap.proposal(**({"action":"add"} if role == "tester" else {}))]
        if role == "developer" and self.variant == "correct":
            file, = result["files"]
            file["content"] = file["content"].replace(previous.TWO_CHANNELS, previous.WITH_FALLBACK)
        if role == "developer" and self.variant == "invalid":
            result["files"][0]["content"] += "\nexport const extra = true;\n"
        return result, receipt

    def run_case(self):
        self.assertNotIn("polyflowCopyCase", read(self.workspace/"package.json"))
        first, offline = self.begin_vitest()
        self.key = first["run_id"]
        self.assertIn("兼容保护", first["handoff"]["reply"])
        with patch.object(impact_execution, "prepare", side_effect=offline):
            result = self.confirm(first)
        self.assertEqual(self.key, result["run_id"])
        self.assertFalse(git(self.target, "status", "--porcelain").stdout)
        self.assertNotIn("null!", (self.workspace/gap.SPEC).read_text())
        self.assertFalse((self.state/"writebacks").exists())
        return first, result

    def test_first_bad_patch_is_rejected_before_review_and_frozen_suite_binds_the_repair(self):
        first, result = self.run_case()
        self.assertIn("delivery", result, result["handoff"])
        folder = Path(result["artifacts_dir"])
        e = read(folder/"evidence.json")
        guard = e["preflight"]
        self.assertEqual(guard["rejected"]["candidate"]["failures"], 1)
        self.assertEqual(guard["rejected"]["deliveries"]["tester"], e["deliveries"]["tester"])
        self.assertEqual(guard["probe"]["actual"], "窗口复核")
        self.assertEqual(guard["retry"]["actual"], "申请复核")
        self.assertEqual([e[k]["executed"] for k in ("candidate","individual_after","domain")], [12,19,48])
        self.assertEqual(self.calls, ["coordinator", "coordinator", "tester", "tester",
                                      "developer", "developer", "reviewer"])
        self.assertEqual(self.confirm(first)["handoff"], result["handoff"])
        self.assertEqual(self.launch.call_count, 2)
        self.assertIn("写回前拦截", result["handoff"]["reply"])
        offer = self.preview()
        self.assertEqual(offer["candidate_id"], e["change_id"])
        for name in ("rejected/individual_after/vitest.json", "rejected/tester.patch",
                     "preflight-probe/neutral/checks.json", "preflight-retry/candidate/vitest.json"):
            with self.subTest(name=name):
                path = folder/name
                before = path.read_bytes()
                path.write_bytes(b"{}")
                self.assertNotIn("delivery", server.status(self.key))
                with self.assertRaises(ValueError):
                    self.preview()
                path.write_bytes(before)
        self.assertEqual(self.preview(), offer)

    def test_correct_first_attempt_has_no_second_developer(self):
        self.variant = "correct"
        _, result = self.run_case()
        self.assertIn("delivery", result, result["handoff"])
        self.assertEqual(self.calls.count("developer"), 1)
        self.assertFalse(result["delivery"]["confirmed_plan"]["compatibility"]["repaired"])
        self.assertEqual(self.calls.count("reviewer"), 1)

    def test_config_transform_cannot_authorize_a_source_repair(self):
        self.variant = "correct"
        path = self.workspace/"vitest.config.ts"
        path.write_text(path.read_text().replace("defineConfig({", "defineConfig({" + previous.TRANSFORM))
        _, result = self.run_case()
        self.assertEqual(self.calls.count("developer"), 1)
        self.assertNotIn("reviewer", self.calls)
        self.assertNotIn("delivery", result)
        self.assertIn("配置干扰", result["handoff"]["reply"])

    def test_unapproved_code_is_not_loaded_even_by_the_probe(self):
        self.variant = "invalid"
        with patch("preflight_probe.check") as probe:
            _, result = self.run_case()
            probe.assert_not_called()
        self.assertNotIn("delivery", result)
        self.assertNotIn("reviewer", self.calls)
        self.assertEqual(self.calls.count("developer"), 1)

    def test_failed_retry_does_not_loop_or_request_review(self):
        self.variant = "again"
        _, result = self.run_case()
        self.assertEqual(self.calls.count("developer"), 2)
        self.assertIn("仍未通过", result["handoff"]["reply"])
        self.assertNotIn("delivery", result)
        self.assertNotIn("reviewer", self.calls)
        with self.assertRaises(ValueError):
            self.preview()
