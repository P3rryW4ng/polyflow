"""Exercise automatic routing through real snapshots. Stop the model at clarification."""
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive_job
from common import HERE, ROLES, canonical, git, project_binding, save, sha
import server


GALLERY = HERE / "examples/task-graph/gallery"


class DocumentRoutingTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.state = root / "project", root / "state"
        self.repo.mkdir()
        (self.repo / "request.md").write_text("修改退款规则。")
        self.config = dict(workspace=str(self.repo), input_root=str(self.repo),
                           roles={role: dict(backend="codex", model="fixture") for role in ROLES})
        save(self.state / "config.json", self.config)
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(self.state)))
        self.launch = self.enterContext(patch.object(server, "_launch_worker",
            side_effect=lambda job, *_: server.work(job.name)))
        question = dict(summary="确认渠道", acceptance=[], bindings=[], terms=[], questions=["包含窗口渠道吗？"])
        self.model = self.enterContext(patch("providers.call_role", return_value=(question, {})))

    def start(self, mode=server.AUTO_DOCUMENT):
        return server.start_job(files=["request.md"], request_id="same", workflow=mode)

    def node(self):
        save(self.repo / "package.json", {"scripts": {"test": "node --test"}})
        (self.repo / "app.js").write_text("module.exports = 1")
        (self.repo / "test").mkdir()
        (self.repo / "test/app.js").write_text("const test = require('node:test')")

    def track_fixture(self):
        git(self.repo, "init", "-q", "--template=")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "sample")

    def test_node_test_stays_ordinary_and_replay_ignores_a_later_manifest(self):
        self.node()
        before = {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()}
        first = self.start()
        self.assertEqual((first["workflow"], first["result"]["profile"]), ("feature", "node-test"))
        self.assertEqual(first["result"]["status"], "needs_clarification")
        self.assertEqual(before, {p: p.read_bytes() for p in self.repo.rglob("*") if p.is_file()})
        (self.repo / "package.json").write_text("invalid")
        self.assertEqual(self.start()["run_id"], first["run_id"])
        for other in ("feature", "impact-preview"):
            with self.assertRaisesRegex(ValueError, "request_id"):
                self.start(other)
        self.launch.assert_called_once()
        self.model.assert_called_once()

    def test_git_python_ignores_untracked_vitest_manifest(self):
        shutil.copytree(HERE / "sample-project", self.repo, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".git", "__pycache__"))
        self.track_fixture()
        shutil.copyfile(GALLERY / "package.json", self.repo / "package.json")
        first = self.start()
        self.assertEqual((first["workflow"], first["result"]["profile"]), ("feature", "python-unittest"))
        self.assertEqual(first["result"]["status"], "needs_clarification")

    def test_tracked_vitest_uses_preview_and_archived_retry_keeps_the_same_route(self):
        shutil.copytree(GALLERY, self.repo, dirs_exist_ok=True)
        self.track_fixture()
        result = self.start()
        self.assertEqual(result["workflow"], "impact-preview")
        self.assertEqual(result["result"]["profile"], "typescript-vitest")
        self.assertEqual(result["result"]["status"], "needs_clarification")
        # Simulate the retained archive index without releasing or archiving the project.
        run_id = result["run_id"]
        digest = archive_job.request_fingerprint("", ["request.md"], self.config,
                                                 workflow="impact-preview", automatic=True)
        save(server.job_dir(run_id) / archive_job.INDEX,
             dict(run_id=run_id, phase="archived", release_commit="a"*40, request_sha256=digest,
                  binding_sha256=sha(canonical(project_binding(self.config))),
                  workspace_id=sha(str(self.repo).encode()), workflow="impact-preview", file_count=1, byte_count=1))
        with patch.object(server, "_document_workflow", side_effect=AssertionError("unexpected rescan")):
            self.assertEqual(self.start()["state"], "archived")
            with self.assertRaisesRegex(ValueError, "request_id"):
                self.start("impact-preview")
        self.launch.assert_called_once()

    def test_adapter_drift_cannot_bypass_a_vitest_plan(self):
        self.node()

        def change_before_worker(job, *_):
            shutil.copytree(GALLERY, self.repo, dirs_exist_ok=True)
            server.work(job.name)

        self.launch.side_effect = change_before_worker
        result = self.start()
        self.assertEqual(result["workflow"], "feature")
        self.assertEqual(result["result"]["status"], "blocked")
        self.assertIn("先预览", result["result"]["reason"])
        self.model.assert_not_called()
        self.assertEqual(self.start()["run_id"], result["run_id"])
        self.launch.assert_called_once()

    def test_plain_manifest_must_be_bounded_and_not_linked(self):
        path = self.repo / "package.json"
        path.write_text("{}" + " " * 160_000)
        with self.assertRaisesRegex(ValueError, "过大"):
            self.start()
        path.unlink()
        path.symlink_to(GALLERY / "package.json")
        with self.assertRaises(OSError):
            self.start()
        self.launch.assert_not_called()
