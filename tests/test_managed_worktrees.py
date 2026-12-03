"""Exercise worktree ownership, Git state and release archival in disposable repos."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

from test_archive import ArchiveFixture, HERE
import test_workflow_rules
from common import git, read, save
import managed_worktrees
import server


class ManagedWorktreeTests(ArchiveFixture):
    def setUp(self):
        flow = test_workflow_rules.RulesTests()
        flow.setUp()
        self.register(flow, "0 显示今天")
        git(self.repo, "init", "-q", "--template=")
        (self.repo / ".gitignore").write_text("*.local-cache\n")
        self.base = self.commit("base")
        self.worker = self.running(self.job)

    def running(self, job):
        save(job / "status.json", {"state": "running", "run_id": job.name})
        handle = (job / "active.lock").open("a")
        self.addCleanup(handle.close)
        fcntl.flock(handle, fcntl.LOCK_EX)
        return handle

    def create(self, key, run_id=None):
        return Path(server.create_worktree(run_id or self.run_id, key)["path"])

    def release(self):
        self.flow.run_product()
        self.finish(read(self.out / "report.json"))
        self.worker.close()
        return super().release()

    def actions(self, result):
        return {row["key"]: row["action"] for row in result["worktrees"]}

    def interrupt_creation(self, key, marker_bytes):
        # Simulate losing the process after Git add created the linked checkout,
        # before the final ownership receipt replaced the durable create intent.
        store = managed_worktrees._store
        calls = []

        def fail_on_second_write(job, ledger):
            calls.append(key)
            if len(calls) == 2:
                raise OSError("simulated interruption")
            store(job, ledger)

        with patch.object(managed_worktrees, "_store", side_effect=fail_on_second_write):
            with self.assertRaises(OSError):
                self.create(key)
        self.assertEqual(len(calls), 2)
        tree = self.state / "worktrees" / self.run_id / key
        admin = Path(git(tree, "rev-parse", "--absolute-git-dir").stdout.decode().strip())
        marker = admin / managed_worktrees.MARKER
        token = marker.read_bytes()
        self.assertEqual(token, (admin / "locked").read_bytes().rstrip(b"\n"))
        marker.write_bytes(token[:marker_bytes])

    def test_interrupted_creation_resumes_with_the_original_git_registration(self):
        self.interrupt_creation("dev", marker_bytes=7)
        listing = git(self.repo, "worktree", "list", "--porcelain").stdout
        self.assertEqual(listing.count(b"worktree "), 2)
        self.assertIn(b"locked ", listing)
        tree = self.create("dev")
        self.assertNotIn(b"locked ", git(self.repo, "worktree", "list", "--porcelain").stdout)
        self.assertEqual(git(tree, "rev-parse", "HEAD").stdout.decode().strip(), self.base)
        self.assertEqual(self.actions(self.archive(self.release(), True)), {"dev": "removed"})
        self.assertFalse(tree.exists())

    def test_archive_finishes_an_interrupted_creation_without_unlocking_personal_trees(self):
        self.interrupt_creation("dev", marker_bytes=0)
        manual = self.flow.root / "manual"
        git(self.repo, "worktree", "add", "--detach", "--lock", "--reason", "personal",
            str(manual), self.base)
        release = self.release()
        preview = self.archive(release)
        self.assertEqual(self.actions(preview), {"dev": "remove"})
        owned = Path(preview["worktrees"][0]["path"])
        self.assertTrue(owned.exists())
        self.assertEqual(self.archive(release, True)["state"], "archived")
        self.assertFalse(owned.exists())
        listing = git(self.repo, "worktree", "list", "--porcelain").stdout.decode()
        self.assertIn(f"worktree {manual}\n", listing)
        self.assertIn("locked personal", listing)

    def test_cli_and_mcp_share_a_single_creation_and_cannot_adopt_a_path(self):
        def cli():
            result = subprocess.run(
                [sys.executable, str(HERE / "manage.py"), "worktree", self.run_id, "--key", "developer"],
                capture_output=True, text=True, check=True, timeout=15,
            )
            return json.loads(result.stdout)

        def mcp():
            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "create_worktree", "arguments":
                                  {"run_id": self.run_id, "key": "developer"}}}
            result = subprocess.run(
                [sys.executable, "-I", str(HERE / "server.py")], input=json.dumps(request) + "\n",
                capture_output=True, text=True, check=True, timeout=15,
            )
            reply = json.loads(result.stdout)["result"]
            self.assertFalse(reply.get("isError"), reply)
            return json.loads(reply["content"][0]["text"])

        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(lambda fn: fn(), [cli, mcp]))
        first, second = (Path(row["path"]) for row in responses)
        self.assertEqual(first, second)
        self.assertEqual(git(first, "rev-parse", "HEAD").stdout.decode().strip(), self.base)
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain").stdout.count(b"worktree "), 2)
        self.assertTrue((self.job / "worktrees.json").is_file())
        for key in ("../manual", str(self.repo), ""):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.create(key)
        self.assertEqual(self.create("developer"), first)

    def test_mixed_archive_rechecks_changes_and_keeps_manual_and_other_jobs(self):
        dev = self.create("dev")
        tester = self.create("test")
        other_job = self.job.parent / str(uuid.uuid4())
        save(other_job / "request.json", {"title": "different request", "files": [], "config": self.flow.config})
        self.running(other_job)
        other = self.create("dev", other_job.name)
        personal = self.flow.root / "my-checkout"
        git(self.repo, "worktree", "add", "--detach", str(personal), self.base)
        release = self.release()
        before = git(self.repo, "worktree", "list", "--porcelain").stdout
        preview = self.archive(release)
        self.assertEqual(self.actions(preview), {"dev": "remove", "test": "remove"})
        self.assertEqual({Path(row["path"]) for row in preview["worktrees"]}, {dev, tester})
        self.assertEqual(git(self.repo, "worktree", "list", "--porcelain").stdout, before)
        pending_file = tester / "notes.txt"
        pending_file.write_text("changes since preview")
        partial = self.archive(release, True)
        self.assertEqual(partial["state"], "archiving")
        self.assertEqual(self.actions(partial), {"dev": "removed", "test": "keep"})
        self.assertFalse(dev.exists())
        self.assertEqual(pending_file.read_text(), "changes since preview")
        self.assertEqual(server.status(self.run_id)["state"], "archiving")
        self.assertTrue((self.job / "worktrees.json").is_file())
        self.assertTrue((self.out / "change.patch").is_file())
        with self.assertRaises(ValueError):
            self.create("late")
        with self.assertRaises(ValueError):
            self.archive(self.base, True)
        for path in (other, personal):
            self.assertTrue((path / ".git").is_file())
        pending_file.unlink()
        self.assertEqual(self.archive(release, True)["state"], "archived")
        self.assertFalse(tester.exists())
        self.assertEqual([p.name for p in self.job.iterdir()], ["archive.json"])
        listing = git(self.repo, "worktree", "list", "--porcelain").stdout.decode()
        self.assertIn(f"worktree {personal}\n", listing)
        self.assertIn(f"worktree {other}\n", listing)
        self.assertEqual(server.status(self.run_id)["release_commit"], release)
        self.assertNotIn(str(other), (self.job / "archive.json").read_text())
        with self.assertRaises(ValueError):
            self.create("archived")

    def test_nonempty_and_locked_trees_are_preserved_even_when_status_hides_a_file(self):
        tracked = "src/dispatch/labels.py"
        trees = {key: self.create(key) for key in ("staged", "unstaged", "ignored", "masked", "locked", "nested")}
        for key in ("staged", "unstaged", "masked"):
            if key == "masked":
                git(trees[key], "update-index", "--assume-unchanged", tracked)
            (trees[key] / tracked).write_text(key)
            if key == "staged":
                git(trees[key], "add", "--", tracked)
        (trees["ignored"] / "output.local-cache").write_text("ignored but valuable")
        git(self.repo, "worktree", "lock", "--reason", "reserved for investigation", str(trees["locked"]))
        nested = trees["nested"] / "src" / "dispatch"
        git(nested, "init", "-q", "--template=")
        self.assertEqual(git(trees["nested"], "status", "--porcelain").stdout, b"")
        release = self.release()
        self.assertEqual(self.actions(self.archive(release)), dict.fromkeys(trees, "keep"))
        partial = self.archive(release, True)
        self.assertEqual(partial["state"], "archiving")
        self.assertEqual(self.actions(partial), dict.fromkeys(trees, "keep"))
        for key in ("staged", "unstaged", "masked"):
            self.assertEqual((trees[key] / tracked).read_text(), key)
        self.assertEqual((trees["ignored"] / "output.local-cache").read_text(), "ignored but valuable")
        self.assertIn(b"locked reserved for investigation", git(self.repo, "worktree", "list", "--porcelain").stdout)
        self.assertTrue((nested / ".git" / "HEAD").is_file())

    def test_second_job_reusing_git_admin_name_after_partial_cleanup_is_preserved(self):
        first = self.create("dev")
        original_admin = git(first, "rev-parse", "--absolute-git-dir").stdout.strip()
        dirty = self.create("review")
        unfinished = dirty / "notes.txt"
        unfinished.write_text("work in progress")
        release = self.release()
        self.assertEqual(self.actions(self.archive(release, True)), {"dev": "removed", "review": "keep"})
        self.assertFalse(first.exists())
        other_job = self.job.parent / str(uuid.uuid4())
        save(other_job / "request.json", {"title": "another request", "files": [], "config": self.flow.config})
        self.running(other_job)
        second = self.create("dev", other_job.name)
        self.assertNotEqual(first, second)
        self.assertEqual(git(second, "rev-parse", "--absolute-git-dir").stdout.strip(), original_admin)
        unfinished.unlink()
        confirmed = self.archive(release, True)
        self.assertEqual(confirmed["state"], "archived")
        self.assertEqual(self.actions(confirmed), {"dev": "absent", "review": "removed"})
        self.assertTrue((second / ".git").is_file())
        self.assertEqual(self.create("dev", other_job.name), second)

    def test_removed_then_recreated_checkout_is_never_adopted(self):
        original = self.create("dev")
        git(self.repo, "worktree", "remove", str(original))
        git(self.repo, "worktree", "add", "--detach", str(original), self.base)
        with self.assertRaises(ValueError):
            self.create("dev")
        release = self.release()
        self.assertEqual(self.actions(self.archive(release)), {"dev": "keep"})
        self.assertEqual(self.archive(release, True)["state"], "archiving")
        self.assertTrue((original / ".git").is_file())
        git(self.repo, "worktree", "remove", str(original))
        self.assertEqual(self.archive(release, True)["state"], "archived")

    def test_only_copy_of_detached_checkpoint_is_kept_until_pinned(self):
        dev = self.create("dev")
        (dev / "checkpoint.txt").write_text("completed subtask")
        git(dev, "add", "checkpoint.txt")
        git(dev, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "subtask checkpoint")
        checkpoint = git(dev, "rev-parse", "HEAD").stdout.decode().strip()
        self.assertEqual(git(dev, "status", "--porcelain").stdout, b"")
        release = self.release()
        self.assertEqual(self.actions(self.archive(release)), {"dev": "keep"})
        self.assertEqual(self.archive(release, True)["state"], "archiving")
        self.assertTrue((dev / "checkpoint.txt").is_file())
        git(self.repo, "branch", "saved-subtask", checkpoint)
        self.assertEqual(self.archive(release, True)["state"], "archived")
        self.assertFalse(dev.exists())
        self.assertEqual(git(self.repo, "show", "saved-subtask:checkpoint.txt").stdout, b"completed subtask")

    def test_resume_after_external_removal_before_artifact_cleanup(self):
        dev = self.create("dev")
        release = self.release()
        with patch("archive_job._remove_entry", side_effect=OSError("simulated interruption")):
            with self.assertRaises((ValueError, OSError)):
                self.archive(release, True)
        self.assertEqual(server.status(self.run_id)["state"], "archiving")
        self.assertFalse(dev.exists())
        self.assertEqual(self.archive(release, True)["state"], "archived")


if __name__ == "__main__":
    unittest.main()
