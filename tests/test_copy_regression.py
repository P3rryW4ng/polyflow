"""Fresh copy checks and replay with the actual Vitest adapter and controlled reports."""
from copy import deepcopy
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, materialize, read, save, sha, snapshot_digest
import copy_regression as regression
from typescript_vitest import PROFILE, Vitest

COMMAND = ["npm", "--ignore-scripts", "run", "check:tickets", "--", "--reporter=json"]
SOURCE = "specs/refund.spec.ts"


class CopyRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.out = self.root/"results"/"regression"
        self.files = {"package.json":(b"{}",False), "package-lock.json":(b"locked",False),
                      SOURCE:(b"tests",False), "lib/refund.ts":(b"production",True)}
        self.plan = dict(profile=PROFILE, commands=[COMMAND], test_files=[SOURCE], test_roots=["specs"])
        cases = [dict(source=SOURCE, class_name="refund", method_name=name, status="passed")
                 for name in ("web","desk")]
        self.approved = dict(cwd="/previous/candidate", profile=PROFILE, status="passed", exit_code=0,
            cases=cases, executed=2, skipped=0, failures=0, errors=0,
            command=COMMAND+["--outputFile","/previous/candidate-runner/vitest.json"],
            case_artifact_sha256=sha(b"previous"), lock_sha256=sha(self.files["package-lock.json"][0]),
            snapshot_sha256=snapshot_digest(self.files))
        self.evidence = dict(gate=True, candidate=self.approved)
        self.install = self.enterContext(patch.object(regression, "prepare", side_effect=self.prepare))
        self.execution = self.enterContext(patch("project._run_bounded", side_effect=self.execute))
        self.cases = list(reversed(deepcopy(cases)))
        self.exit_code = 0
        self.edit = None

    def prepare(self, folder, files, plan):
        self.assertEqual((files,plan), (self.files,self.plan))
        self.assertEqual(folder.name, "dependencies")
        deps = folder/"node_modules"
        deps.mkdir(parents=True)
        return Vitest(Path("/usr/bin/true"), Path("/usr/bin/true"), deps, plan, [], self.approved["lock_sha256"])

    def execute(self, argv, work, env):
        self.assertEqual(argv[5:-2], COMMAND[1:])
        self.assertEqual(argv[-2], "--outputFile")
        for path,(body,_) in self.files.items():
            self.assertEqual((work/path).read_bytes(), body)
        rows = [dict(ancestorTitles=[c["class_name"]], title=c["method_name"], status=c["status"],
                     failureMessages=["AssertionError: mismatch"] if c["status"] == "failed" else [])
                for c in self.cases]
        report = dict(success=True, numTotalTests=len(rows), numPassedTests=len(rows), numFailedTests=0,
                      numPendingTests=0, numTodoTests=0, numFailedTestSuites=0, numPendingTestSuites=0,
                      testResults=[dict(name=str(work/SOURCE), status="passed", assertionResults=rows)])
        if self.edit:
            self.edit(work,report)
        save(Path(argv[-1]), report)
        return self.exit_code, b"real log", b""

    def check(self):
        return regression.run(self.files, self.plan, self.evidence, self.out)

    def verify(self, summary):
        return regression.verify(self.files, self.plan, self.evidence, self.out, summary)

    def test_executes_once_without_changing_the_copy_and_replays_after_cleanup(self):
        original = deepcopy((self.files,self.evidence))
        summary = self.check()
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["executed"], 2)
        self.assertNotEqual(summary["case_artifact_sha256"], self.approved["case_artifact_sha256"])
        self.assertFalse(Path(read(self.out/"checks.json")["cwd"]).exists())
        self.assertTrue(self.verify(summary))
        self.assertEqual((self.files,self.evidence), original)
        with self.assertRaises(WorkflowError):
            self.check()
        self.execution.assert_called_once()
        self.install.assert_called_once()

    def test_invalid_approved_snapshot_lock_command_or_case_list_stops_before_install(self):
        for change in (dict(snapshot_sha256="changed"), dict(lock_sha256="changed"), dict(skipped=1),
                       dict(executed=1), dict(exit_code=1), dict(command=COMMAND+["filter"]),
                       dict(cases=[self.cases[0]]*2), dict(cases=[dict(c,status="failed") for c in self.cases])):
            with self.subTest(change=change), patch.dict(self.approved, change), self.assertRaises(WorkflowError):
                self.check()
        self.files["lib/refund.ts"] = (b"production",False)
        with self.assertRaises(WorkflowError):
            self.check()
        self.install.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_missing_extra_renamed_and_skipped_tests_cannot_pass(self):
        first, second = self.cases
        for index, cases in enumerate(([first], [first, second, dict(first,method_name="third")],
                [first, dict(second,method_name="renamed")], [first, dict(second,class_name="different")],
                [first, dict(second,status="pending")])):
            with self.subTest(cases=cases):
                self.cases = cases
                self.out = self.root/str(index)
                summary = self.check()
                self.assertEqual(summary["status"], "failed")
                with self.assertRaises(WorkflowError):
                    self.verify(summary)
        self.assertEqual((summary["executed"],summary["skipped"]), (1,1))

    def test_reports_actual_failure_counts(self):
        self.exit_code = 1
        self.cases[0]["status"] = "failed"
        summary = self.check()
        self.assertEqual((summary["status"],summary["executed"],summary["failures"]), ("failed",2,1))
        # A failure can justify a retry, never a delivery pass. Replay still verifies the files.
        with self.assertRaises(WorkflowError):
            self.verify(summary)
        args = (self.files, self.plan, self.evidence, self.out, summary)
        self.assertTrue(regression.verify(*args, allow_failed=True))
        (self.out/"check.log").write_bytes(b"replaced")
        with self.assertRaises(WorkflowError):
            regression.verify(*args, allow_failed=True)
        self.execution.assert_called_once()

    def test_changed_temporary_source_or_nonfresh_receipt_is_refused(self):
        self.edit = lambda work,report: (work/SOURCE).write_bytes(b"changed")
        with self.assertRaisesRegex(WorkflowError, "快照发生变化"):
            self.check()
        self.out = self.root/"reuse"
        self.edit = lambda work,report: report["testResults"][0].update(name=self.approved["cwd"]+"/"+SOURCE)
        self.assertEqual(self.check()["status"], "failed")

    def test_replay_checks_all_files_snapshot_and_summary_without_new_execution(self):
        summary = self.check()
        for name in ("checks.json","vitest.json","check.log"):
            path = self.out/name
            body = path.read_bytes()
            path.write_bytes(body+b" ")
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                self.verify(summary)
            path.write_bytes(body)
        with self.assertRaises(WorkflowError):
            self.verify(dict(summary, failures=False))
        with patch.dict(self.evidence, change_id="unrelated"), self.assertRaises(WorkflowError):
            self.verify(summary)
        with patch.dict(self.files, {SOURCE:(b"changed",False)}), self.assertRaises(WorkflowError):
            self.verify(summary)
        report = self.out/"vitest.json"
        report.rename(self.root/"other")
        report.symlink_to(self.root/"other")
        with self.assertRaises(WorkflowError):
            self.verify(summary)
        self.execution.assert_called_once()

    def test_raw_report_is_checked_even_when_recorded_hashes_are_replaced(self):
        summary = self.check()
        path = self.out/"vitest.json"
        report = read(path)
        check = self.out/"checks.json"
        original = read(check)
        for edit in (lambda r:r.update(success=False), lambda r:r.update(numFailedTests=1),
                     lambda r:r["testResults"][0]["assertionResults"][0].update(title="fake"),
                     lambda r:r["testResults"][0]["assertionResults"][0].update(status="todo"),
                     lambda r:r["testResults"][0].update(name=self.approved["cwd"]+"/"+SOURCE)):
            changed = deepcopy(report)
            edit(changed)
            save(path, changed)
            digest = sha(path.read_bytes())
            save(check, dict(original,case_artifact_sha256=digest))
            forged = dict(summary,case_artifact_sha256=digest,checks_sha256=sha(check.read_bytes()))
            with self.assertRaises(WorkflowError):
                self.verify(forged)


