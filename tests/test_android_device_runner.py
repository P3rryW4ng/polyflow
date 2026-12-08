from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from adapters.android import device_runner


class DeviceEvidenceTest(unittest.TestCase):
    def test_checks_real_results_for_exact_requested_class_and_method(self):
        case = "com.example.DisplayTest#renders"
        def transcript(code, summary, detail=""):
            return ("INSTRUMENTATION_STATUS: class=com.example.DisplayTest\n"
                    "INSTRUMENTATION_STATUS: test=renders\n" + detail
                    + "INSTRUMENTATION_STATUS_CODE: " + code + "\n"
                    + summary + "\nINSTRUMENTATION_CODE: -1\n")
        good = transcript("0", "OK (1 test)")
        self.assertEqual(device_runner._cases(good, [case], 0)[0], "passed")
        self.assertEqual(device_runner._cases(good, ["com.example.Other#renders"], 0)[0], "error")
        self.assertEqual(device_runner._cases(good + good, [case], 0)[0], "error")
        bad = transcript("-2", "FAILURES!!!", "INSTRUMENTATION_STATUS: stack=java.lang.AssertionError: wrong row\n")
        status, cases = device_runner._cases(bad, [case], 0)
        self.assertEqual(status, "tests_failed")
        self.assertTrue(cases[case]["assertion"])
        crash = bad.replace("java.lang.AssertionError", "java.lang.NoClassDefFoundError")
        self.assertFalse(device_runner._cases(crash, [case], 0)[1][case]["assertion"])
        self.assertEqual(device_runner._cases(bad.replace("INSTRUMENTATION_CODE: -1", ""), [case], 0)[0], "error")

    def test_finds_remapped_module_and_rejects_source_outside_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp).resolve()
            (repo / "settings.gradle.kts").write_text('include(":display")\nproject(":display").projectDir = file("libs/cards")')
            target = repo / "libs/cards"
            target.mkdir(parents=True)
            (target / "build.gradle.kts").touch()
            result = device_runner.resolve_target(repo, None, ["libs/cards/src/main/example.kt"])
            self.assertEqual((result["module"], result["directory"]), (":display", "libs/cards"))
            with self.assertRaises(ValueError):
                device_runner.resolve_target(repo, None, ["../private/test.kt"])
            with self.assertRaises(ValueError):
                device_runner.resolve_target(repo, ":display;ls", [])

    def test_unexpected_device_is_never_used(self):
        result = type("Result", (), {"stdout":"List of devices attached\nphysical001\tdevice\n"})()
        with patch.dict("os.environ", {"ANDROID_SERIAL":"physical001"}), patch.object(device_runner.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(ValueError, "模拟器"):
                device_runner._emulator("adb")

    def test_package_manifest_must_target_only_generated_test_package(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            sdk, module = root / "sdk", root / "module"
            apk = module / "build/outputs/apk/androidTest/debug/test.apk"
            apk.parent.mkdir(parents=True)
            apk.touch()
            aapt = sdk / "build-tools/36.0.0/aapt"
            aapt.parent.mkdir(parents=True)
            aapt.touch()
            def capture(args, log, timeout):
                log.write_text('  A: package="dev.polyflow.test.example"\n'
                               '    E: instrumentation (line=4)\n'
                               '      A: android:name(0x1)="androidx.test.runner.AndroidJUnitRunner"\n'
                               '      A: android:targetPackage(0x2)="com.example.user"\n')
                return 0
            with patch.object(device_runner, "_capture", side_effect=capture):
                with self.assertRaisesRegex(ValueError, "目标包"):
                    device_runner._checked_apk(sdk, module, "dev.polyflow.test.example", root)

    def test_cleanup_failure_keeps_passed_device_assertions_but_blocks_delivery(self):
        case = "com.example.DisplayTest#renders"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            module = root / "project/lib"
            module.mkdir(parents=True)
            (module / "build.gradle").touch()
            apk = root / "fixture.apk"
            apk.touch()
            def capture(args, path, timeout):
                if path.name == "instrumentation.log":
                    path.write_text("INSTRUMENTATION_STATUS: class=com.example.DisplayTest\n"
                                    "INSTRUMENTATION_STATUS: test=renders\nINSTRUMENTATION_STATUS_CODE: 0\n"
                                    "OK (1 test)\nINSTRUMENTATION_CODE: -1\n")
                else:
                    path.write_text("adb result")
                return 1 if path.name == "uninstall.log" else 0
            with (patch.object(device_runner.gradle_runner, "_paths", return_value=(root, None, None, None, None)),
                  patch.object(device_runner, "_emulator", return_value=("emulator-5554", "35")),
                  patch.object(device_runner, "_gradle", return_value=0),
                  patch.object(device_runner, "_checked_apk", return_value=apk),
                  patch.object(device_runner, "_capture", side_effect=capture)):
                result = device_runner.run_device(root / "project", {"module":":lib", "directory":"lib", "variant":"debug"},
                                                  [case], root / "evidence")
            self.assertEqual((result["status"], result["test_status"], result["cases"][case]["status"]),
                             ("error", "passed", "passed"))
            self.assertIn(result["device"], result["summary"])
            self.assertIn(result["test_package"], result["summary"])
