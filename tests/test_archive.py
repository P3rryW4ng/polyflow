"""Release archival through the CLI and MCP, using disposable Git repositories."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "tests"))
import server
import test_android_bridge
import test_workflow_rules
from common import git, read, save, sha


class ArchiveFixture(unittest.TestCase):
    def register(self, flow, title):
        # Reuse the four-role fixtures. Git, patch application and archival are real.
        self.flow = flow
        self.addCleanup(flow.doCleanups)
        self.repo = self.flow.repo
        self.state = self.flow.root / "state"
        env = patch.dict(os.environ, POLYFLOW_STATE=str(self.state))
        env.start()
        self.addCleanup(env.stop)
        self.request_id = "dedup-fixture"
        self.title = title
        self.run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"polyflow:{self.state}:{self.request_id}"))
        self.job = self.state / "jobs" / self.run_id
        self.out = self.job / "artifacts"
        self.flow.out = self.out
        self.source_inputs = self.flow.root / "requirements"
        self.source_inputs.mkdir()
        self.flow.config["input_root"] = str(self.source_inputs)
        save(self.state / "config.json", self.flow.config)
        save(self.job / "request.json", {"title": self.title, "files": [], "config": self.flow.config})
        (self.job / "active.lock").touch()

    def finish(self, report):
        self.assertEqual(report["status"], "passed", report)
        save(self.job / "status.json", {"state": "finished", "run_id": self.run_id, "result": report})

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", message)
        return git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()

    def release(self):
        self.assertEqual(server.apply_change(self.run_id, True)["status"], "applied")
        return self.commit("publish accepted source and tests")

    def archive(self, revision, confirmed=False):
        return server.archive_job(self.run_id, revision, confirmed=confirmed)


class ArchiveTests(ArchiveFixture):
    def setUp(self):
        flow = test_workflow_rules.RulesTests()
        flow.setUp()
        self.register(flow, "0 显示今天")
        git(self.repo, "init", "-q", "--template=")
        self.base = self.commit("base")
        self.test_path = self.flow.run_product()
        self.finish(read(self.out / "report.json"))

    def test_release_preview_cli_and_confirm_via_mcp(self):
        release = self.release()
        git(self.repo, "tag", "sample-v1", release)
        files = {p.relative_to(self.job).as_posix(): p.read_bytes() for p in self.job.rglob("*") if p.is_file()}
        original_input = self.source_inputs / "request.md"
        original_input.write_text(self.title)
        other = self.job.parent / str(uuid.uuid4()) / "request.json"
        save(other, {"title": "another job"})
        cli = subprocess.run(
            [sys.executable, str(HERE / "manage.py"), "archive", self.run_id, "--revision", "sample-v1"],
            text=True, capture_output=True, check=True,
        )
        preview = json.loads(cli.stdout)
        self.assertEqual((preview["state"], preview["release_commit"]), ("archive_preview", release))
        self.assertIn("artifacts/review.json", preview["files"])
        self.assertIn("request.json", preview["files"])
        self.assertEqual(preview["file_count"], len(preview["files"]))
        self.assertGreater(preview["byte_count"], 0)
        for name, content in files.items():
            self.assertEqual((self.job / name).read_bytes(), content, name)
        request = {"jsonrpc": "2.0", "id": 17, "method": "tools/call",
                   "params": {"name": "archive_job", "arguments":
                              {"run_id": self.run_id, "revision": release, "confirmed": True}}}
        mcp = subprocess.run([sys.executable, "-I", str(HERE / "server.py")],
                             input=json.dumps(request) + "\n", text=True, capture_output=True, check=True)
        result = json.loads(mcp.stdout)["result"]
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(json.loads(result["content"][0]["text"])["state"], "archived")
        self.assertEqual(server.status(self.run_id)["release_commit"], release)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.job / "request.json").exists())
        self.assertFalse((self.job / "status.json").exists())
        self.assertEqual(original_input.read_text(), self.title)
        self.assertEqual(read(other)["title"], "another job")
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, b"")
        self.assertTrue((self.repo / self.test_path).is_file())
        self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.decode().strip(), release)
        index_files = [p for p in self.job.rglob("*") if p.is_file() and p.stat().st_size]
        self.assertEqual(len(index_files), 1, index_files)
        index_text = json.dumps(read(index_files[0]), ensure_ascii=False)
        for private in (self.title, str(self.repo), str(self.source_inputs), self.test_path, "unit-model"):
            self.assertNotIn(private, index_text)
        self.assertEqual(self.archive(release, True)["state"], "archived")
        with self.assertRaises(ValueError):
            self.archive(self.base, True)
        with self.assertRaises(ValueError):
            server.apply_change(self.run_id, True)

    def test_requires_applied_receipt_and_matching_source_and_tests(self):
        with self.assertRaises(ValueError):
            self.archive(self.base, True)
        release = self.release()
        receipt = self.out / "applied.json"
        original_receipt = read(receipt)
        receipt.unlink()
        with self.assertRaises(ValueError):
            self.archive(release, True)
        save(receipt, {"patch_sha256": "0" * 64})
        with self.assertRaises(ValueError):
            self.archive(release, True)
        save(receipt, original_receipt)
        for revision in ("", "missing-release", self.base):
            with self.subTest(revision=revision), self.assertRaises(ValueError):
                self.archive(revision, True)
        for path in ("src/dispatch/labels.py", self.test_path):
            with self.subTest(path=path):
                (self.repo / path).write_text("# packaging mistake\n")
                mismatch = self.commit("release with one mismatched file")
                with self.assertRaises(ValueError):
                    self.archive(mismatch, True)
                git(self.repo, "restore", "--source", release, "--", path)
        self.assertTrue((self.out / "change.patch").is_file())

    def test_confirm_pins_the_previewed_commit_even_when_a_tag_moves(self):
        first = self.release()
        git(self.repo, "tag", "release-v1", first)
        self.assertEqual(self.archive("release-v1")["release_commit"], first)
        (self.repo / "changelog.md").write_text("release metadata")
        second = self.commit("unrelated release metadata")
        git(self.repo, "tag", "-f", "release-v1", second)
        for ref in ("release-v1", first[:8], "HEAD", "HEAD~1"):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                self.archive(ref, True)
        self.assertEqual(self.archive("release-v1")["release_commit"], second)
        dirty = self.repo / self.test_path
        dirty.write_text("# edits after the release\n")
        self.assertEqual(self.archive(first, True)["release_commit"], first)
        self.assertEqual(dirty.read_text(), "# edits after the release\n")

    def test_foreign_links_and_worktrees_block_deletion(self):
        release = self.release()
        outside = self.flow.root / "personal-note"
        outside.write_text("unrelated")
        link = self.out / "linked-note"
        link.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.archive(release, True)
        self.assertTrue(link.is_symlink())
        self.assertEqual(outside.read_text(), "unrelated")
        link.unlink()
        worktree = self.out / "independent-checkout"
        git(self.repo, "worktree", "add", "--detach", str(worktree), release)
        with self.assertRaises(ValueError):
            self.archive(release, True)
        self.assertTrue((worktree / self.test_path).is_file())
        self.assertIn(str(worktree), git(self.repo, "worktree", "list", "--porcelain").stdout.decode())
        self.assertTrue((self.out / "report.json").is_file())
        self.assertTrue((self.job / "request.json").is_file())

    def test_numeric_tag_and_short_commit_name_collision(self):
        release = self.release()
        git(self.repo, "tag", "20261203", release)
        self.assertEqual(self.archive("20261203")["release_commit"], release)
        with self.assertRaises(ValueError):
            self.archive("20261203", True)
        (self.repo / "release-notes.md").write_text("release notes")
        next_release = self.commit("release with notes")
        short_name = release[:12]
        self.assertEqual(self.archive(short_name)["release_commit"], release)
        git(self.repo, "tag", short_name, next_release)
        with self.assertRaises(ValueError):
            self.archive(short_name)
        explicit_tag = f"refs/tags/{short_name}"
        self.assertEqual(self.archive(explicit_tag)["release_commit"], next_release)
        with self.assertRaises(ValueError):
            self.archive(explicit_tag, True)
        self.assertEqual(self.archive(release, True)["release_commit"], release)

    def test_undeclared_standard_log_blocks_cleanup(self):
        release = self.release()
        note = self.out / "candidate" / "check.log"
        note.write_text("user's investigation")
        with self.assertRaises(ValueError):
            self.archive(release, True)
        self.assertEqual(note.read_text(), "user's investigation")
        self.assertTrue((self.out / "report.json").is_file())

    def test_archive_preserves_old_request_id_semantics(self):
        release = self.release()
        self.archive(release, True)
        with patch("server.subprocess.Popen") as worker:
            identical = server.start_job(self.title, [], self.request_id)
            self.assertEqual((identical["run_id"], identical["state"]), (self.run_id, "archived"))
            for title, files in (("different title", []), (self.title, ["new.md"])):
                with self.assertRaises(ValueError):
                    server.start_job(title, files, self.request_id)
            save(self.state / "config.json", {**self.flow.config, "workspace": str(self.flow.root)})
            with self.assertRaises(ValueError):
                server.start_job(self.title, [], self.request_id)
            with self.assertRaises(ValueError):
                server.status(self.run_id)
            worker.assert_not_called()

    def test_resume_partial_cleanup_with_same_release(self):
        import archive_job
        release = self.release()
        remove = archive_job._remove_entry
        calls = []

        def stop_after_one(path, entry):
            if calls:
                raise OSError("simulated interruption")
            remove(path, entry)
            calls.append(path)

        with patch.object(archive_job, "_remove_entry", side_effect=stop_after_one):
            with self.assertRaises((OSError, ValueError)):
                self.archive(release, True)
        self.assertEqual(len(calls), 1)
        self.assertFalse(calls[0].exists())
        self.assertEqual(server.status(self.run_id)["state"], "archiving")
        with self.assertRaises(ValueError):
            self.archive(self.base, True)
        self.assertEqual(self.archive(release, True)["state"], "archived")
        self.assertFalse(self.out.exists())

    def test_concurrent_apply_and_second_confirm_during_cleanup(self):
        import archive_job
        release = self.release()
        entered = Event()
        resume = Event()
        remove = archive_job._remove_entry

        def pause_cleanup(path, entry):
            entered.set()
            self.assertTrue(resume.wait(timeout=10))
            remove(path, entry)

        with patch.object(archive_job, "_remove_entry", side_effect=pause_cleanup), ThreadPoolExecutor(3) as pool:
            first = pool.submit(self.archive, release, True)
            try:
                self.assertTrue(entered.wait(timeout=10))
                apply = pool.submit(server.apply_change, self.run_id, True)
                second = pool.submit(self.archive, release, True)
            finally:
                resume.set()
            self.assertEqual(first.result(timeout=10)["state"], "archived")
            self.assertEqual(second.result(timeout=10)["state"], "archived")
            with self.assertRaises(ValueError):
                apply.result(timeout=10)
        self.assertFalse(self.out.exists())
        self.assertEqual(git(self.repo, "status", "--porcelain").stdout, b"")


class ArchiveWorkflowVariants(ArchiveFixture):
    def test_android_release_uses_only_the_third_accepted_round(self):
        flow = test_android_bridge.BridgeTest()
        flow.setUp()
        self.register(flow, "Normalize negative counts to zero.")
        flow.fixture("android")

        def model(backend, selected, role, docs, schema):
            result, receipt = flow.model(backend, selected, role, docs, schema)
            if role == "tester" and attempt > 1:
                test = result["files"][0]
                name = f"Keep{attempt}Test"
                test["path"] = test["path"].replace("NegativeTest", name)
                test["content"] = (test["content"].replace("NegativeTest", name)
                                   .replace("negativesToZero", "positive").replace("0, Counter.normalize(-1)",
                                                                                   f"{attempt}, Counter.normalize({attempt})"))
                case = result["expected_tests"][0]
                case.pop("acceptance_ids")
                case.update(class_name="product." + name, method_name="positive")
            if role == "developer":
                file = result["files"][0]
                if attempt < 3:
                    file["content"] = file["content"].replace("return Math", f"return n == {attempt + 1} ? 0 : Math")
                if "decision" in schema["required"]:
                    result["decision"] = "Keep positives unchanged."
                if "read_more" in schema["required"]:
                    result["read_more"] = []
            if role == "reviewer" and attempt < 3:
                result.update(approved=False, reason=f"Check positive value {attempt + 1}.")
            return result, receipt

        def gradle(snapshot, config, results_dir):
            result = flow.gradle(snapshot, config, results_dir)
            body = (snapshot / test_android_bridge.JAVA).read_text()
            for i in range(2, attempt + 1):
                result["cases"].append({"class_name":f"product.Keep{i}Test", "method_name":"positive",
                                        "status":"failed" if f"n == {i} ?" in body else "passed"})
            failures = sum(row["status"] == "failed" for row in result["cases"])
            result.update(executed=attempt, failures=failures, skipped=0,
                          status="tests_failed" if failures else "passed")
            return result

        with patch("providers.call_role", side_effect=model), test_android_bridge.stub_gradle(gradle), \
             patch.object(server, "_launch_worker", side_effect=lambda job, active, initial: server.work(job.name)):
            attempt = 1
            server.work(self.run_id)
            first = server.status(self.run_id)
            self.assertEqual(first["result"]["status"], "needs_changes", first)
            attempt = 2
            second = server.resume_android_review(self.run_id, expected_attempt=1)
            self.assertEqual(second.get("result", {}).get("status"), "needs_changes", second)
            with self.assertRaises(ValueError):
                self.archive(flow.revision)
            previous = [self.out, Path(second["artifacts_dir"])]
            saved = {p:p.read_bytes() for d in previous for p in d.rglob("*") if p.is_file()}
            attempt = 3
            current = server.resume_android_review(self.run_id, expected_attempt=2)
        self.assertEqual(current.get("result", {}).get("status"), "passed", current)
        out = Path(current["artifacts_dir"])
        target = server.preview_change(self.run_id)
        identity = {key:target[key] for key in ("candidate_id", "evidence_id")}
        self.assertEqual(identity["candidate_id"], current["result"]["change_id"])
        with self.assertRaises(ValueError):
            server.apply_change(self.run_id, True, candidate_id=second["result"]["change_id"],
                                evidence_id=second["result"]["evidence_id"])
        self.assertEqual(server.apply_change(self.run_id, True, **identity)["status"], "applied")
        release = self.commit("publish third round in fixture")
        note = out / "unrelated.txt"
        note.write_text("private note")
        foreign = out / "foreign-link"
        foreign.symlink_to(self.repo)
        with self.assertRaises(ValueError):
            self.archive(release, True)
        foreign.unlink()
        receipt = out / "applied.json"
        applied = read(receipt)
        save(receipt, {**applied, "evidence_id":second["result"]["evidence_id"]})
        with self.assertRaises(ValueError):
            self.archive(release, True)
        save(receipt, applied)
        for path in (out/"android/reproduction/rejected/junit-1.xml", out/"review.json",
                     previous[-1]/"android/change.patch"):
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            with self.assertRaises(ValueError):
                self.archive(release, True)
            path.write_bytes(original)
        self.assertFalse((self.job / "archive.json").exists())
        preview = self.archive(release)
        self.assertEqual(preview["review_attempt"], 3)
        self.assertIn(str(note.relative_to(self.job)), preview["retained"])
        for d in previous:
            self.assertIn(str(d.relative_to(self.job)), preview["retained"])
        for phase in ("reproduction/baseline", "reproduction/rejected", "gradle/01/candidate"):
            self.assertIn(str(out.relative_to(self.job)/"android"/phase/"junit-1.xml"), preview["files"])
        self.assertEqual(self.archive(release, True)["state"], "archived")
        index = server.status(self.run_id)
        self.assertEqual({key:index[key] for key in identity}, identity)
        self.assertEqual(index["writeback"], "applied")
        self.assertEqual(saved, {p:p.read_bytes() for p in saved})
        self.assertEqual(note.read_text(), "private note")
        self.assertFalse(any((self.job / name).exists() for name in preview["files"]))

    def test_extension_test_artifacts_are_selected_by_recorded_name_and_hash(self):
        from archive_job import _check_outputs
        with TemporaryDirectory() as tmp:
            job = Path(tmp).resolve()
            prefix = Path("artifacts")
            evidence = {}
            for phase in ("baseline", "candidate"):
                case = job / prefix / phase / "extension-results.ndjson"
                case.parent.mkdir(parents=True)
                case.write_bytes(b'{"suite":"extension"}\n')
                evidence[phase] = {"case_artifact": case.name, "case_artifact_sha256": sha(case.read_bytes())}
                (case.parent / "unrelated.txt").write_text("not recorded by the extension")
                (case.parent / "check.log").write_text("phase log")
            evidence["candidate"]["log"] = "check.log"
            selected = _check_outputs(job, prefix, evidence)
            self.assertIn(prefix / "candidate/check.log", selected)
            self.assertNotIn(prefix / "baseline/check.log", selected)
            for phase in evidence:
                self.assertIn(prefix / phase / "extension-results.ndjson", selected)
                self.assertNotIn(prefix / phase / "unrelated.txt", selected)
            (job / prefix / "candidate" / "extension-results.ndjson").write_text("changed")
            with self.assertRaises(ValueError):
                _check_outputs(job, prefix, evidence)

    def test_android_cleans_both_sets_of_junit_results_and_preserves_role_notes(self):
        flow = test_android_bridge.BridgeTest()
        flow.setUp()
        self.register(flow, "Normalize negative counts to zero.")
        flow.fixture("android")
        gradle = flow.gradle

        def run_gradle(snapshot, config, results_dir):
            result = gradle(snapshot, config, results_dir)
            if results_dir.name == "candidate":
                (results_dir / "gradle.log").write_text("runner log")
                result["log"] = "gradle.log"
            return result

        with patch.object(flow, "gradle", side_effect=run_gradle):
            self.finish(flow.run_case())
        release = self.release()
        foreign_log = self.out / "android/gradle/01/baseline/gradle.log"
        foreign_log.write_text("user's investigation")
        with self.assertRaises(ValueError):
            self.archive(release, True)
        self.assertEqual(foreign_log.read_text(), "user's investigation")
        self.assertTrue((self.out / "report.json").is_file())
        foreign_log.unlink()
        preview = self.archive(release)
        self.assertIn("artifacts/android/gradle/01/candidate/gradle.log", preview["files"])
        for phase in ("baseline", "candidate"):
            self.assertIn(f"artifacts/android/gradle/01/{phase}/junit-1.xml", preview["files"])
        private = Path(flow.config["private_root"]) / "coordinator.md"
        old_note = private.read_bytes()
        self.assertEqual(self.archive(release, True)["release_commit"], release)
        self.assertEqual(private.read_bytes(), old_note)
        self.assertTrue((self.repo / test_android_bridge.JTEST).is_file())
        self.assertFalse(self.out.exists())

    def test_plain_folder_after_rework_archives_against_enclosing_release_repo(self):
        flow = test_workflow_rules.RulesTests()
        flow.setUp()
        parent = flow.root / "product"
        parent.mkdir()
        nested = parent / "component"
        flow.repo.rename(nested)
        flow.repo = nested
        flow.config["workspace"] = str(nested)
        self.register(flow, "0 显示今天")
        verdicts = []

        def reject_first(role, docs, result):
            if role == "reviewer":
                if not verdicts:
                    result.update(approved=False, reason="Clarify the implementation.", test_brief=[])
                verdicts.append(result["approved"])
            return result

        accepted_test = flow.run_product(adjust=reject_first)
        self.assertEqual(verdicts, [False, True])
        self.finish(read(self.out / "report.json"))
        self.assertEqual(server.apply_change(self.run_id, True)["status"], "applied")
        with self.assertRaises(ValueError):
            self.archive("sample-v1")
        git(parent, "init", "-q", "--template=")
        release = self.commit("publish component in the product repository")
        preview = self.archive(release)
        self.assertIn("artifacts/attempts/01/review.json", preview["files"])
        self.assertIn("artifacts/review-context.json", preview["files"])
        first_audit = "artifacts/attempts/01/review-context.json"
        self.assertIn(first_audit, preview["files"])
        audit_path = self.job / first_audit
        original = audit_path.read_bytes()
        audit_path.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "第一次评审"):
            self.archive(release, True)
        audit_path.write_bytes(original)
        self.assertIn("artifacts/attempts/01/candidate/unittest.json", preview["files"])
        self.assertEqual(self.archive(release, True)["state"], "archived")
        self.assertTrue((nested / accepted_test).is_file())
        self.assertFalse(self.out.exists())
