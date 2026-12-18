"""A post-copy assertion records the return value even when the business check fails."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

from common import WorkflowError, canonical, read, save, sha, snapshot_digest
import copy_business as business
import copy_typecheck
from test_copy_typecheck import project
from typescript_vitest import Vitest, inspect

SOURCE = "lib/refund.ts"
CONFIG = "vitest.config.ts"
CASE = dict(file=SOURCE, function="refundLabel", args=[None, "expired", True], expected="申请复核")


def with_case(item):
    files = project()
    manifest = json.loads(files["package.json"][0])
    manifest["polyflowCopyCase"] = item
    files["package.json"] = canonical(manifest), False
    return files


class Declaration(unittest.TestCase):
    def test_explicit_opt_in_only_with_strict_config_and_one_source_case(self):
        self.assertFalse(business.enabled(project()))
        files = with_case(CASE)
        self.assertTrue(business.enabled(files))
        self.assertEqual(business.case(files), CASE)
        for change in (dict(file="../secret.ts"), dict(file="specs/page.spec.ts"), dict(file=CONFIG),
                       dict(function="x()"), dict(args=[{}]), dict(expected=False), dict(ignore=True)):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                business.enabled(with_case(dict(CASE, **change)))
        for path in ("lib/vite.config.ts", "vitest.unit.config.ts", "tsconfig.copy.json"):
            with self.subTest(path=path), self.assertRaises(WorkflowError):
                business.enabled(files | {path:(b"{}", False)})
        manifest = json.loads(files["package.json"][0])
        manifest["scripts"]["check:tickets"] += " --passWithNoTests"
        with self.assertRaises(WorkflowError):
            business.enabled(files | {"package.json":(canonical(manifest), False)})


@unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                     and shutil.which("node") and shutil.which("npm"), "needs local Vitest and macOS sandbox")
class RuntimeProbe(unittest.TestCase):
    def setUp(self):
        self.deps = Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent
        if not (self.deps/"vitest").is_dir():
            self.skipTest("needs locked Vitest dependencies")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def compiler_and_runner(self, files):
        plan = inspect(set(files), lambda p: files[p][0].decode(), json.loads(files["package.json"][0]))
        runner = Vitest(Path(shutil.which("node")).resolve(), Path(shutil.which("npm")).resolve(),
                        self.deps, plan, ["offline"], sha(files["package-lock.json"][0]))
        out = self.root/"compiler"
        out.mkdir()
        result = copy_typecheck.run(runner, files, out)
        self.assertEqual(result["status"], "passed")
        self.assertTrue(copy_typecheck.verify(files, out, result))
        return runner

    def compare(self, files, expected):
        original = snapshot_digest(files)
        runner = self.compiler_and_runner(files)
        observed = []
        for neutral, (status, actual) in zip((False, True), expected, strict=True):
            out = self.root/("neutral" if neutral else "configured")
            result = business.run(runner, files, out, neutral=neutral)
            self.assertEqual((result["status"], result["actual"]), (status, actual))
            self.assertEqual(result["snapshot_sha256"], original)
            self.assertEqual(result["neutral"], neutral)
            self.assertTrue(business.verify(files, out, result, neutral=neutral))
            with self.assertRaises(WorkflowError):
                business.verify(files, out, result, neutral=not neutral)
            observed.append(result)
        self.assertEqual(snapshot_digest(files), original)
        self.assertNotEqual(observed[0]["config_sha256"], observed[1]["config_sha256"])
        self.assertNotEqual(observed[0]["cwd"], observed[1]["cwd"])
        self.assertEqual(observed[0]["command"], observed[1]["command"])
        self.assertEqual(observed[0]["spec_sha256"], observed[1]["spec_sha256"])
        return observed[0]

    def test_production_defect_survives_neutral_config_and_cannot_be_relabelled(self):
        files = with_case(CASE)
        files[SOURCE] = (files[SOURCE][0].replace(b"  if (cancelled)",
            "  if (cancelled && status === 'expired' && channel !== 'web') return '窗口复核';\n"
            "  if (cancelled)".encode()), False)
        result = self.compare(files, [("failed","窗口复核")]*2)
        out = self.root/"configured"
        with self.assertRaises(WorkflowError):
            business.verify(with_case(CASE), out, result)
        altered = files | {CONFIG:(files[CONFIG][0]+b"\n", False)}
        with self.assertRaises(WorkflowError):
            business.verify(altered, out, result)
        # Even if the recorded status *and* all report hashes are replaced, the actual
        # output is compared again rather than accepting a nominal test pass.
        fake = dict(result, status="passed", actual=CASE["expected"])
        save(out/"business.json", fake)
        with self.assertRaises(WorkflowError):
            business.verify(files, out, fake)
        raw = read(out/"vitest.json")
        raw["testResults"][0]["assertionResults"][0]["meta"]["polyflow"]["actual"] = CASE["expected"]
        save(out/"vitest.json", raw)
        check = read(out/"checks.json")
        check["case_artifact_sha256"] = fake["case_artifact_sha256"] = sha((out/"vitest.json").read_bytes())
        save(out/"checks.json", check)
        fake["checks_sha256"] = sha((out/"checks.json").read_bytes())
        save(out/"business.json", fake)
        with self.assertRaises(WorkflowError):
            business.verify(files, out, fake)

    def test_bad_expected_value_does_not_change_the_observed_return(self):
        files = with_case(dict(CASE, expected="错误预期"))
        self.compare(files, [("failed","申请复核")]*2)

    def test_actual_transform_changes_only_the_configured_result(self):
        files = with_case(CASE)
        plugin = """plugins: [{ name: 'test-substitution', enforce: 'pre',
          transform(code, id) {
            if (id.endsWith('/lib/refund.ts')) return code.replace('申请复核', '插件替换');
          }
        }],"""
        files[CONFIG] = files[CONFIG][0].replace(b"server:", plugin.encode()+b"\n  server:"), False
        self.compare(files, [("failed","插件替换"), ("passed","申请复核")])

    def test_runtime_exception_is_not_a_business_failure(self):
        files = with_case(CASE)
        files[SOURCE] = files[SOURCE][0].replace(b"  if (cancelled)",
            b"  if (channel == null) throw new Error('test crash');\n  if (cancelled)"), False
        runner = self.compiler_and_runner(files)
        out = self.root/"crash"
        with self.assertRaises(WorkflowError):
            business.run(runner, files, out)
        self.assertIn("test crash", (out/"vitest.json").read_text())
        self.assertFalse((out/"business.json").exists())
