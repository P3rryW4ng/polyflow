"""Regression checks for TypeScript discovery and candidate-bound review."""
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, blobs, canonical, make_patch, sha, snapshot_digest
from project import inspect_project
from review_context import _candidate
from typescript_vitest import Vitest, _cases
from workspace import view

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/typescript-shipping"


class TypeScriptVitestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "sample"
        shutil.copytree(EXAMPLE, self.project, ignore=shutil.ignore_patterns("node_modules"))

    def plan(self):
        with view(self.project) as (repo, base, _):
            return inspect_project(repo, base)

    def test_uses_committed_script_imports_and_call_sites(self):
        plan = self.plan()
        self.assertTrue(plan["supported"])
        self.assertEqual(plan["profile"], "typescript-vitest")
        self.assertIn("check:unit", plan["commands"][0])
        self.assertEqual(plan["test_roots"], ["spec"])
        architecture = plan["architecture"]
        self.assertEqual(architecture["runner"]["config"], "vitest.unit.config.ts")
        self.assertEqual({item["file"] for item in architecture["call_sites"]},
                         {"src/orders/list.ts", "src/orders/detail.ts", "src/logistics/tracking.ts"})
        self.assertEqual({item["import_target"] for item in architecture["call_sites"]}, {"src/delivery/label.ts"})
        self.assertEqual([item["package"] for item in architecture["imported_dependencies"]], ["zod"])
        self.assertIn("package-lock.json", plan["snapshot_files"])

    def test_declines_ambiguous_scripts_and_unlocked_package_sources(self):
        manifest = self.project / "package.json"
        expected = manifest.read_bytes()
        data = json.loads(expected)
        data["scripts"]["another:unit"] = data["scripts"]["check:unit"]
        manifest.write_text(json.dumps(data))
        self.assertFalse(self.plan()["supported"])
        self.assertIn("唯一", self.plan()["reason"])
        manifest.write_bytes(expected)
        lock = self.project / "package-lock.json"
        data = json.loads(lock.read_text())
        data["packages"]["node_modules/zod"]["resolved"] = "https://example.invalid/zod.tgz"
        lock.write_text(json.dumps(data))
        self.assertFalse(self.plan()["supported"])
        self.assertIn("registry", self.plan()["reason"])

    def test_startup_failure_and_empty_result_have_no_assertion_evidence(self):
        path = str(self.project / "spec/orders.spec.ts")
        plan = self.plan()
        results = {"testResults": [{"name": path, "status": "failed", "assertionResults": []}]}
        self.assertEqual(_cases(json.dumps(results), self.project, plan), ([], True))
        self.assertEqual(_cases('{"testResults":[]}', self.project, plan), ([], False))

    def test_runner_uses_same_resolved_working_path_as_the_sandbox(self):
        alias = self.root / "alias"
        alias.symlink_to(self.project, target_is_directory=True)
        deps = self.root / "deps"
        deps.mkdir()
        runtime = Vitest(Path("/usr/bin/true"), Path("/usr/bin/true"), deps, self.plan(), [], "test lock")

        def execute(argv, work, env):
            self.assertEqual(work, self.project)
            self.assertIn(str(self.project), Path(argv[2]).read_text())
            report = {"testResults": [{"name": str(work / "spec/orders.spec.ts"), "status": "passed",
                       "assertionResults": [{"title": "real case", "status": "passed", "ancestorTitles": []}]}]}
            Path(argv[-1]).write_text(json.dumps(report))
            return 0, b"", b""

        with patch("project._run_bounded", side_effect=execute):
            result = runtime.run(alias, self.root / "result")
        self.assertEqual((result["status"], result["executed"], result["cwd"]), ("passed", 1, str(self.project)))

    def test_candidate_source_change_invalidates_tested_snapshot(self):
        with view(self.project) as (repo, base, _):
            plan = inspect_project(repo, base)
            original = blobs(repo, base, plan["snapshot_files"])
            source = "src/delivery/label.ts"
            tested = {source: (original[source][0] + b"\n// tested\n", False)}
            mutated = {source: (original[source][0] + b"\n// changed after tests\n", False)}
            contract, standards = {}, {}
            old_digest = snapshot_digest({**original, **tested})

            def documentation(patch):
                change = sha(canonical([base, sha(patch), contract, standards]))
                evidence = {"base_commit": base, "change_id": change, "patch_sha256": sha(patch),
                            "snapshot_paths": sorted(original), "candidate": {"snapshot_sha256": old_digest}}
                return {"test_evidence": evidence, "evidence_id": sha(canonical(evidence)), "change_id": change,
                        "contract": contract, "standards": standards, "diff": patch.decode()}

            saved_patch = make_patch(self.root / "tested", original, tested)
            with _candidate(repo, base, saved_patch, documentation(saved_patch)) as (_, binding):
                self.assertEqual(binding["snapshot_sha256"], old_digest)
            changed_patch = make_patch(self.root / "changed", original, mutated)
            with self.assertRaisesRegex(WorkflowError, "测试证据的版本"):
                with _candidate(repo, base, changed_patch, documentation(saved_patch)):
                    self.fail("old evidence must be rejected before review")
            with self.assertRaisesRegex(WorkflowError, "源码快照"):
                with _candidate(repo, base, changed_patch, documentation(changed_patch)):
                    self.fail("relabeling the patch cannot change the tested snapshot")
