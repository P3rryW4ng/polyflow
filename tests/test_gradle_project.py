"""Exercise pinned source and generated metadata for ordinary Android jobs."""
import hashlib
import importlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ADAPTER = Path(__file__).resolve().parents[1]/"adapters/android"


class ProjectGradleTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve()/"project"
        self.repo.mkdir()
        with patch.object(sys, "path", [str(ADAPTER), *sys.path]):
            self.project = importlib.import_module("gradle_project")
            self.model = importlib.import_module("gradle_model")
        self.init(self.repo)
        self.checkout = self.repo/"local/schemas"
        self.checkout.mkdir(parents=True)
        self.init(self.checkout)
        (self.checkout/"api.proto").write_text("syntax = \"proto3\";\n")
        self.commit(self.checkout, "schemas")
        self.revision = self.git(self.checkout, "rev-parse", "HEAD")
        (self.repo/".gitignore").write_text("/local/\n/ready.txt\n")
        (self.repo/"schemas.lock").write_text("testing="+self.revision+"\n")
        self.commit(self.repo,"baseline")
        self.base = self.git(self.repo,"rev-parse","HEAD")
        (self.repo/"ready.txt").write_text(self.revision+"\n")
        self.profile = {"properties":{"schemaEnvironment":"testing"},
            "checkout":{"path":"local/schemas","key":"testing","lockfile":"schemas.lock"},
            "git_bin":str(Path(shutil.which("git")).resolve()),"timeout_seconds":300,
            "source":"Fixture build instructions",
            "generated_files":{"ready.txt":hashlib.sha256((self.repo/"ready.txt").read_bytes()).hexdigest()}}

    def git(self, repo, *args):
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1",GIT_CONFIG_GLOBAL=os.devnull,GIT_OPTIONAL_LOCKS="0")
        return subprocess.check_output(["git","-C",str(repo),*args],env=env,text=True).strip()

    def init(self, repo):
        self.git(repo,"init","--quiet","--template=")

    def commit(self, repo, message):
        self.git(repo,"add",".")
        self.git(repo,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm",message)

    def test_locked_checkout_is_seeded_independently(self):
        environment = self.project.resolve(self.repo,self.base,self.profile)
        output = self.repo.parent/"snapshot"
        self.model.export_baseline(self.repo,self.base,output,gradle_environment=environment)
        local = output/"local/schemas"
        self.assertEqual(self.git(local,"rev-parse","HEAD"),self.revision)
        self.assertEqual(self.git(local,"status","--porcelain"),"")
        self.assertEqual(self.git(local,"remote"),"")
        self.assertEqual(self.git(local,"rev-parse","--absolute-git-dir"),str(local/".git"))
        self.assertFalse((local/".git/objects/info/alternates").exists())
        self.assertEqual((output/"ready.txt").read_text(),self.revision+"\n")
        self.assertEqual(environment["properties"],{"schemaEnvironment":"testing"})

    def test_registering_environment_keeps_the_existing_project_identity(self):
        from common import project_binding

        existing = {"workspace":str(self.repo),"input_root":str(self.repo)}
        self.assertEqual(project_binding(existing),project_binding({**existing,"android_gradle":self.profile}))

    def test_different_checkout_is_rejected_even_when_pinned_object_is_available(self):
        frozen = self.project.resolve(self.repo,self.base,self.profile)
        (self.checkout/"api.proto").write_text("syntax = \"proto2\";\n")
        self.commit(self.checkout,"different revision")
        self.assertEqual(self.git(self.checkout,"rev-parse",self.revision+"^{commit}"),self.revision)
        with self.assertRaisesRegex(ValueError,"HEAD 与锁不符"):
            self.project.resolve(self.repo,self.base,self.profile)
        with self.assertRaisesRegex(ValueError,"执行前发生变化"):
            self.model.export_baseline(self.repo,self.base,self.repo.parent/"snapshot",gradle_environment=frozen)
        self.assertFalse((self.repo.parent/"snapshot/local/schemas").exists())


    def test_kotlin_quoted_method_matches_the_raw_junit_name(self):
        with patch.object(sys, "path", [str(ADAPTER), *sys.path]):
            engine = importlib.import_module("android_engine")
        task = ":feature:testDebugUnitTest"
        case = {"task":task,"class_name":"sample.StatusTest","method_name":"`recognizes unavailable status`"}
        path = "feature/src/test/java/sample/StatusTest.kt"
        source = b"package sample\nclass StatusTest { @Test fun `recognizes unavailable status`() {} }"
        declared = {"expected_tests":[case]}
        direct = {task:{"module_dir":"feature"}}
        requested, added = engine.expected_methods(declared,{path:(source,False)},{},direct)
        expected = {"class_name":"sample.StatusTest","method_name":"recognizes unavailable status","status":"passed"}
        self.assertEqual(requested[task],engine.observe({"cases":[expected]},"passed"))
        self.assertEqual(added,requested)
        self.assertEqual(case["method_name"],expected["method_name"])


if __name__ == "__main__":
    unittest.main()
