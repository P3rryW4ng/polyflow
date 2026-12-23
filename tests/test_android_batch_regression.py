"""Synthetic JVM receipts and the same two-class case on the local compiler."""
from base64 import b64encode
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_kotlin_runner as kotlin
from android_batch_regression import run_suite, verify_suite
from common import WorkflowError, read, save


SOURCES = {"demo/Sign.kt": "package demo\nfun sign(x:Int) = x > 0"}
TESTS = {
    f"demo/{cls}.kt": f"""package demo
import org.junit.Test
import org.junit.Assert.assertEquals
class {cls} {{ @Test fun boundary() {{ assertEquals({want}, sign({x})) }} }}
""" for cls, x, want in (("Left", 0, "false"), ("Right", 1, "true"))
}
NAMES = ["demo.Left.boundary", "demo.Right.boundary"]


def output(error="", skip=False):
    def row(cls, status, failure=""):
        def enc(text):
            return b64encode(text.encode()).decode()
        return ":".join(["case", enc(cls), enc("boundary"), status, enc(failure), enc("zero" if failure else "")])
    return "\n".join((row("demo.Left", "failed" if error else "passed", error),
                      row("demo.Right", "skipped" if skip else "passed"),
                      f"end:2:{1 if skip else 2}:{int(bool(error))}:{int(skip)}"))


class BatchRegression(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def simulate(self, name="suite", *, error="", skip=False, control=False, compiler=(0, "")):
        with patch.object(kotlin, "_tools", return_value=(None, "21.0.1", {})), \
                patch.object(kotlin, "_compile", return_value=compiler), \
                patch.object(kotlin, "_suite", return_value=(int(bool(error)), output(error, skip))):
            return run_suite(self.root/name, SOURCES, TESTS, NAMES, control)

    def test_class_qualified_inventory_and_readonly_replay(self):
        result = self.simulate()
        folder = self.root/"suite"
        self.assertEqual(result["passed"], 2)
        with patch.object(kotlin, "run", side_effect=AssertionError("replay executed JVM")):
            self.assertEqual(verify_suite(folder, SOURCES, TESTS, NAMES[::-1]), result)
            for invalid in ([], NAMES[:1], NAMES + NAMES, ["boundary"]*2,
                            [NAMES[0], "demo.Other.boundary"], [NAMES[0]]*2):
                with self.subTest(invalid=invalid), self.assertRaises(WorkflowError):
                    verify_suite(folder, SOURCES, TESTS, invalid)
        self.assertEqual(read(folder/"result.json"), result)

    def test_only_real_assertion_counts_on_control(self):
        result = self.simulate(error="java.lang.AssertionError", control=True)
        self.assertEqual(result["failed"], 1)
        with self.assertRaisesRegex(WorkflowError, "demo.Left.boundary.*zero"):
            verify_suite(self.root/"suite", SOURCES, TESTS, NAMES)
        with self.assertRaisesRegex(WorkflowError, "业务断言"):
            self.simulate("crash", error="java.lang.IllegalStateException", control=True)
        with self.assertRaisesRegex(WorkflowError, "对照全部通过"):
            self.simulate("not_detected", control=True)

    def test_skip_and_compilation_error_keep_stage_and_evidence(self):
        with self.assertRaisesRegex(WorkflowError, "跳过"):
            self.simulate(skip=True)
        with self.assertRaisesRegex(WorkflowError, "production.*bad import"):
            self.simulate("bad", compiler=(1, "bad import"), control=True)
        self.assertEqual(read(self.root/"bad/result.json")["status"], "compile_failed")
        self.assertEqual(read(self.root/"bad/production.json")["output"], "bad import")

    def test_stale_source_test_compiler_or_raw_junit_breaks_replay(self):
        self.simulate()
        folder = self.root/"suite"
        for src, tests in (({}, TESTS), (SOURCES, {})):
            with self.assertRaisesRegex(WorkflowError, "编译输入"):
                verify_suite(folder, src, tests, NAMES)
        for file, key, value in (("production", "exit_code", 1), ("tests", "exit_code", 1),
                                 ("junit", "output", output().replace("passed", "skipped")),
                                 ("result", "executed", 1), ("result", "failed", False)):
            path = folder/(file+".json")
            original = read(path)
            save(path, {**original, key:value})
            with self.subTest(key=key), self.assertRaises(WorkflowError):
                verify_suite(folder, SOURCES, TESTS, NAMES)
            save(path, original)
        (folder/"junit.json").unlink()
        with self.assertRaises(WorkflowError):
            verify_suite(folder, SOURCES, TESTS, NAMES)

    def test_toolchain_replay_requires_pinned_jars_and_no_gradle(self):
        result = self.simulate()
        folder = self.root/"suite"
        for key, value in (("jars", {}), ("gradle", True), ("jbr", "17.1"), ("kotlin", "next"),
                           ("junit", "5"), ("isolation", "none"), ("runner", "fake")):
            save(folder/"result.json", dict(result, toolchain={**result["toolchain"],key:value}))
            with self.subTest(key=key), self.assertRaisesRegex(WorkflowError, "工具链"):
                verify_suite(folder, SOURCES, TESTS, NAMES)

    @unittest.skipUnless(os.getenv("POLYFLOW_RUN_KOTLIN_TESTS")=="1", "Requires macOS sandbox-exec and local Kotlin/JUnit")
    def test_real_two_classes_same_method_with_red_control_and_green_candidate(self):
        wrong = {"demo/Sign.kt": SOURCES["demo/Sign.kt"].replace("x > 0", "x >= 0")}
        red = run_suite(self.root/"red", wrong, TESTS, NAMES, control=True)
        green = run_suite(self.root/"green", SOURCES, TESTS, NAMES)
        self.assertEqual([r["name"] for r in red["cases"] if r["status"]=="failed"], NAMES[:1])
        self.assertEqual(green["passed"], 2)
        self.assertEqual(red["tests_sha256"], green["tests_sha256"])
        self.assertNotEqual(red["sources_sha256"], green["sources_sha256"])


if __name__ == "__main__":
    unittest.main()
