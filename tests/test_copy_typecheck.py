"""A Vitest pass alone must not override the project's explicit copy compiler gate."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, canonical, materialize, read, save, sha, snapshot_digest
import copy_regression
import copy_typecheck as compiler
from project import inspect_project
from typescript_vitest import Vitest
from workspace import view


def project():
    graph = Path(__file__).resolve().parents[1]/"examples/task-graph"
    sample = graph/"gallery-layers"
    files = {p.relative_to(sample).as_posix():(p.read_bytes(), False) for p in sample.rglob("*.ts")}
    files.update({name:((graph/"gallery"/name).read_bytes(), False)
                  for name in ("package.json", "package-lock.json", "tsconfig.json", "vitest.config.ts")})
    package = json.loads(files["package.json"][0])
    package["scripts"]["check:copy-types"] = "tsc --noEmit --project tsconfig.copy.json"
    files["package.json"] = (canonical(package), False)
    files["tsconfig.copy.json"] = (canonical(dict(compilerOptions=dict(
        strict=True, noEmit=True, module="ESNext", moduleResolution="Bundler", target="ES2022", types=[]),
        include=["lib"])), False)
    return files


class CheckScope(unittest.TestCase):
    def test_enabled_only_for_fixed_command_and_all_production_inputs(self):
        files = project()
        self.assertTrue(compiler.enabled(files))
        self.assertFalse(compiler.enabled({"package.json":(b"{}", False)}))
        package = json.loads(files["package.json"][0])
        package["scripts"]["check:copy-types"] += " --noCheck"
        config = json.loads(files["tsconfig.copy.json"][0])
        weak = dict(config, compilerOptions=dict(config["compilerOptions"], strict=False))
        for delta in ({"package.json":(canonical(package), False)},
                      {"tsconfig.copy.json":(canonical(weak), False)},
                      {"tsconfig.copy.json":(canonical(dict(config, exclude=["lib"])), False)},
                      {"other/path.ts":(b"", False)}):
            with self.subTest(keys=delta.keys()), self.assertRaises(WorkflowError):
                compiler.enabled(files | delta)
        del files["tsconfig.copy.json"]
        with self.assertRaises(WorkflowError):
            compiler.enabled(files)

    def test_partial_inputs_and_unrelated_process_errors_are_not_code_defects(self):
        files = project()
        paths = "".join(f"/work/{p}\n" for p in files if p.startswith("lib/"))
        for error, code in (("", 2), ("file unavailable\n", 1), ("specs/x.ts(1,2): error TS2366: invalid\n", 2),
                            ("lib/refund.ts(5,4): error TS2366: invalid\n", 0)):
            with self.subTest(error=error), self.assertRaises(WorkflowError):
                compiler._result(files, (error + paths).encode(), code, "/work")
        with self.assertRaises(WorkflowError):
            compiler._result(files, b"/work/lib/refund.ts\n", 0, "/work")


@unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                     and shutil.which("node") and shutil.which("npm"), "needs macOS and local Vitest dependencies")
class CompilerChecks(unittest.TestCase):
    def setUp(self):
        deps = Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent
        if not (deps/"vitest").is_dir():
            self.skipTest("needs locked Vitest dependencies")
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.files = project()
        materialize(self.root/"project", self.files)
        with view(self.root/"project") as (repo, base, _):
            self.plan = inspect_project(repo, base)
        self.assertTrue(self.plan["supported"])
        self.assertEqual(sorted(self.files), self.plan["snapshot_files"])
        self.runner = Vitest(Path(shutil.which("node")).resolve(), Path(shutil.which("npm")).resolve(),
                             deps, self.plan, ["offline"], sha(self.files["package-lock.json"][0]))

    def test_real_copy_blocks_untyped_control_flow_until_the_code_changes(self):
        bad = dict(self.files)
        path = "lib/refund.ts"
        code = bad[path][0].decode().replace("return channel === 'web' ? '在线申请' : '请到窗口';",
            "if (channel === 'web') return '在线申请';\n  if (channel === 'desk') return '请到窗口';")
        bad[path] = (code.encode(), False)
        for name,files,status in (("V1", bad, "failed"), ("V2", self.files, "passed")):
            root = self.root/name
            materialize(root/"candidate", files)
            candidate = self.runner.run(root/"candidate", root/"before")
            self.assertEqual((candidate["status"],candidate["executed"]),("passed",6))
            evidence = dict(gate=True, candidate=dict(candidate, snapshot_sha256=snapshot_digest(files)))
            out = root/"after"
            with patch.object(copy_regression, "prepare", return_value=self.runner):
                summary = copy_regression.run(files, self.plan, evidence, out)
            self.assertEqual((summary["vitest_status"], summary["executed"], summary["failures"]), ("passed",6,0))
            check = summary["typecheck"]
            self.assertEqual((summary["status"],check["status"]), (status,status))
            self.assertEqual(check["snapshot_sha256"], snapshot_digest(files))
            self.assertEqual(check["sources"], sorted(self.plan["production_files"]))
            self.assertEqual(check, read(out/"checks.json")["typecheck"])
            args = (files,self.plan,evidence,out,summary)
            if name == "V1":
                error, = check["diagnostics"]
                self.assertEqual((error["code"],error["file"]),("TS2366",path))
                self.assertTrue(copy_regression.verify(*args, allow_failed=True))
                with self.assertRaises(WorkflowError):
                    copy_regression.verify(*args)
                with self.assertRaises(WorkflowError):
                    compiler.verify(self.files, out, check)
            else:
                self.assertEqual(check["diagnostics"],[])
                self.assertTrue(copy_regression.verify(*args))
            # Neither a substituted result nor a missing opt-in report may become a pass.
            for filename in ("typecheck.json","typecheck.log","checks.json"):
                target = out/filename
                initial = target.read_bytes()
                if filename == "checks.json":
                    data = read(target)
                    del data["typecheck"]
                    save(target, data)
                else:
                    target.write_bytes(b"{}")
                with self.subTest(name=name,filename=filename), self.assertRaises(WorkflowError):
                    copy_regression.verify(*args, allow_failed=True)
                target.write_bytes(initial)
