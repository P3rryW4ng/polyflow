"""A preview is read-only until the bound chat confirms that exact version."""
import os
from pathlib import Path
import shutil
import sys
from unittest.mock import patch
import unittest

import apply_change
import chat_session
from common import WorkflowError, git, read, save, sha, snapshot_digest
import impact_execution as run
import impact_preview
import server
import test_impact_preview as fixture
from typescript_vitest import Vitest


class ConfirmationTests(unittest.TestCase):
    # Share the in-process worker and five-layer project with the read-only suite.
    setUp = fixture.PreviewJobTests.setUp
    runner = fixture.PreviewJobTests.runner
    start = fixture.PreviewJobTests.start

    def model(self, backend, model, role, docs, schema):
        if "confirmed" in docs:
            self.calls.append(role)
            self.assertEqual(role, "tester")
            self.assertNotIn("sources", docs)
            proposal = docs["confirmed"]
            for item in proposal["add"]:
                item["title"] = "覆盖 " + item["input"]
            return dict(proposal, questions=[]), {}
        if role == "developer":
            self.calls.append(role)
            self.assertNotIn("history", docs)
            path = docs["owned_file"]
            source = docs["sources"][path].replace("'申请复核'", "(channel === 'web' ? '线上复核' : '窗口复核')")
            return dict(files=[dict(path=path, content=source)], reason="复用原函数"), {}
        if role == "reviewer":
            self.calls.append(role)
            self.assertEqual(docs["confirmed_preview"]["counts"], dict(update=3, add=5, keep=10))
            self.assertIn("specs/refund.spec.ts", docs["diff"])
            self.assertEqual(docs["test_evidence"]["domain"]["executed"], 48)
            self.assertEqual(docs["source_selection"]["binding"]["snapshot_sha256"],
                             docs["test_evidence"]["candidate"]["snapshot_sha256"])
            return dict(approved=True, reason="ok", checks=[dict(id="A",passed=True,reason="OK")],
                        test_brief=[], standards_met=True, read_more=[], change_id=docs["change_id"],
                        evidence_id=docs["evidence_id"], maintenance_cost=dict(status="不适用",
                        explanation="no new paths", code_evidence=[], observed=[], inferred=[])), {}
        return fixture.PreviewJobTests.model(self, backend, model, role, docs, schema)

    def confirm(self, first, token=None):
        return chat_session.confirm_bound_preview(self.state, self.identity, first["run_id"],
            token or first["handoff"]["preview_id"], server.confirm_preview)

    def test_wrong_receipt_or_changed_snapshot_rejected_before_worker_or_state_change(self):
        first = self.start()
        status = Path(first["status_file"])
        old = status.read_bytes()
        with self.assertRaisesRegex(ValueError, "标识"):
            self.confirm(first, "0"*64)
        for path in (self.workspace/"lib/refund.ts", self.workspace/"specs/page.spec.ts",
                     self.workspace/"package-lock.json", Path(first["artifacts_dir"])/"standards.json"):
            data = path.read_bytes()
            path.write_bytes(data+b" ")
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.confirm(first)
            path.write_bytes(data)
            self.assertEqual(status.read_bytes(), old)
        self.assertEqual(self.calls, ["coordinator"])
        self.launch.assert_called_once()
        self.assertFalse((status.parent/"confirmed").exists())

    def test_git_index_hint_cannot_hide_a_modified_source(self):
        # Build a temporary Git snapshot, never commit to the working project.
        from workspace import view
        with view(self.workspace) as (repo, _, __):
            shutil.copytree(repo/".git", self.workspace/".git")
        first = self.start()
        git(self.workspace, "update-index", "--assume-unchanged", "lib/refund.ts")
        (self.workspace/"lib/refund.ts").write_text("export const changed = true;")
        self.assertFalse(git(self.workspace,"status","--porcelain").stdout)
        with self.assertRaisesRegex(ValueError, "旧确认无效"):
            self.confirm(first)
        self.launch.assert_called_once()

    def test_unresolved_and_missing_direct_test_file_never_authorize_development(self):
        self.inspect.side_effect = WorkflowError("不明确")
        first = self.start()
        self.assertNotIn("preview_id", first["handoff"])
        with self.assertRaisesRegex(ValueError,"没有可确认"):
            self.confirm(first, first["result"]["preview_sha256"])
        self.inspect.side_effect = None
        self.inspect.return_value = dict(parameters=["x"], changes=[dict(input="i1", core_args=[True],
            expected="abc", acceptance="A", quote="显示「abc」")], counts=dict(update=0,add=1,keep=0),
            layers=[dict(file="a",function="name",transfer="",decisions=[dict(action="add", input="i1",
                args=[],expected="abc")])])
        second = server.start_job(fixture.TITLE, workflow="impact-preview")
        self.assertIn("没有可安全追加", second["handoff"]["reply"])
        self.assertNotIn("can_confirm_preview", second["handoff"])
        with self.assertRaisesRegex(ValueError, "没有可安全追加"):
            server.confirm_preview(second["run_id"], second["result"]["preview_sha256"])
        self.assertEqual(self.launch.call_count, 2)

    def test_legacy_plan_is_readable_but_cannot_be_confirmed(self):
        with patch.object(impact_preview, "BOUND_INPUTS", impact_preview.SOURCES):
            first = self.start()
        old = server.status(first["run_id"])["handoff"]
        self.assertEqual(old["phase"], "impact_preview")
        self.assertNotIn("preview_id", old)
        with self.assertRaisesRegex(ValueError, "旧预览"):
            self.confirm(first, first["result"]["preview_sha256"])

    def test_worker_rechecks_after_acceptance_and_replay_never_relaunches(self):
        first = self.start()
        def worker(job, *_):
            (self.workspace/"lib/refund.ts").write_text("export const changed = true;")
            server.work(job.name)
        self.launch.side_effect = worker
        with patch.object(run, "prepare") as install:
            blocked = self.confirm(first)
            duplicate = self.confirm(first)
        install.assert_not_called()
        self.assertEqual(blocked["handoff"]["phase"], "blocked")
        self.assertIn("旧确认无效", blocked["handoff"]["reply"])
        self.assertEqual(duplicate["impact_confirmation"], blocked["impact_confirmation"])
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual(self.calls, ["coordinator"])

    def test_replay_during_first_execution_does_not_start_a_second_worker(self):
        first = self.start()
        handles = []
        def hold(job, active, _):
            handles.append(os.dup(active.fileno()))
        self.launch.side_effect = hold
        try:
            result = self.confirm(first)
            self.assertEqual(result["state"], "running")
            self.assertEqual(self.confirm(first)["impact_confirmation"], result["impact_confirmation"])
            with self.assertRaisesRegex(ValueError, "不一致"):
                self.confirm(first, "1"*64)
            self.assertEqual(self.launch.call_count, 2)
        finally:
            for fd in handles:
                os.close(fd)

    def begin_vitest(self):
        deps = Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent
        if not (deps/"vitest").is_dir():
            self.skipTest("needs the locked Vitest dependencies")
        self.inspect.side_effect = fixture.PreviewJobTests.original_inspect
        first = self.start()
        def offline(folder, files, plan):
            return Vitest(Path(shutil.which("node")).resolve(), Path(shutil.which("npm")).resolve(),
                          deps, plan, ["offline-test-fixture"], sha(files["package-lock.json"][0]))
        return first, offline

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                         and shutil.which("node") and shutil.which("npm"), "needs local macOS TS toolchain")
    def test_same_job_runs_real_vitest_and_only_replays_intact_receipts(self):
        first, offline = self.begin_vitest()
        frozen = Path(first["artifacts_dir"])
        before = {p:p.read_bytes() for p in frozen.iterdir()}
        with patch.object(run, "prepare", side_effect=offline):
            result = self.confirm(first)
            self.assertEqual(result["handoff"]["phase"], "confirmed_preview_passed", result["result"].get("reason"))
            self.assertEqual(result["execution"]["phase"], "confirmed_preview_passed")
            self.assertEqual(result["impact_confirmation"]["assertions"], 18)
            self.assertEqual(result["impact_confirmation"]["combinations"], 48)
            self.assertEqual(result["delivery"]["actual_tests"]["candidate"]["executed"], 11)
            self.assertEqual(self.confirm(first)["handoff"], result["handoff"])
        self.assertEqual(result["run_id"], first["run_id"])
        self.assertEqual(before, {p:p.read_bytes() for p in frozen.iterdir()})
        self.assertEqual(self.calls, ["coordinator", "coordinator", "tester", "tester", "developer", "reviewer"])
        self.assertEqual(self.launch.call_count, 2)
        self.assertIn("申请复核", (self.workspace/"lib/refund.ts").read_text())
        out = Path(result["artifacts_dir"])
        with self.assertRaisesRegex(ValueError,"不能写回"):
            server.apply_change(result["run_id"], True)
        with self.assertRaisesRegex(ValueError,"不能写回"):
            apply_change.apply_job(self.config, out)
        for name in ("candidate/vitest.json", "domain/vitest.json", "individual_before/checks.json",
                     "tester.patch", "developer.patch", "review.json", "change.patch"):
            path = out/name
            original = path.read_bytes()
            path.write_bytes(b"{}")
            status = self.confirm(first)
            self.assertNotIn("delivery", status, name)
            self.assertEqual(status["handoff"]["phase"], "needs_revalidation", name)
            path.write_bytes(original)
        self.assertEqual(self.launch.call_count, 2)

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                         and shutil.which("node") and shutil.which("npm"), "needs local macOS TS toolchain")
    def test_repair_keeps_original_assertions_and_reviews_only_the_retested_version(self):
        import copy_typecheck
        from delivery import delivery_summary
        manifest = self.workspace/"package.json"
        package = read(manifest)
        package["scripts"]["check:copy-types"] = "tsc --noEmit --project tsconfig.copy.json"
        save(manifest, package)
        save(self.workspace/"tsconfig.copy.json", dict(compilerOptions=copy_typecheck.OPTIONS, include=["lib"]))
        first, offline = self.begin_vitest()
        core = "lib/refund.ts"
        guard = "if (status === 'active') return channel"

        def model(backend, model, role, docs, schema):
            if role == "developer" and "repair_diagnosis" in docs:
                self.calls.append(role)
                self.assertEqual(docs["repair_diagnosis"]["code"], "TS2366")
                self.assertIn(guard, docs["sources"][core])
                fixed = docs["sources"][core].replace(guard, "return channel")
                return dict(files=[dict(path=core, content=fixed)], reason="保留所有渠道和状态的返回行为"), {}
            if role == "reviewer" and "repair_diagnosis" in docs:
                self.assertIn(guard, docs["repair_diff"])
                self.assertNotIn("specs/", docs["repair_diff"])
                self.assertEqual(docs["test_evidence"]["typecheck"]["status"], "passed")
            response, note = self.model(backend, model, role, docs, schema)
            if role == "developer":
                file, = response["files"]
                file["content"] = file["content"].replace("return channel", guard)
            return response, note

        self.enterContext(patch("providers.call_role", side_effect=model))
        self.enterContext(patch.object(run, "prepare", side_effect=offline))
        approved = self.confirm(first)
        old = Path(approved["artifacts_dir"])
        job = Path(first["status_file"]).parent
        out = job/"confirmed"/"repair"/"artifacts"
        before = {p:p.read_bytes() for p in old.rglob("*") if p.is_file()}
        # First candidate passes every Vitest check, but TypeScript cannot prove the final return.
        self.assertEqual(approved["delivery"]["actual_tests"]["candidate"]["executed"], 11)
        copy = self.root/"failed"
        shutil.copytree(self.workspace, copy)
        git(copy, "apply", "-", data=before[old/"change.patch"])
        plan = read(old/"project.json")
        failed = {name:((copy/name).read_bytes(), False) for name in plan["snapshot_files"]}
        precheck = self.root/"type-error"
        precheck.mkdir()
        result = copy_typecheck.run(offline(None, failed, plan), failed, precheck)
        error, = result["diagnostics"]
        self.assertEqual((error["file"], error["code"]), (core, "TS2366"))
        diagnosis = dict(error, classification="code")
        tampered = failed | {"specs/page.spec.ts": (b"", False)}
        with self.assertRaises(WorkflowError):
            run.repair_confirmed(job, self.config, out, tampered, diagnosis, None)
        self.assertFalse(out.exists())
        report = run.repair_confirmed(job, self.config, out, failed, diagnosis, None)
        self.assertEqual(report["status"], "passed", report.get("reason"))
        self.assertEqual(self.calls[6:], ["developer", "reviewer"])
        self.assertNotEqual(report["evidence_id"], approved["result"]["evidence_id"])
        self.assertNotEqual(report["change_id"], approved["result"]["change_id"])
        self.assertEqual((out/"tester.patch").read_bytes(), before[old/"tester.patch"])
        self.assertEqual(before, {p:p.read_bytes() for p in old.rglob("*") if p.is_file()})
        evidence = read(out/"evidence.json")
        self.assertEqual(evidence["tests"], read(old/"evidence.json")["tests"])
        self.assertEqual(evidence["prior_evidence_id"], approved["result"]["evidence_id"])
        self.assertEqual(evidence["repair_patch_sha256"], sha((out/"repair.patch").read_bytes()))
        self.assertEqual(evidence["repair_diagnosis"], diagnosis)
        self.assertEqual(evidence["typecheck"]["snapshot_sha256"], evidence["candidate"]["snapshot_sha256"])
        self.assertEqual(delivery_summary(out, report)["review"]["evidence_id"], report["evidence_id"])
        git(copy, "apply", "-", data=(out/"repair.patch").read_bytes())
        updated = {name:((copy/name).read_bytes(), False) for name in plan["snapshot_files"]}
        self.assertEqual([p for p in failed if failed[p] != updated[p]], [core])
        self.assertEqual(snapshot_digest(updated), evidence["candidate"]["snapshot_sha256"])