@unittest.skipUnless(sys.platform=="darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH") and
                     shutil.which("node") and shutil.which("npm"), "Needs macOS and local Vitest dependencies")
class OfflineRegressionTests(unittest.TestCase):
    def test_real_suite_in_fresh_sandbox_has_distinct_evidence(self):
        deps = Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent
        if not (deps/"vitest").is_dir():
            self.skipTest("Needs locked Vitest dependencies")
        graph = Path(__file__).resolve().parents[1]/"examples/task-graph"
        files = {name:((graph/"gallery"/name).read_bytes(),False)
                 for name in ("package.json","package-lock.json","tsconfig.json","vitest.config.ts")}
        sample = graph/"gallery-layers"
        files.update({p.relative_to(sample).as_posix():(p.read_bytes(),False) for p in sample.rglob("*.ts")})
        plan = dict(profile=PROFILE, commands=[COMMAND], test_roots=["specs"],
                    test_files=[p for p in files if p.startswith("specs/")])
        runner = Vitest(Path(shutil.which("node")).resolve(), Path(shutil.which("npm")).resolve(),
                        deps, plan, ["offline-test-fixture"], sha(files["package-lock.json"][0]))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            materialize(root/"candidate",files)
            candidate = runner.run(root/"candidate", root/"approved")
            evidence = dict(gate=True, candidate=dict(candidate,snapshot_sha256=snapshot_digest(files)))
            out = root/"regression"
            with patch.object(regression, "prepare", return_value=runner):
                summary = regression.run(files,plan,evidence,out)
            self.assertEqual((summary["status"], summary["executed"]), ("passed",6))
            self.assertNotEqual(candidate["case_artifact_sha256"], summary["case_artifact_sha256"])
            self.assertTrue(regression.verify(files,plan,evidence,out,summary))
