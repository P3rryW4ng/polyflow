"""Two independent Kotlin/JVM modules. No Android project or work order needed."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import android_kotlin_runner as kotlin
from android_entry_runner import run_suite, verify_suite
from common import WorkflowError, read, save


LIB = {"domain/Core.kt": """package domain
internal fun offset(x: Int) = x + 1
fun count(x: Int) = offset(x)"""}
CLIENT = {"ui/Entry.kt": "package ui\ninternal fun label(x: Int) = domain.count(x)"}
LIB_TEST = {"domain/CoreTest.kt": """package domain
import org.junit.Test
import org.junit.Assert.assertEquals
class CoreTest { @Test fun zero() { assertEquals(1, offset(0)) } }"""}
CLIENT_TEST = {"ui/EntryTest.kt": """package ui
import org.junit.Test
import org.junit.Assert.assertEquals
class EntryTest { @Test fun zero() { assertEquals(1, label(0)) } }"""}
NAMES = ["domain.CoreTest.zero", "ui.EntryTest.zero"]
INPUT = (LIB, CLIENT, LIB_TEST, CLIENT_TEST, NAMES)


class EntryRunner(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    @unittest.skipUnless(os.getenv("POLYFLOW_RUN_KOTLIN_TESTS") == "1", "Requires macOS sandbox-exec and local Kotlin/JUnit")
    def test_two_module_public_api_and_two_friend_scopes(self):
        control = {"ui/Entry.kt": "package ui\ninternal fun label(x: Int) = x"}
        red = run_suite(self.root/"red", LIB, control, LIB_TEST, CLIENT_TEST, NAMES, control=True)
        green = run_suite(self.root/"green", *INPUT)
        self.assertEqual([row["name"] for row in red["cases"] if row["status"] == "failed"], NAMES[1:])
        self.assertEqual(green["passed"], 2)
        self.assertEqual(red["tests_sha256"], green["tests_sha256"])
        self.assertEqual(verify_suite(self.root/"green", *INPUT), green)
        only_consumer = run_suite(self.root/"caller", LIB, CLIENT, {}, CLIENT_TEST, NAMES[1:])
        self.assertEqual(only_consumer["passed"], 1)
        duplicate = {"ui/Different.kt": "package domain\nclass CoreTest"}
        with self.assertRaisesRegex(WorkflowError, "同名 JVM"):
            run_suite(self.root/"duplicate", LIB, CLIENT, LIB_TEST, duplicate, NAMES, control=True)
        hidden = {"ui/Entry.kt": "package ui\ninternal fun label(x: Int) = domain.offset(x)"}
        with self.assertRaisesRegex(WorkflowError, "consumer.*internal"):
            run_suite(self.root/"hidden", LIB, hidden, {}, CLIENT_TEST, NAMES[1:], control=True)
        bad_test = {"ui/EntryTest.kt": CLIENT_TEST["ui/EntryTest.kt"].replace("label(0)", "domain.offset(0)")}
        with self.assertRaisesRegex(WorkflowError, "consumer_tests.*internal"):
            run_suite(self.root/"friend", LIB, CLIENT, {}, bad_test, NAMES[1:])

    def simulate(self, folder, args=INPUT, *, error="", source="ui.EntryTest", control=False,
                 skipped=False, shadow=False, no_cases=False):
        from base64 import b64encode

        def encode(x):
            return b64encode(x.encode()).decode()

        def compile_stage(work, java, jars, files, *, tests, module, depends, friend):
            classes = {"library": "domain/CoreKt", "consumer": "ui/EntryKt", "library_tests": "domain/CoreTest",
                       "consumer_tests": "ui/EntryKt" if shadow else "ui/EntryTest"}
            p = work/module/(classes[module]+".class")
            p.parent.mkdir(parents=True)
            p.touch()
            return (0, "")

        def junit(work, java, jars, roots, names):
            if no_cases:
                return (0, "end:0:0:0:0")
            rows = []
            for name in names:
                failure = error if name == source else ""
                state = "failed" if failure else "skipped" if skipped and name == "ui.EntryTest" else "passed"
                rows.append(":".join(["case", encode(name), encode("zero"), state, encode(failure), ""]))
            end = f"end:{len(rows)}:{len(rows)-int(skipped)}:{int(bool(error))}:{int(skipped)}"
            return int(bool(error)), "\n".join(rows+[end])

        with patch.object(kotlin, "_tools", return_value=(None, "21.0.10", {})), \
             patch.object(kotlin, "_compile", side_effect=compile_stage), patch.object(kotlin, "_launch", side_effect=junit):
            return run_suite(self.root/folder, *args, control=control)

    def test_optional_library_tests_and_qualified_inventory(self):
        args = (LIB, CLIENT, {}, CLIENT_TEST, NAMES[1:])
        result = self.simulate("small", args)
        self.assertEqual(result["passed"], 1)
        self.assertNotIn("library_tests", result["records"])
        self.assertFalse((self.root/"small/library_tests.json").exists())
        self.assertEqual(verify_suite(self.root/"small", *args), result)
        for i, expected in enumerate(([], NAMES[:1], NAMES*2, ["zero","zero"], ["other.Class.zero", NAMES[1]])):
            with self.subTest(expected=expected), self.assertRaisesRegex(WorkflowError, "类名和方法"):
                self.simulate(f"missing-{i}", (*INPUT[:-1], expected))

    def test_only_consumer_assertions_can_prove_the_control(self):
        assertion = "java.lang.AssertionError"
        red = self.simulate("red", error=assertion, control=True)
        self.assertEqual(red["failed"], 1)
        self.assertEqual(red, verify_suite(self.root/"red", *INPUT, control=True))
        with self.assertRaisesRegex(WorkflowError, "ui.EntryTest.zero"):
            verify_suite(self.root/"red", *INPUT)
        for i, (problem, reason) in enumerate([
            ({"error": assertion, "source": "domain.CoreTest"}, "只能由调用方"),
            ({"error": "java.lang.IllegalArgumentException"}, "业务断言"),
            ({}, "对照全部通过"), ({"skipped": True}, "跳过"), ({"no_cases": True}, "未执行"),
            ({"shadow": True}, "同名 JVM 类"),
        ]):
            with self.subTest(problem=problem), self.assertRaisesRegex(WorkflowError, reason):
                self.simulate(str(i), control=True, **problem)
            self.assertTrue((self.root/str(i)/"result.json").is_file())

    def test_replay_read_only_and_stale_evidence_rejected(self):
        result = self.simulate("ok")
        folder = self.root/"ok"
        with patch.object(kotlin, "_tools", side_effect=AssertionError("replay called live tools")):
            self.assertEqual(verify_suite(folder, *INPUT), result)
            with self.assertRaisesRegex(WorkflowError, "编译输入"):
                verify_suite(folder, CLIENT, LIB, LIB_TEST, CLIENT_TEST, NAMES)
            with self.assertRaisesRegex(WorkflowError, "编译输入"):
                verify_suite(folder, LIB, CLIENT, CLIENT_TEST, LIB_TEST, NAMES)
            for name, key, value in [
                ("library", "output", "altered"), ("consumer", "exit_code", 1),
                ("library_tests", "friend", "consumer"), ("consumer_tests", "friend", "library"),
                ("junit", "output", "end:0:0:0:0"), ("result", "passed", 1), ("result", "failed", False),
                ("result", "toolchain", dict(result["toolchain"], jbr="21.0.99")),
                ("result", "cases", []),
            ]:
                path = folder/(name+".json")
                before = read(path)
                save(path, dict(before, **{key:value}))
                with self.subTest(name=name, key=key), self.assertRaises(WorkflowError):
                    verify_suite(folder, *INPUT)
                save(path, before)
            with self.assertRaises(WorkflowError):
                run_suite(folder, *INPUT)
        self.assertEqual(read(folder/"result.json"), result)

    def test_invalid_input_and_failed_compile_save_evidence(self):
        with patch.object(kotlin, "_tools") as tools, self.assertRaises(WorkflowError):
            run_suite(self.root/"bad", LIB, CLIENT, LIB_TEST, {"../outside.kt":"oops"}, NAMES)
        tools.assert_not_called()
        self.assertEqual(read(self.root/"bad/result.json")["stage"], "setup")
        with patch.object(kotlin, "_tools", return_value=(None, "21.0.10", {})), \
             patch.object(kotlin, "_compile", return_value=(1, "bad import")), patch.object(kotlin, "_launch") as launch:
            with self.assertRaisesRegex(WorkflowError, "library.*bad import"):
                run_suite(self.root/"failed", *INPUT, control=True)
        launch.assert_not_called()
        self.assertEqual(read(self.root/"failed/result.json")["status"], "compile_failed")