class CheckTests(unittest.TestCase):
    def test_unchanged_values_are_compared_without_string_coercion(self):
        from types import SimpleNamespace
        flag = dict(name="x", values=[False,True])
        steps = {"f.ts":dict(name="f", parameters=[flag], explicitString=True),
                 "a.ts":dict(name="a", parameters=[flag], prefix="label", specifier="./f",
                             imported="f", args=[{"param":"x"}])}
        runner = SimpleNamespace(plan=dict(production_files=list(steps),test_files=["a.spec.ts"]))
        files = {p:(b"",False) for p in steps}
        args = (runner, files, {"f.ts": (b"",False)}, dict(changes=[dict(input="i2",expected="ok")]))
        with patch.object(run.trace,"parse",return_value=steps):
            checks, keys = run._domain_checks(*args)
        self.assertEqual(len(keys), 4)
        spec = checks["a.spec.ts"][0].decode()
        self.assertIn('.toBe(prior(false))', spec)
        self.assertIn('.toBe("label" + prior(false))', spec)
        changed = dict(steps, **{"f.ts": dict(steps["f.ts"], explicitString=False)})
        with patch.object(run.trace, "parse", side_effect=[steps, changed]), self.assertRaises(WorkflowError):
            run._domain_checks(*args)

    def test_same_number_of_failures_in_different_methods_is_not_a_match(self):
        expected = {("file","suite","old"):"passed", ("file","suite","new"):"failed"}
        cases = [dict(source="file",class_name="suite",method_name=key,status=value)
                 for key,value in (("old","failed"),("new","passed"))]
        with self.assertRaises(WorkflowError):
            run._expect(dict(cases=cases,status="tests_failed",executed=2,failures=1,errors=0,skipped=0),expected)
