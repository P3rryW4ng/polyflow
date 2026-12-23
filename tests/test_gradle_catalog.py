"""The module index stays local. Only a bounded list of source hints goes to Codex."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ADAPTER = Path(__file__).resolve().parents[1]/"adapters/android"


def project(module, folder, dependencies=()):
    return dict(path=module, directory=folder, android=True, dependencies=list(dependencies),
                tests=["testDebugUnitTest"],
                sources={"main":[folder+"/src/main/"+x for x in ("kotlin", "java", "res")],
                         "debug":[folder+"/src/debug/kotlin"], "test":[folder+"/src/test/java"],
                         "testDebug":[folder+"/src/testDebug/kotlin"]})


class CatalogTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(ADAPTER), *sys.path]):
            self.g = importlib.import_module("gradle_model")
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name).resolve()
        self.git("init", "-q", "--template=")
        self.model = dict(projects=[project(":shell", "app", [":supply"]),
                                    project(":supply", "lib"), project(":extra", "unused")],
                          included_builds=[dict(name="plugins", directory="logic")])

    def git(self, *args):
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True, env=env).strip()

    def freeze(self):
        self.git("add", "-f", "--", ".")
        return self.git("write-tree")

    def add(self, path, contents="package stock\n"):
        file = self.root/path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents)
        return file

    def test_regular_files_on_declared_roots_only(self):
        code = "lib/src/main/kotlin/Pick.kt"
        valid = {code, "lib/src/main/java/Result.java", "lib/src/main/res/layout-land/pick.xml",
                 "lib/src/debug/kotlin/Trace.kt"}
        tests = {"lib/src/test/java/ResultTest.java", "lib/src/testDebug/kotlin/PickTest.kt"}
        for path in valid | tests:
            self.add(path, "ReserveItem\n")
        for path in ["lib/src/main/kotlin/secrets/Bad.kt", "lib/src/main/kotlin/.gitignore.kt",
                     "lib/src/main/kotlin/role-docs/Note.kt", "lib/src/main/kotlin/Private/Code.kt",
                     "lib/src/main/kotlin/Bad Name.kt", "lib/src/main/kotlin/目录/Bad.kt",
                     "lib/src/main/res/values/strings.xml", "lib/src/main/res/layout/Invalid.xml",
                     "lib/src/release/kotlin/Only.kt", "logic/src/main/kotlin/Plugin.kt",
                     "lib/src/test/kotlin/Unregistered.kt", "lib/src/androidTest/java/Host.java",
                     "unused/src/main/java/file.keystore", "lib/src/main/kotlin/fixture.xml"]:
            self.add(path, "ReserveItem\n")
        (self.root/"lib/src/main/kotlin/Redirect.kt").symlink_to(self.root/code)
        base = self.freeze()
        self.add("lib/src/main/kotlin/NotTracked.kt", "ReserveItem")
        self.add(code, "completely changed")
        catalog = self.g.build_catalog(self.root, base, self.model, "ReserveItem", [])
        rows = {row["module"]:row for row in catalog["modules"]}
        self.assertEqual(set(rows), {":shell", ":supply", ":extra"})
        self.assertEqual(set(rows[":supply"]["production"]), valid)
        self.assertEqual(set(rows[":supply"]["tests"]), tests)
        self.assertEqual(rows[":supply"]["production_count"], len(valid))
        self.assertEqual(rows[":supply"]["test_count"], len(tests))
        self.assertEqual(rows[":shell"]["dependencies"], [":supply"])
        self.assertEqual(catalog["term_file_counts"], {"reserveitem":len(valid|tests)})

    def test_rare_signals_outrank_repeated_package_names_and_bindings_take_precedence(self):
        shared = "app/src/main/kotlin/Screen.kt"
        specific = "lib/src/main/java/ReserveItem.java"
        self.add(shared, "SAMPLE_ORG\n"*1000)
        for i in range(80):
            self.add(f"lib/src/main/java/A{i}.java", "package sample_org\n")
        self.add(specific, "ReserveItem\nHIDDEN_LITERAL\n")
        base = self.freeze()
        args = (self.root, base, self.model, "SAMPLE_ORG", ["响应ReserveItem请求"])
        with patch.object(self.g, "batch_git", wraps=self.g.batch_git) as calls:
            catalog = self.g.build_catalog(*args)
        self.assertEqual(calls.call_count, 1)
        self.assertEqual(catalog["term_file_counts"], {"sample_org":81, "reserveitem":1})
        display = self.g.public_catalog(catalog)
        self.assertEqual(display[0]["module"], ":supply")
        self.assertEqual(display[0]["production"][0], specific)
        self.assertIn("reserveitem", display[0]["evidence"][specific])
        self.assertNotIn("HIDDEN_LITERAL", json.dumps(catalog))
        self.assertEqual(display, self.g.public_catalog(json.loads(json.dumps(catalog))))
        bound = self.g.build_catalog(*args, bound_paths=(shared, "fake/path.kt"))
        self.assertEqual(bound["modules"][0]["module"], ":shell")
        self.assertIn("binding", bound["modules"][0]["evidence"][shared])
        self.assertNotIn("fake/path.kt", json.dumps(bound))

    def test_public_view_is_bounded_and_preserves_all_modules(self):
        self.model["projects"] = [project(f":feature{i}", f"area{i}") for i in range(84)]
        for i in range(84):
            for k in range(4):
                self.add(f"area{i}/src/main/kotlin/{'Nested'*20}{k}.kt", "ReserveItem\n")
        catalog = self.g.build_catalog(self.root, self.freeze(), self.model, "ReserveItem", [])
        public = self.g.public_catalog(catalog)
        self.assertLessEqual(len(json.dumps(public, ensure_ascii=False)), 80000)
        self.assertEqual({r["module"] for r in public}, {p["path"] for p in self.model["projects"]})
        self.assertTrue(all(r["production_count"] == 4 for r in public))
        self.assertTrue(all(len(r["production"]) == 4 for r in catalog["modules"]))
        self.assertTrue(all(r["production"] for r in public))
        self.assertTrue(all(set(r["evidence"]) <= set(r["production"]) for r in public))
        self.assertTrue(any(len(r["production"]) < 4 for r in public))

    def test_ambiguous_source_alias_and_invalid_model_fail_closed(self):
        self.add("lib/src/main/java/One.java")
        base = self.freeze()
        with patch.object(self.g, "git", return_value=b"100644 blob 1 0\tlib/src/main/java/One.java\0"
                                                     b"100644 blob 2 0\tlib/src/main/java/ONE.java\0"):
            with self.assertRaisesRegex(self.g.DiscoveryError, "大小写"):
                self.g.build_catalog(self.root, base, self.model, "", [])
        self.model["projects"][0]["directory"] = "../outside"
        with self.assertRaises(ValueError):
            self.g.build_catalog(self.root, base, self.model, "", [])

    def test_large_request_uses_layered_proof_only_before_reading_inline_snippets(self):
        self.add("settings.gradle.kts")
        feature = "lib/src/main/java/Pick.java"
        test = "lib/src/test/java/PickTest.java"
        other = "app/src/main/kotlin/Maybe.kt"
        for path in (feature, test, other):
            self.add(path, "PickBatch\n")
        for i in range(self.g.INLINE_MATCH_LIMIT):
            self.add(f"lib/src/main/java/Other{i}.java", "PickBatch\n")
        base = self.freeze()

        def selector(options):
            self.fail("inline prompt must not be sent for a large scope")

        def layered(catalog):
            self.assertEqual(catalog["base_commit"], base)
            self.assertEqual(catalog["term_file_counts"]["pickbatch"], self.g.INLINE_MATCH_LIMIT + 3)
            return dict(module=":supply", evidence_files=[feature, test], reason="tested owner")

        selector.layered = layered
        with patch.object(self.g, "_matches", side_effect=AssertionError("eagerly read sources")):
            plan = self.g.scoped_plan(self.root, base, self.model, "PickBatch", [], selector)
        self.assertEqual(plan["modules"], [":supply"])
        self.assertEqual(plan["tasks"][0]["task"], ":supply:testDebugUnitTest")
        self.assertEqual(plan["model_focus"], [feature])
        self.assertEqual(plan["model_tests"], [test])
        self.assertEqual(plan["model_proof"], [feature, test])
        self.assertEqual(plan["rationale"], [":supply：tested owner", feature, test])
        selector.layered = lambda catalog: dict(module=":supply", evidence_files=[other], reason="unsafe")
        with self.assertRaisesRegex(self.g.DiscoveryError, "依据"):
            self.g.scoped_plan(self.root, base, self.model, "PickBatch", [], selector)

    def test_small_selection_retains_inline_context_and_no_signal_can_request_evidence(self):
        self.add("settings.gradle")
        code = "lib/src/main/kotlin/Storage.kt"
        self.add(code, "fun ReserveStock() {}\n")
        self.add("app/src/main/java/Caller.java", "ReserveStock();\n")
        base = self.freeze()

        def selector(options):
            self.assertEqual(len(options), 2)
            self.assertIn("ReserveStock", options[1]["production"][code][0])
            return dict(module=":supply", evidence_files=[code], reason="inline")

        selector.layered = lambda catalog: dict(module=":supply", evidence_files=[code], reason="layered")
        plan = self.g.scoped_plan(self.root, base, self.model, "ReserveStock", [], selector)
        self.assertEqual(plan["rationale"], [":supply：inline", code])
        plan = self.g.scoped_plan(self.root, base, self.model, "预留库存", [], selector)
        self.assertEqual(plan["rationale"], [":supply：layered", code])

    def test_single_module_keeps_test_as_proof_and_name_matched_production(self):
        self.add("settings.gradle")
        code = "lib/src/main/java/Reservation.java"
        test = "lib/src/test/java/ReservationTest.java"
        self.add(code)
        self.add(test, "String state = \"RESERVE_OK\";\n")
        self.add("app/src/main/java/Private/Leak.java", "RESERVE_OK\n")
        plan = self.g.scoped_plan(self.root, self.freeze(), self.model, "RESERVE_OK", [])
        self.assertEqual(plan["modules"], [":supply"])
        self.assertEqual(plan["model_focus"], [code])
        self.assertEqual(plan["model_proof"], [test])

    def test_batched_object_read_is_limited_and_fails_closed_on_invalid_results(self):
        records = {str(i): (":supply", "production", b"id", size)
                   for i, size in enumerate([4_000_000, 4_000_000, 1, *([1]*1024)])}
        self.assertEqual([len(batch) for batch in self.g._source_batches(records)], [2, 1024, 1])
        self.add("lib/src/main/java/Pick.java", "ReserveItem")
        base = self.freeze()
        with patch.object(self.g, "batch_git", return_value=b"id blob 1\n?\n"):
            with self.assertRaisesRegex(self.g.DiscoveryError, "读取结果"):
                self.g.build_catalog(self.root, base, self.model, "ReserveItem", [])
