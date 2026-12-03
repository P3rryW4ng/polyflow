"""Verify immutable discovery, real native test evidence and filesystem boundaries."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import project


class TestProject(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        shutil.copytree(Path(project.__file__).parent / "sample-project", self.repo)
        self.git("init", "-q")
        self.commit()

    def git(self, *args):
        return subprocess.check_output(["git","-C",str(self.repo),*args],stderr=subprocess.DEVNULL).decode().strip()

    def commit(self):
        self.git("add", "-A")
        self.git("-c","user.name=Demo","-c","user.email=demo@example.invalid","commit","-qm","fixture")

    def checkout(self, plan):
        work = self.root / "snapshot"
        work.mkdir()
        for p in plan["snapshot_files"]:
            dest = work / p
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(self.repo / p,dest)
        return work

    def test_project_uses_commit_and_allowlisted_file_set(self):
        base = self.git("rev-parse","HEAD")
        (self.repo / "package.json").write_text('{"scripts":{"test":"custom"}}')
        (self.repo / "pyproject.toml").write_text("broken =")
        plan = project.inspect_project(self.repo,base)
        self.assertEqual(plan["profile"],"python-unittest")
        self.assertEqual(plan["modules"],["dispatch"])
        self.assertEqual(plan["public_files"],["PUBLIC-API.md"])
        self.assertEqual(plan["test_roots"],["tests"])
        self.assertNotIn("package.json",plan["snapshot_files"])

    def test_unsupported_and_android_routing(self):
        for p in ("pyproject.toml","tests/test_labels.py"):
            (self.repo / p).unlink()
        (self.repo / "settings.gradle").write_text("include ':app'")
        (self.repo / "app").mkdir()
        script = self.repo / "app/build.gradle"
        script.write_text("plugins { id 'com.android.library' }")
        self.commit()
        plan = project.inspect_project(self.repo)
        self.assertEqual((plan["kind"],plan["supported"]),("android",False))
        self.assertIn("app/build.gradle",plan["evidence"])
        (self.repo/"go.mod").write_text("module example.test/dispatch\n")
        self.commit()
        self.assertEqual(project.inspect_project(self.repo)["profile"],"mixed")

    def test_no_python_dependencies_or_silent_runner_switch(self):
        (self.repo/"requirements.txt").write_text("pytest\n")
        self.commit()
        plan = project.inspect_project(self.repo)
        self.assertEqual((plan["profile"],plan["supported"]),("python",False))

    def test_python_cases_source_and_sandbox(self):
        plan = project.inspect_project(self.repo)
        work = self.checkout(plan)
        private = self.root/"private-marker.txt"
        private.write_text("only the parent test should be able to read this")
        (work/"tests/test_scope.py").write_text(
            "import os, pathlib, socket, unittest\n"
            "class ScopeTests(unittest.TestCase):\n"
            "    def test_environment(self):\n"
            "        self.assertNotIn('POLYFLOW_PROBE',os.environ)\n"
            "        with self.assertRaises(PermissionError):\n"
            f"            pathlib.Path({str(private)!r}).read_text()\n"
            "        with self.assertRaises(PermissionError):\n"
            "            pathlib.Path('src/new-output').write_text('unexpected')\n"
            "        with self.assertRaises(PermissionError):\n"
            "            socket.socket().bind(('127.0.0.1',0))\n")
        previous = os.environ.get("POLYFLOW_PROBE")
        os.environ["POLYFLOW_PROBE"]="parent-only"
        try:
            r=project.run_checks(work,plan,self.root/"pass")
        finally:
            if previous is None:
                del os.environ["POLYFLOW_PROBE"]
            else:
                os.environ["POLYFLOW_PROBE"]=previous
        self.assertEqual(r["status"],"passed",(r,(self.root/"pass/check.log").read_text()[-1500:]))
        self.assertEqual(r["executed"],5)
        self.assertIn(dict(class_name="test_scope.ScopeTests",method_name="test_environment",
                           source="tests/test_scope.py",status="passed"),r["cases"])
        self.assertFalse((work/"src/new-output").exists())
        (work/"tests/test_new.py").write_text("import unittest\nfrom dispatch.labels import shipping_label\n"
            "class New(unittest.TestCase):\n def test_today(self): self.assertEqual(shipping_label(0),'今天')\n")
        r=project.run_checks(work,plan,self.root/"fail")
        self.assertEqual((r["status"],r["failures"]),("tests_failed",1))
        self.assertIn("今天",(self.root/"fail/check.log").read_text())

    def test_missing_import_does_not_count_as_regression(self):
        plan = project.inspect_project(self.repo)
        work = self.checkout(plan)
        (work/"tests/test_missing.py").write_text("import missing_for_test\n")
        r=project.run_checks(work,plan,self.root/"bad")
        self.assertEqual(r["status"],"error",r)
        self.assertGreater(r["errors"],0)

    def test_node_native_runner_observes_case_and_ignores_custom_script(self):
        for p in ("pyproject.toml","tests/test_labels.py"):
            (self.repo / p).unlink()
        (self.repo/"package.json").write_text('{"name":"parcels","scripts":{"test":"node --test"}}')
        (self.repo/"lib").mkdir()
        (self.repo/"lib/count.cjs").write_text("exports.cap = x => Math.min(x, 10);")
        test = self.repo / "tests/count.test.cjs"
        test.write_text("const {test}=require('node:test'); const a=require('node:assert/strict');\n"
                         "test('caps at ten',()=>a.equal(require('../lib/count.cjs').cap(11),10));")
        self.commit()
        plan = project.inspect_project(self.repo)
        self.assertEqual(plan["profile"],"node-test")
        work=self.checkout(plan)
        r=project.run_checks(work,plan,self.root/"node")
        self.assertEqual(r["status"],"passed",(r,(self.root/"node/check.log").read_text()[-1500:]))
        self.assertEqual(r["cases"][0]["source"],"tests/count.test.cjs")
        self.assertEqual(r["cases"][0]["method_name"],"caps at ten")
        self.assertTrue((self.root/"node/node-junit.xml").is_file())
        (work/"lib/count.cjs").write_text("exports.cap = x => x;")
        r=project.run_checks(work,plan,self.root/"nodefail")
        self.assertEqual((r["status"],r["failures"]),("tests_failed",1))
        (work/"tests/count.test.cjs").write_text("require('node:test');\n")
        r=project.run_checks(work,plan,self.root/"node-empty")
        self.assertEqual((r["status"],r["executed"]),("error",0))
        (self.repo/"package.json").write_text('{"name":"parcels","scripts":{"test":"npm install && node --test"}}')
        self.commit()
        self.assertFalse(project.inspect_project(self.repo)["supported"])


if __name__=="__main__":
    unittest.main()
