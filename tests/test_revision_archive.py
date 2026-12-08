"""Publish a versioned delivery to a test clone and exercise the real archive MCP."""
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import server
import test_revision_write_engine as write_fixture
from common import canonical, git, read, save, sha
from writeback_target import copy_binding


class RevisionArchiveTests(unittest.TestCase):
    def prepare_job(self, latest_version=3):
        fixture = write_fixture.RevisionWriteEngineTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        root = fixture.out.parents[2]
        self.state = root / "state"
        self.run_id = str(uuid4())
        self.job = self.state / "jobs" / self.run_id
        self.job.mkdir(parents=True)
        self.copy = fixture.copy
        self.config = {**fixture.config, "input_root": str(root / "inputs")}
        (root / "inputs").mkdir()
        self.config["writeback_copy"] = copy_binding(self.copy, self.state, self.config)
        save(self.state / "config.json", self.config)
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(self.state)))
        self.receipts = self.state / "writebacks" / self.run_id / f"v{latest_version}"
        folders = [self.job, *(self.job / f"revision-v{version}" for version in range(2, latest_version + 1))]
        latest = folders[-1]
        latest.mkdir()
        fixture.out.rename(latest / "artifacts")
        self.out = latest / "artifacts"
        self.base = fixture.report["base_commit"]
        self.candidate = fixture.report["candidate_commit"]
        self.tree = fixture.evidence["tree"]
        evidence = {**fixture.evidence, "tests": []}
        evidence_id = sha(canonical(evidence))
        save(self.out / "evidence.json", evidence)
        save(self.out / "review.json", {**read(self.out / "review.json"), "evidence_id": evidence_id})
        save(self.out / "contract.json", {"summary":"Count one item.", "bindings":[], "acceptance":[]})
        hashes = {name: sha((self.out / name).read_bytes()) for name in fixture.report["artifact_sha256"]}
        self.report = {**fixture.report, "evidence_id":evidence_id, "artifact_sha256":hashes}
        for version, folder in enumerate(folders, 1):
            report = {**self.report, "version":version}
            artifacts = folder / "artifacts"
            if folder != latest:
                artifacts.mkdir(parents=True)
                for name in hashes:
                    (artifacts / name).write_bytes((self.out / name).read_bytes())
                for phase in ("targeted", "candidate"):
                    (artifacts / phase).mkdir()
                    (artifacts / phase / "cases.json").write_bytes(b"[]")
            save(artifacts / "report.json", report)
            save(folder / "status.json", {"state":"finished", "run_id":self.run_id, "result":report,
                                         "candidate_commit":self.candidate})
            (folder / "active.lock").touch()
            if version > 1:
                save(folder / "request.json", {"parent_version":version-1, "parent_commit":self.candidate,
                     "parent_evidence_id":evidence_id, "base_commit":self.base})
        save(self.job / "request.json", {"title":"Count one item.", "files":[], "config":self.config})
        server.apply_change(self.run_id, True, self.candidate, evidence_id, self.candidate)
        git(self.copy, "add", fixture.file)
        fixture.commit(self.copy)
        self.release = git(self.copy, "rev-parse", "HEAD").stdout.decode().strip()
        git(self.copy, "tag", "local-release", self.release)
        (self.job / "personal-note.txt").write_text("Keep this.")

    def rpc(self, **args):
        message = {"jsonrpc":"2.0", "id":1, "method":"tools/call", "params":{
            "name":"archive_job", "arguments":{"run_id":self.run_id, **args}}}
        return server.dispatch(message)["result"]

    def preview(self):
        response = self.rpc(revision="local-release")
        self.assertFalse(response.get("isError"), response)
        return json.loads(response["content"][0]["text"])

    def files(self):
        return {str(p): p.read_bytes() for root in (self.job, self.receipts) for p in root.rglob("*") if p.is_file()}

    def test_wrong_manifest_digest_and_wrong_tag_do_not_write_index_or_delete(self):
        self.prepare_job()
        preview = self.preview()
        self.assertEqual(preview["release_tree"], self.tree)
        before = self.files()
        for extra, reason in (({}, "须提供"), ({"cleanup_manifest_sha256":"0"*64}, "摘要不一致"),
                              ({"cleanup_manifest_sha256":preview["cleanup_manifest_sha256"],
                                "release_tag":"no-such-tag"}, "发布标签已变化")):
            with self.subTest(extra=extra):
                result = self.rpc(revision=self.release, confirmed=True, **extra)
                self.assertTrue(result["isError"], result)
                self.assertIn(reason, result["content"][0]["text"])
                self.assertEqual(self.files(), before)
                self.assertFalse((self.job / "archive.json").exists())

    def test_confirmation_recomputes_the_list_under_the_job_lock(self):
        self.prepare_job()
        preview = self.preview()
        # Runner logs are allowed, but the version digest must cover their current bytes and identity.
        checks = self.out / "candidate" / "checks.json"
        checks.write_text("new output")
        before = self.files()
        result = self.rpc(revision=self.release, confirmed=True,
                          cleanup_manifest_sha256=preview["cleanup_manifest_sha256"])
        self.assertTrue(result["isError"])
        self.assertIn("摘要不一致", result["content"][0]["text"])
        self.assertEqual(self.files(), before)
        self.assertFalse((self.job / "archive.json").exists())

    def test_matching_manifest_archives_only_planned_files_and_supports_lookup(self):
        self.prepare_job()
        preview = self.preview()
        approval = {"revision":self.release, "confirmed":True, "release_tag":"local-release",
                    "cleanup_manifest_sha256":preview["cleanup_manifest_sha256"]}
        before = self.files()
        response = self.rpc(**approval)
        self.assertFalse(response.get("isError"), response)
        deleted = before.keys() - self.files().keys()
        self.assertEqual(deleted, {str(Path(root["root"]) / name) for root in preview["cleanup_roots"]
                                  for name in root["files"]})
        self.assertEqual(sum(len(before[name]) for name in deleted), preview["byte_count"])
        self.assertEqual((self.job / "personal-note.txt").read_text(), "Keep this.")
        status = server.status(self.run_id)
        self.assertEqual((status["state"],status["version"],status["release_commit"],status["writeback"]),
                         ("archived",3,self.release,"applied"))
        self.assertEqual(status["writeback_target"], {"kind":"copy","path":str(self.copy)})
        self.assertFalse(self.rpc(**approval).get("isError"))
        self.assertTrue(self.rpc(**{**approval, "cleanup_manifest_sha256":"0"*64})["isError"])

    def test_deletion_details_resolve_to_disappeared_files_in_every_version(self):
        for version in (3, 4):
            with self.subTest(version=version):
                self.prepare_job(version)
                preview = self.preview()
                before = self.files()
                response = self.rpc(revision=self.release, confirmed=True,
                                    cleanup_manifest_sha256=preview["cleanup_manifest_sha256"])
                self.assertFalse(response.get("isError"), response)
                result = json.loads(response["content"][0]["text"])
                after = self.files()
                disappeared = {Path(path): len(before[path]) for path in before.keys() - after.keys()}
                self.assertIn(self.out / "candidate" / "cases.json", disappeared)
                self.assertEqual({path for path in disappeared if path.parent == self.receipts},
                                 {self.receipts / "applied.json", self.receipts / "applying.json"})
                note = str(self.job / "personal-note.txt")
                self.assertEqual(after[note], before[note])

                self.assertEqual(set(result["deleted"]), {"job", "writebacks"})
                for label, expected_root in (("job", self.job), ("writebacks", self.receipts)):
                    detail = result["deleted"][label]
                    root = Path(detail["root"])
                    self.assertEqual(root, expected_root)
                    paths = set()
                    for name in detail["relative_paths"]:
                        relative = Path(name)
                        self.assertFalse(relative.is_absolute())
                        full_path = root / relative
                        self.assertTrue(full_path.resolve().is_relative_to(root))
                        paths.add(full_path)
                    expected = {path for path in disappeared if path.is_relative_to(root)}
                    self.assertEqual(paths, expected)
                    self.assertEqual(detail["file_count"], len(detail["relative_paths"]))
                    self.assertEqual(detail["file_count"], len(expected))
                    self.assertEqual(detail["byte_count"], sum(disappeared[path] for path in expected))
                self.assertEqual(result["file_count"], len(disappeared))
                self.assertEqual(result["byte_count"], sum(disappeared.values()))
