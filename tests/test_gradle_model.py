"""Verify that the composite discovery runs Gradle and follows the actual project mapping."""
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


def load_adapter():
    with patch.object(sys, "path", [str(ADAPTER), *sys.path]):
        return importlib.import_module("gradle_model")


class GradleModelTests(unittest.TestCase):
    def setUp(self):
        self.adapter = load_adapter()

    def test_ambiguous_flavors_report_the_registered_choices(self):
        row = {"path":":feature","android":True,"tests":["testInternalDebugUnitTest","testStoreDebugUnitTest"]}
        with self.assertRaisesRegex(ValueError,"testInternalDebugUnitTest.*testStoreDebugUnitTest"):
            self.adapter.choose_test(row)

    @unittest.skipUnless(sys.platform=="darwin" and Path("/usr/bin/sandbox-exec").is_file()
                         and os.environ.get("POLYFLOW_RUN_REAL_GRADLE_TESTS")=="1",
                         "real offline Gradle fixture requires installed macOS toolchains and explicit test opt-in")
    def test_queries_composite_and_renamed_module(self):
        def git(*args):
            return subprocess.check_output(["git","-C",str(repo),*args],text=True).strip()

        with tempfile.TemporaryDirectory(prefix="polyflow-composite-model-test-") as folder:
            root=Path(folder).resolve()
            repo=root/"repo"
            repo.mkdir()
            files={
                "settings.gradle":"""rootProject.name = 'fixture'
includeBuild('conventions')
include ':renamed'
project(':renamed').projectDir = file('implementation')
""",
                "gradle/wrapper/gradle-wrapper.properties":"distributionUrl=https://services.gradle.org/distributions/gradle-8.13-bin.zip\n",
                "conventions/settings.gradle":"rootProject.name = 'conventions'\n",
                "conventions/build.gradle":"""plugins { id 'java-gradle-plugin' }
gradlePlugin { plugins { common { id = 'sample.convention'; implementationClass = 'sample.Convention' } } }
""",
                "conventions/src/main/java/sample/Convention.java":"""package sample;
import org.gradle.api.Plugin;
import org.gradle.api.Project;
public final class Convention implements Plugin<Project> {
    public void apply(Project project) { project.getPluginManager().apply("java-library"); }
}
""",
                "implementation/build.gradle":"plugins { id 'sample.convention' }\n",
                "implementation/src/main/java/sample/Status.java":'package sample; public class Status { public static final String REQUEST_GONE = "gone"; }',
                "implementation/src/test/java/sample/StatusTest.java":'package sample; public class StatusTest { String marker = "REQUEST_GONE"; }',
            }
            for name,body in files.items():
                path=repo/name
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_text(body)
            git("init","-q","--template=")
            git("add","-f","--",".")
            git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture")
            base=git("rev-parse","HEAD")
            model, deps, digest=self.adapter.query_model(repo,base,{},root/"first")
            self.assertEqual([p["path"] for p in model["projects"]],[":renamed"])
            self.assertEqual(model["included_builds"],[{"name":"conventions","directory":"conventions"}])
            self.assertEqual(model["projects"][0]["tests"],["test"])
            plan=self.adapter.scoped_plan(repo,base,model,"Recognize REQUEST_GONE",["Preserve timeout"])
            self.assertEqual(plan["modules"],[":renamed"])
            self.assertEqual(plan["tasks"][0]["task"],":renamed:test")
            self.assertEqual(plan["tasks"][0]["module_dir"],"implementation")
            self.assertEqual(plan["model_proof"],["implementation/src/test/java/sample/StatusTest.java"])
            self.assertEqual(deps,[])
            self.assertEqual(len(digest),64)

            (repo/"settings.gradle").write_text(files["settings.gradle"].replace(":renamed",":different-name"))
            git("add","settings.gradle")
            git("-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-qm","rename")
            base=git("rev-parse","HEAD")
            model, _, _=self.adapter.query_model(repo,base,{},root/"second")
            plan=self.adapter.scoped_plan(repo,base,model,"Recognize REQUEST_GONE",["Preserve timeout"])
            self.assertEqual(plan["tasks"][0]["task"],":different-name:test")
            self.assertEqual(plan["tasks"][0]["module_dir"],"implementation")
