"""Real copy checks: same failed business assertion, three distinct repair decisions."""
import os
import unittest
from unittest.mock import patch

import chat_session
from common import git, read, save
import copy_typecheck
import impact_execution
import server
from test_copy_retry import snapshot
import test_impact_execution as execution
import test_impact_writeback as fixture
from workspace import view
from writeback_target import copy_binding


CORE = "lib/refund.ts"
LEGACY = "历史订单渠道为 null 时沿用原有规则，活动取消且过期未核销仍显示「申请复核」。"
REQUIREMENT = "取消场次过期未核销票，线上显示「线上复核」，窗口显示「窗口复核」。" + LEGACY + "其他不变。"
TWO_CHANNELS = "(channel === 'web' ? '线上复核' : '窗口复核')"
WITH_FALLBACK = "(channel === 'web' ? '线上复核' : channel === 'desk' ? '窗口复核' : '申请复核')"
TRANSFORM = """
  plugins: [{
    name: 'stale-copy-wording',
    enforce: 'pre',
    transform(source, id) {
      if (id.endsWith('/lib/refund.ts') && source.includes("channel === 'desk'")) {
        return source.replace("'申请复核'", "'转换后的文案'");
      }
    },
  }],
"""


class BusinessCopyTests(unittest.TestCase):
    runner = fixture.CopyWritebackTests.runner
    confirm = fixture.CopyWritebackTests.confirm
    begin_vitest = fixture.CopyWritebackTests.begin_vitest
    approved = fixture.CopyWritebackTests.approved
    preview = fixture.CopyWritebackTests.preview
    apply = fixture.CopyWritebackTests.apply

    def project(self, cause):
        execution.ConfirmationTests.setUp(self)
        self.cause = cause
        manifest = self.workspace/"package.json"
        package = read(manifest)
        package["scripts"]["check:copy-types"] = "tsc --noEmit --project tsconfig.copy.json"
        package["polyflowCopyCase"] = dict(file=CORE, function="refundLabel", args=[None, "expired", True],
                                            expected="窗口复核" if cause == "test" else "申请复核")
        save(manifest, package)
        save(self.workspace/"tsconfig.copy.json", dict(compilerOptions=copy_typecheck.OPTIONS, include=["lib"]))
        if cause == "environment":
            config = self.workspace/"vitest.config.ts"
            config.write_text(config.read_text().replace("defineConfig({", "defineConfig({" + TRANSFORM))
        self.target = self.root/"copy"
        with view(self.workspace) as (repo, _, _):
            git(repo, "clone", "--template=", "--no-local", "--no-hardlinks", "--", str(repo), str(self.target))
        self.config["writeback_copy"] = copy_binding(self.target, self.state, self.config)
        save(self.state/"config.json", self.config)

    def start(self):
        request = dict(workflow="impact-preview", title=REQUIREMENT, request_id="one")
        return chat_session.dispatch_job(self.state, self.identity, None, request, server.start_job)

    def model(self, backend, model, role, docs, schema):
        if role == "coordinator" and "requirement_sources" in docs:
            self.calls.append(role)
            return dict(summary=REQUIREMENT, bindings=[], questions=[], terms=[], acceptance=[
                dict(id="A", verification="test", verification_hint=REQUIREMENT,
                     evidence=[dict(ref="chat", quote=REQUIREMENT)])]), {}
        if role == "tester" and "classification" in schema["properties"]:
            self.calls.append(role)
            self.assertIn(LEGACY, str(docs["contract"]))
            # The role double sees actual observations, not the scenario label.
            rows = docs["observed"]
            if rows["reproduction"]["case"]["expected"] != "申请复核":
                finding = "test"
            elif rows["neutral"]["actual"] == "申请复核":
                finding = "environment"
            else:
                finding = "code"
            reason = {"code": "把 null 当成了窗口，未保留历史兜底。",
                      "test": "项目副本用例把历史渠道的期望写成了窗口复核，与需求不符。",
                      "environment": "只有启用项目转换插件时输出才变了。"}[finding]
            return dict(classification=finding, file=CORE, code="business", reason=reason,
                        expected="申请复核", quote=LEGACY), {}
        if role == "developer" and "repair_diagnosis" in docs:
            self.calls.append(role)
            self.assertEqual(self.cause, "code")
            self.assertEqual(docs["repair_diagnosis"]["classification"], "code")
            self.assertIn(TWO_CHANNELS, docs["sources"][CORE])
            fixed = docs["sources"][CORE].replace(TWO_CHANNELS, WITH_FALLBACK)
            return dict(files=[dict(path=CORE, content=fixed)], reason="区分两个渠道，保留历史票兜底"), {}
        if role == "reviewer" and "repair_diagnosis" in docs:
            self.assertEqual(self.cause, "code")
            self.assertIn(WITH_FALLBACK, docs["repair_diff"])
            self.assertEqual(docs["test_evidence"]["business"]["status"], "passed")
        result, note = fixture.CopyWritebackTests.model(self, backend, model, role, docs, schema)
        if role == "developer":
            file, = result["files"]
            self.assertIn(TWO_CHANNELS, file["content"])
            if self.cause != "code":
                file["content"] = file["content"].replace(TWO_CHANNELS, WITH_FALLBACK)
        return result, note

    def diagnose(self, cause):
        self.project(cause)
        self.original = snapshot(self.workspace)
        _, self.first = self.approved()
        self.old = snapshot(self.first)
        self.old_evidence = read(self.first/"evidence.json")
        self.assertEqual(self.old_evidence["domain"]["executed"], 48)
        self.offer = self.preview()
        self.role_count = len(self.calls)
        pending = []
        self.launch.side_effect = lambda job, active, _: pending.append((job, os.dup(active.fileno())))
        try:
            failed = self.apply(self.offer["approval_id"])
            self.assertEqual(failed["run_id"], self.key)
            self.assertEqual(failed["regression"]["typecheck"]["status"], "passed")
            first_case = failed["regression"]["business"]
            self.assertEqual(first_case["status"], "failed")
            self.assertEqual(first_case["actual"], {"code":"窗口复核", "test":"申请复核",
                                                    "environment":"转换后的文案"}[cause])
            self.assertEqual(first_case["case"]["expected"], "窗口复核" if cause == "test" else "申请复核")
            checks = read(self.receipts/"regression/checks.json")
            self.assertEqual(checks["status"], "passed")
            self.assertEqual(checks["executed"], self.old_evidence["candidate"]["executed"])
            self.assertEqual(failed["status"], "repair_started")
            self.written, self.history = snapshot(self.target), snapshot(self.receipts)
            (job, _), = pending
            self.assertEqual(job.name, self.key)
            self.root_repair = job/"confirmed/repair"
            with patch("copy_repair.prepare", side_effect=self.prepare.side_effect), \
                    patch.object(impact_execution, "prepare", side_effect=self.prepare.side_effect):
                server.work(self.key)
        finally:
            for _, fd in pending:
                os.close(fd)
        status = server.status(self.key)
        self.assertEqual(status["state"], "finished", status.get("error"))
        diagnosis = read(self.root_repair/"diagnosis.json")
        self.assertEqual(diagnosis["classification"], cause, diagnosis.get("reason"))
        pairs = {key:read(self.root_repair/key/"business.json")
                 for key in ("reproduce", "control", "neutral", "reference")}
        self.assertEqual(pairs["reproduce"]["actual"], first_case["actual"])
        self.assertEqual(pairs["neutral"]["actual"], "窗口复核" if cause == "code" else "申请复核")
        self.assertEqual(pairs["control"]["actual"], "申请复核")
        self.assertEqual(pairs["reference"]["actual"], "申请复核")
        self.assertEqual({row["lock_sha256"] for row in pairs.values()}, {first_case["lock_sha256"]})
        self.assertEqual(len({row["cwd"] for row in [first_case, *pairs.values()]}), 5)
        self.assertEqual(snapshot(self.target), self.written)
        self.check_originals()
        return status

    def check_originals(self):
        self.assertEqual(snapshot(self.first), self.old)
        self.assertEqual(snapshot(self.receipts), self.history)
        self.assertEqual(snapshot(self.workspace), self.original)
        self.assertFalse(git(self.target, "diff", "--cached").stdout)

    def stopped(self, cause):
        status = self.diagnose(cause)
        self.assertEqual(status.get("version", 1), 1)
        self.assertNotIn("copy_repair", status)
        self.assertEqual(status["copy_diagnosis"]["classification"], cause)
        self.assertNotIn("observed", status["copy_diagnosis"])
        public = chat_session.control("chat_status", self.state, self.identity, server.status)
        self.assertEqual(public["copy_diagnosis"], status["copy_diagnosis"])
        self.assertEqual(status["copy_regression"]["status"], "failed")
        # A stale diagnosis must no longer be presented as a verified fact.
        path = self.root_repair/"reference/vitest.json"
        path.write_bytes(b"{}")
        stale = server.status(self.key)
        self.assertEqual(stale["copy_diagnosis"]["classification"], "uncertain")
        self.assertEqual(snapshot(self.target), self.written)
        self.assertEqual(self.calls[self.role_count:], ["tester"])
        self.assertFalse((self.root_repair/"artifacts").exists())
        self.assertFalse((self.receipts.parent/"v2").exists())

    def test_wrong_project_expectation_does_not_modify_product_code(self):
        self.stopped("test")

    def test_transform_plugin_does_not_trigger_a_source_code_workaround(self):
        self.stopped("environment")

    def test_code_defect_requires_fresh_review_and_copy_approval(self):
        status = self.diagnose("code")
        self.assertEqual(status["version"], 2)
        self.assertIn("copy_repair", status)
        self.assertEqual(self.calls[self.role_count:], ["tester", "developer", "reviewer"])
        out = self.root_repair/"artifacts"
        evidence = read(out/"evidence.json")
        self.assertEqual(evidence["business"]["status"], "passed")
        self.assertEqual(evidence["typecheck"]["status"], "passed")
        self.assertEqual(evidence["prior_evidence_id"], self.offer["evidence_id"])
        self.assertEqual(evidence["tests"], self.old_evidence["tests"])
        self.assertEqual((out/"tester.patch").read_bytes(), (self.first/"tester.patch").read_bytes())
        delta = self.preview()
        self.assertEqual(delta["files"], [CORE])
        self.assertEqual(delta["diff"].encode(), (out/"repair.patch").read_bytes())
        self.assertNotEqual(delta["evidence_id"], self.offer["evidence_id"])
        with self.assertRaises(ValueError):
            self.apply(self.offer["approval_id"])
        self.assertEqual(snapshot(self.target), self.written)
        approval = delta["approval_id"]
        for path in (out/"business/vitest.json", self.root_repair/"neutral/vitest.json"):
            raw = path.read_bytes()
            path.write_bytes(b"{}")
            with self.assertRaises(ValueError):
                self.apply(approval)
            self.assertEqual(snapshot(self.target), self.written)
            path.write_bytes(raw)
        result = self.apply(approval)
        self.assertEqual((result["run_id"], result["status"]), (self.key, "applied"))
        regression = result["regression"]
        self.assertEqual(regression["status"], "passed")
        self.assertEqual(regression["business"]["status"], "passed")
        self.assertEqual(regression["business"]["actual"], "申请复核")
        self.assertNotEqual(regression["business"]["cwd"], evidence["business"]["cwd"])
        self.assertEqual(regression["typecheck"]["status"], "passed")
        self.assertEqual(regression["snapshot_sha256"], evidence["candidate"]["snapshot_sha256"])
        written = snapshot(self.target)
        self.assertEqual({p for p in written.keys() | self.written.keys() if written.get(p) != self.written.get(p)},
                         {self.target/CORE})
        self.assertIn(WITH_FALLBACK, (self.target/CORE).read_text())
        receipts = self.receipts.parent/"v2"
        self.assertTrue((receipts/"applied.json").is_file())
        self.assertTrue((receipts/"regression/business").is_dir())
        completed = snapshot(receipts)
        self.assertEqual(self.apply(approval)["status"], "already_applied")
        self.assertEqual(snapshot(receipts), completed)
        self.assertEqual(snapshot(self.target), written)
        self.assertEqual(server.status(self.key)["handoff"]["phase"], "written_back")
        self.check_originals()
