"""A failed post-write compiler check needs a new, independently approved correction."""
import os
import unittest
from unittest.mock import patch

from common import git, read, save
import chat_session
import copy_typecheck
import impact_execution
import server
from test_copy_retry import snapshot
import test_impact_execution as execution
import test_impact_writeback as fixture
from workspace import view
from writeback_target import copy_binding


CORE = "lib/refund.ts"
INCOMPLETE = "if (status === 'active') return channel"


class CopyRepairIntegrationTests(unittest.TestCase):
    # Bind the same chat and copy as the normal flow, with an opt-in strict compiler gate.
    runner = fixture.CopyWritebackTests.runner
    start = fixture.CopyWritebackTests.start
    confirm = fixture.CopyWritebackTests.confirm
    begin_vitest = fixture.CopyWritebackTests.begin_vitest
    approved = fixture.CopyWritebackTests.approved
    preview = fixture.CopyWritebackTests.preview
    apply = fixture.CopyWritebackTests.apply

    def setUp(self):
        execution.ConfirmationTests.setUp(self)
        manifest = self.workspace/"package.json"
        package = read(manifest)
        package["scripts"]["check:copy-types"] = "tsc --noEmit --project tsconfig.copy.json"
        save(manifest, package)
        save(self.workspace/"tsconfig.copy.json", dict(compilerOptions=copy_typecheck.OPTIONS, include=["lib"]))
        self.target = self.root/"copy"
        with view(self.workspace) as (repo, _, _):
            git(repo, "clone", "--template=", "--no-local", "--no-hardlinks", "--", str(repo), str(self.target))
        self.config["writeback_copy"] = copy_binding(self.target, self.state, self.config)
        save(self.state/"config.json", self.config)

    def model(self, backend, model, role, docs, schema):
        if role == "tester" and "classification" in schema["properties"]:
            self.calls.append(role)
            observed = docs["observed"]
            self.assertEqual(observed["original_error"], observed["reproduction"]["diagnostics"])
            self.assertEqual(observed["original_error"][0]["code"], "TS2366")
            self.assertEqual(observed["control"]["status"], "passed")
            self.assertIn(INCOMPLETE, docs["failed_source"][CORE])
            self.assertNotIn(INCOMPLETE, docs["control_source"][CORE])
            return dict(classification="code", file=CORE, code="TS2366",
                        reason="修改后最后一个条件分支缺少兜底返回"), {}
        if role == "developer" and "repair_diagnosis" in docs:
            self.calls.append(role)
            self.assertEqual(docs["repair_diagnosis"]["code"], "TS2366")
            self.assertIn(INCOMPLETE, docs["sources"][CORE])
            fixed = docs["sources"][CORE].replace(INCOMPLETE, "return channel")
            return dict(files=[dict(path=CORE, content=fixed)], reason="补全最后一种状态的返回"), {}
        if role == "reviewer" and "repair_diagnosis" in docs:
            self.assertIn(INCOMPLETE, docs["repair_diff"])
            self.assertEqual(docs["test_evidence"]["typecheck"]["status"], "passed")
        result, note = fixture.CopyWritebackTests.model(self, backend, model, role, docs, schema)
        if role == "developer":
            # The original behavior is defined for all fixture values, but strict tsc rejects the missing return.
            file, = result["files"]
            self.assertEqual(file["content"].count("return channel"), 1)
            file["content"] = file["content"].replace("return channel", INCOMPLETE)
        return result, note

    def test_code_failure_repairs_same_job_and_requires_a_fresh_copy_approval(self):
        original = snapshot(self.workspace)
        head = git(self.target, "rev-parse", "HEAD").stdout
        _, first = self.approved()
        v1 = snapshot(first)
        old_evidence = read(first/"evidence.json")
        count = old_evidence["candidate"]["executed"]
        self.assertGreater(count, 0)
        role_count, worker_count = len(self.calls), self.launch.call_count
        initial = self.preview()
        token = initial["approval_id"]
        # Defer the worker until the first reply, retaining the worker's active lock as in production.
        pending = []
        self.launch.side_effect = lambda job, active, _: pending.append((job, os.dup(active.fileno())))
        try:
            failed = self.apply(token)
            self.assertEqual(failed["status"], "repair_started")
            self.assertEqual(failed["run_id"], self.key)
            self.assertIn(INCOMPLETE, (self.target/CORE).read_text())
            check = read(self.receipts/"regression/checks.json")
            self.assertEqual((check["status"], check["executed"]), ("passed", count))
            self.assertEqual(check["typecheck"]["diagnostics"][0]["code"], "TS2366")
            written = snapshot(self.target)
            history = snapshot(self.receipts)
            (job, _), = pending
            self.assertEqual(job.name, self.key)
            with patch("copy_repair.prepare", side_effect=self.prepare.side_effect), \
                    patch.object(impact_execution, "prepare", side_effect=self.prepare.side_effect):
                server.work(self.key)
        finally:
            for _, fd in pending:
                os.close(fd)

        status = server.status(self.key)
        self.assertEqual(status.get("version"), 2, status.get("error") or status["handoff"])
        self.assertIn("copy_repair", status)
        chat = chat_session.control("chat_status", self.state, self.identity, server.status)
        self.assertEqual(chat["job_version"], 2)
        self.assertEqual(chat["copy_repair"]["typecheck"], "passed")
        self.assertEqual(chat["handoff"], status["handoff"])
        self.assertEqual(self.calls[role_count:], ["tester", "developer", "reviewer"])
        self.assertEqual(snapshot(self.target), written)
        second = job/"confirmed/repair/artifacts"
        evidence = read(second/"evidence.json")
        self.assertEqual(evidence["prior_evidence_id"], initial["evidence_id"])
        self.assertEqual(evidence["tests"], old_evidence["tests"])
        observed = evidence["repair_diagnosis"]["observed"]
        repeated = observed["reproduction"]
        self.assertEqual(repeated["diagnostics"], check["typecheck"]["diagnostics"])
        self.assertEqual(repeated["snapshot_sha256"], old_evidence["candidate"]["snapshot_sha256"])
        self.assertNotEqual(repeated["snapshot_sha256"], observed["control"]["snapshot_sha256"])
        self.assertEqual(repeated["lock_sha256"], observed["control"]["lock_sha256"])
        self.assertNotEqual(repeated["cwd"], check["typecheck"]["cwd"])
        self.assertEqual(evidence["typecheck"]["status"], "passed")
        self.assertEqual((second/"tester.patch").read_bytes(), (first/"tester.patch").read_bytes())
        offer = self.preview()
        self.assertEqual(offer["files"], [CORE])
        self.assertEqual(offer["diff"].encode(), (second/"repair.patch").read_bytes())
        self.assertNotEqual(offer["candidate_id"], initial["candidate_id"])
        self.assertNotEqual(offer["evidence_id"], initial["evidence_id"])
        approval = offer["approval_id"]
        self.assertNotEqual(approval, token)
        with self.assertRaises(ValueError):
            self.apply(token)
        self.assertEqual(snapshot(self.target), written)
        receipts = self.receipts.parent/"v2"
        for path in (self.target/CORE, self.target/"specs/page.spec.ts", second/"repair.patch",
                     second.parent/"control/typecheck.log",
                     second/"review.json", second/"typecheck/typecheck.log", second/"candidate/vitest.json"):
            with self.subTest(path=path):
                raw = path.read_bytes()
                path.write_bytes(raw + b"\n// local edit")
                changed = snapshot(self.target)
                with self.assertRaises(ValueError):
                    self.apply(approval)
                self.assertEqual(snapshot(self.target), changed)
                self.assertFalse((receipts/"applying.json").exists())
                path.write_bytes(raw)

        before = snapshot(self.target)
        result = self.apply(approval)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["run_id"], self.key)
        regression = result["regression"]
        self.assertEqual((regression["status"], regression["executed"]), ("passed", count))
        self.assertEqual(regression["typecheck"]["status"], "passed")
        self.assertEqual(regression["snapshot_sha256"], evidence["candidate"]["snapshot_sha256"])
        self.assertNotEqual(regression["typecheck"]["cwd"], evidence["typecheck"]["cwd"])
        after = snapshot(self.target)
        self.assertEqual({p for p in after.keys() | before.keys() if before.get(p) != after.get(p)},
                         {self.target/CORE})
        self.assertNotIn(INCOMPLETE, (self.target/CORE).read_text())
        self.assertTrue((receipts/"applied.json").is_file())
        complete = snapshot(receipts)
        self.assertEqual(self.apply(approval)["status"], "already_applied")
        self.assertEqual(self.preview()["status"], "already_applied")
        self.assertEqual(snapshot(receipts), complete)
        self.assertEqual(snapshot(self.target), after)
        final = server.status(self.key)
        self.assertEqual(final["handoff"]["phase"], "written_back")
        self.assertEqual(final["copy_regression"], regression)
        self.assertEqual(self.launch.call_count, worker_count + 1)
        self.assertEqual(self.calls[role_count:], ["tester", "developer", "reviewer"])
        self.assertEqual(self.prepare.call_count, 2)
        self.assertEqual(snapshot(first), v1)
        self.assertEqual(snapshot(self.receipts), history)
        self.assertEqual(snapshot(self.workspace), original)
        self.assertEqual(git(self.target, "rev-parse", "HEAD").stdout, head)
        self.assertFalse(git(self.target, "diff", "--cached").stdout)
