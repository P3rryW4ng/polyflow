"""Read restored revision records through the normal public status entry point."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from common import canonical, save, sha
import server


class VersionHandoffTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state = Path(temp.name).resolve()
        env = patch.dict(os.environ, POLYFLOW_STATE=str(state))
        env.start()
        self.addCleanup(env.stop)
        self.run_id = str(uuid.uuid4())
        self.job = state/"jobs"/self.run_id
        self.config = {"workspace": str(state/"repo"), "input_root": str(state/"inputs")}
        self.workspace_id = sha(self.config["workspace"].encode())
        save(state/"config.json", self.config)
        save(self.job/"request.json", {"title": "original", "config": self.config})
        save(self.job/"status.json", {"run_id": self.run_id, "state": "finished", "result": {"status": "blocked"}})
        first = {"workspace_id": self.workspace_id, "status": "passed", "base_commit": "0"*40,
                 "candidate_commit": "1"*40, "evidence_id": "1"*64}
        second = {**first, "version": 2, "candidate_commit": "2"*40, "evidence_id": "2"*64}
        save(self.job/"artifacts/report.json", first)
        save(self.job/"revision-v2/artifacts/report.json", second)
        save(self.job/"revision-v2/request.json",
             {"base_commit": first["base_commit"], "v1_commit": first["candidate_commit"],
              "v1_evidence_id": first["evidence_id"]})
        self.latest = self.job/"revision-v3"
        self.registration = {"requirement": "increment", "base_commit": second["base_commit"], "parent_version": 2,
                             "parent_commit": second["candidate_commit"], "parent_evidence_id": second["evidence_id"]}
        save(self.latest/"request.json", self.registration)
        save(self.latest/"status.json", {"state": "running", "phase": "developer"})

    def test_latest_is_selected_even_before_acceptance(self):
        status = server.status(self.run_id)
        self.assertEqual((status["version"], status["state"], status["phase"]), (3, "running", "developer"))
        self.assertNotIn("verification", status)
        self.assertNotIn("delivery", status)
        self.assertEqual(server.get_usage(self.run_id)["version"], 3)

    def publish_current_revision(self):
        commit = "3"*40
        out = self.latest/"artifacts"
        out.mkdir()
        (out/"change.patch").write_bytes(b"test patch")
        patch_digest = sha((out/"change.patch").read_bytes())
        counts = {"status": "passed", "executed": 3, "errors": 0, "failures": 0, "skipped": 1,
                  "tested_commit": commit}
        evidence = {"change_id": "revision", "gate": True, "candidate_commit": commit, "tests": [], "patch_sha256": patch_digest,
                    "baseline": {}, "candidate": counts, "targeted": {**counts, "executed": 1, "skipped": 0}}
        evidence_id = sha(canonical(evidence))
        review = {"approved": True, "standards_met": True, "evidence_id": evidence_id,
                  "commit": commit, "change_id": "revision"}
        for name, document in {"evidence": evidence, "review": review, "sources": [], "project": {},
                               "contract": {"bindings": [], "summary": "increment", "acceptance": []}}.items():
            save(out/(name+".json"), document)
        report = {"status": "passed", "profile": "polyflow-native-unittest", "evidence_passed": True,
                  "review_passed": True, "version": 3, "workspace_id": self.workspace_id, "base_commit": "0"*40,
                  "candidate_commit": commit, "evidence_id": evidence_id, "change_id": "revision",
                  "patch_sha256": patch_digest, "artifact_sha256": {p.name: sha(p.read_bytes()) for p in out.iterdir()}}
        save(out/"report.json", report)
        save(self.latest/"status.json", {"state": "finished", "phase": "complete",
                                        "candidate_commit": commit, "result": report})
        return commit, counts, report

    def test_accepted_revision_uses_its_own_report_and_artifacts(self):
        commit, counts, report = self.publish_current_revision()
        result = server.status(self.run_id)
        self.assertEqual(result["version"], 3)
        self.assertEqual(result["candidate_commit"], commit)
        self.assertEqual(result["verification"]["tests"]["candidate"], counts)
        self.assertEqual(result["verification"]["review"], {"approved": True, "commit": commit})
        self.assertEqual(result["writeback"], "not_applied")
        save(self.latest/"artifacts/report.json", {**report, "version": 2})
        with self.assertRaisesRegex(ValueError, "候选提交"):
            server.status(self.run_id)

    def test_old_review_is_visible_but_cannot_authorize_current_revision(self):
        commit, _, report = self.publish_current_revision()
        out = self.latest / "artifacts"
        review = server.read_json(out / "review.json")
        old_commit = self.registration["parent_commit"]
        save(out / "review.json", {**review, "commit": old_commit})
        report["artifact_sha256"]["review.json"] = sha((out / "review.json").read_bytes())
        save(out / "report.json", report)
        current = server.read_json(self.latest / "status.json")
        save(self.latest / "status.json", {**current, "result": report})

        status = server.status(self.run_id)
        handoff = status["handoff"]
        self.assertEqual((handoff["phase"], handoff["candidate_commit"], handoff["review_commit"]),
                         ("needs_revalidation", commit, old_commit))
        self.assertNotIn("delivery", status)
        with patch("apply_change.apply_job") as engine:
            with self.assertRaisesRegex(ValueError, "当前候选待重新验收"):
                server.preview_change(self.run_id)
            with self.assertRaisesRegex(ValueError, "当前候选待重新验收"):
                server.apply_change(self.run_id, True)
            engine.assert_not_called()

    def test_conflicting_registration_or_project_rejects_the_query(self):
        save(self.latest/"request.json", {**self.registration, "parent_commit": "1"*40})
        with self.assertRaisesRegex(ValueError, "上一版本"):
            server.status(self.run_id)
        save(self.latest/"request.json", self.registration)
        save(self.job/"request.json", {"config": {**self.config, "workspace": "/another/project"}})
        with self.assertRaisesRegex(ValueError, "项目配置"):
            server.status(self.run_id)

    def test_old_apply_and_archive_never_use_the_previous_delivery(self):
        with patch("apply_change.apply_job") as apply, patch("archive_job.archive") as archive:
            with self.assertRaisesRegex(ValueError, "当前版本"):
                server.apply_change(self.run_id, True)
            for confirm in (False, True):
                with self.assertRaisesRegex(ValueError, "版本工单"):
                    server.archive_job(self.run_id, "1"*40, confirmed=confirm)
            apply.assert_not_called()
            archive.assert_not_called()

    def test_preview_and_confirmation_use_only_the_latest_approval(self):
        commit, _, report = self.publish_current_revision()
        binding = {"candidate_commit": commit, "evidence_id": report["evidence_id"], "review_commit": commit}
        stale = {key: self.registration["parent_evidence_id" if key=="evidence_id" else "parent_commit"]
                 for key in binding}
        with patch("apply_change.apply_job", return_value={"status":"preview","files":["app.py"]}) as engine:
            preview = server.preview_change(self.run_id)
            self.assertEqual({key:preview[key] for key in binding}, binding)
            self.assertEqual(preview["files"], ["app.py"])
            self.assertEqual(preview["writeback_target"], {"kind":"workspace","path":self.config["workspace"]})
            engine.assert_called_once_with(self.config,self.latest/"artifacts",preview=True)
            engine.reset_mock()
            for wrong in ({}, stale, *({**binding, key:stale[key]} for key in binding)):
                with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "当前 V3"):
                    server.apply_change(self.run_id, True, **wrong)
            with self.assertRaisesRegex(ValueError, "明确确认"):
                server.apply_change(self.run_id, False, **binding)
            engine.assert_not_called()
            engine.return_value = {"status":"applied","files":["app.py"]}
            result = server.apply_change(self.run_id, True, **binding)
            engine.assert_called_once_with(self.config, self.latest/"artifacts")
            self.assertEqual(result["status"], "applied")

    def test_copy_status_and_confirmation_use_separate_receipts(self):
        commit, _, report = self.publish_current_revision()
        copy = self.job.parent.parent / "copy"
        receipts = self.job.parent.parent / "copy-receipts"
        original = self.latest / "artifacts"
        save(original/"applied.json", {"patch_sha256":report["patch_sha256"]})
        with patch("writeback_target.resolve_target", return_value=(copy, receipts, "copy")):
            self.assertEqual(server.status(self.run_id)["writeback"], "not_applied")
            with patch("apply_change.apply_job", return_value={"status":"applied"}) as engine:
                result = server.apply_change(self.run_id, True, commit, report["evidence_id"], commit)
                engine.assert_called_once_with(self.config, original, target_workspace=copy, receipts=receipts)
            self.assertEqual(result["writeback_target"], {"kind":"copy","path":str(copy)})
            save(receipts/"applied.json", {"patch_sha256":report["patch_sha256"]})
            self.assertEqual(server.status(self.run_id)["writeback"], "applied")
