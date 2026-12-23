"""Small synthetic source maps only, with optional real macOS compiler checks."""
import base64
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_kotlin_runner as kotlin
from common import read


SOURCES = {"lib/src/main/kotlin/sample/Units.kt": "package sample\ninternal fun units(count:Int) = count + 1"}
TESTS = {"lib/src/test/kotlin/sample/UnitsTest.kt": """package sample
import org.junit.Test
import org.junit.Assert.*
class UnitsTest {
    @Test fun positive() { assertTrue(units(1)>0) }
    @Test fun `中文 case`() { assertEquals(2,units(1)) }
}
"""}


def event(method="units", status="passed", error="", reason=""):
    def encode(value):
        return base64.b64encode(value.encode()).decode()
    return ":".join(["case",encode("sample.UnitsTest"),encode(method),status,encode(error),encode(reason)])+"\n"


class KotlinRunnerTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_out_of_scope_paths_rejected_before_compilation(self):
        with patch.object(kotlin,"_tools") as tools:
            for i, name in enumerate(["../Bad.kt", "/private/a.kt", "x/.secret/a.kt", "credentials/Key.kt",
                                      "x.kts","a.java","x.kt\n","-plugin.kt",next(iter(TESTS)).upper()]):
                with self.subTest(path=name):
                    result=kotlin.run({name:"class Bad"},TESTS,self.root/str(i))
                    self.assertEqual(("blocked",0),(result["status"],result["executed"]))
            tools.assert_not_called()

    def test_previous_results_and_symlinks_are_preserved(self):
        (self.root/"kept").write_text("keep")
        link=self.root/"link"
        link.symlink_to(self.root,target_is_directory=True)
        for path in (self.root,link/"other"):
            with self.assertRaises(ValueError):
                kotlin.run(SOURCES,TESTS,path)
        self.assertEqual("keep",(self.root/"kept").read_text())
        self.assertFalse((self.root/"other").exists())

    def test_invalid_or_partial_junit_result_is_never_a_pass(self):
        good=event()
        for code, output in [(0,""),(0,good),(1,good+"end:1:1:0:0"),
                             (0,good+good+"end:2:2:0:0"),(0,good+"end:2:1:0:0"),
                             (0,event("initializationError")+"end:1:1:0:0"),
                             (0,event(status="failed")+"end:1:1:0:0")]:
            with self.subTest(code=code,output=output), self.assertRaises(ValueError):
                kotlin._cases(code,output)

    def test_real_assertion_failure_preserved(self):
        error="org.junit.ComparisonFailure"
        case,=kotlin._cases(1,event("中文 case","failed",error,"left:right\nmessage")+"end:1:1:1:0")
        self.assertEqual(error,case["failure_type"])
        self.assertEqual("left:right\nmessage",case["reason"])
        self.assertEqual("sample.UnitsTest.中文 case",case["name"])

    def test_empty_and_skipped_runs_block(self):
        with patch.object(kotlin,"_tools",return_value=(None,"synthetic",{})), \
                patch.object(kotlin,"_compile",return_value=(0,"")):
            for index, output in enumerate(["end:0:0:0:0",event(status="skipped")+"end:1:0:0:1"]):
                with patch.object(kotlin,"_suite",return_value=(0,output)):
                    result=kotlin.run(SOURCES,TESTS,self.root/str(index))
                    self.assertEqual(("blocked",0,index),(result["status"],result["executed"],result["skipped"]))

    def test_compile_error_never_classified_as_assertion_failure(self):
        with patch.object(kotlin,"_tools",return_value=(None,"synthetic",{})), \
                patch.object(kotlin,"_compile",side_effect=[(0,""),(1,"bad test")]), \
                patch.object(kotlin,"_suite") as suite:
            result=kotlin.run(SOURCES,TESTS,self.root/"out")
            self.assertEqual(("compile_failed","tests",0),(result["status"],result["stage"],result["executed"]))
            self.assertEqual(result,read(self.root/"out/result.json"))
            suite.assert_not_called()

    @unittest.skipUnless(os.getenv("POLYFLOW_RUN_KOTLIN_TESTS")=="1","Requires macOS sandbox-exec and local Kotlin/JUnit")
    def test_offline_junit_checks_real_red_green_and_sandbox_boundaries(self):
        # This file exists and is readable outside the runner.
        sentinel=self.root/"sentinel"
        sentinel.write_text("protected")
        probe=self.root/"blocked"
        checks=dict(TESTS)
        checks["sample/IsolationTest.kt"]="""package sample
import java.io.File
import java.net.ServerSocket
import java.net.InetAddress
import org.junit.Assert.*
import org.junit.Test
class IsolationTest {
    @Test fun isolation() {
        assertTrue(runCatching { File("%s").readText() }.isFailure)
        assertTrue(runCatching { File("%s").writeText("bad") }.isFailure)
        assertTrue(runCatching { ServerSocket(0,1,InetAddress.getLoopbackAddress()).close() }.isFailure)
        assertTrue(runCatching { ProcessBuilder("/usr/bin/true").start() }.isFailure)
        assertTrue(File(".").listFiles()!!.none { it.name.startsWith("sources-") })
        println("end:0:0:0:0")
    }
}
""" % (sentinel,probe)
        faulty={p:body.replace("count + 1","count + 2") for p,body in SOURCES.items()}
        red=kotlin.run(faulty,checks,self.root/"red")
        green=kotlin.run(SOURCES,checks,self.root/"green")
        self.assertEqual(("test_failed",3,1),(red["status"],red["executed"],red["failed"]),red)
        failure,=(case for case in red["cases"] if case["status"]=="failed")
        self.assertEqual(("中文 case","java.lang.AssertionError"),(failure["method_name"],failure["failure_type"]))
        self.assertEqual(("passed",3,0),(green["status"],green["passed"],green["skipped"]),green)
        self.assertEqual(green["tests_sha256"],red["tests_sha256"])
        self.assertNotEqual(green["sources_sha256"],red["sources_sha256"])
        self.assertFalse(probe.exists())
        self.assertEqual("protected",sentinel.read_text())
        self.assertEqual(green,read(self.root/"green/result.json"))
        self.assertFalse(list(self.root.glob("*/work-*")))
