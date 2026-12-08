import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from common import project_binding
import manage
from writeback_target import copy_binding, resolve_target


class WritebackTargetTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.state = self.root / "state"
        self.src = self.root / "original"
        self.copy = self.root / "copy"
        self.src.mkdir()
        subprocess.run(["git", "init", "-q", str(self.src)], check=True)
        subprocess.run(["git", "-C", str(self.src), "-c", "user.name=Test", "-c", "user.email=t@example.org",
                        "commit", "-qm", "baseline", "--allow-empty"], check=True)
        subprocess.run(["git", "clone", "-q", "--no-local", str(self.src), str(self.copy)], check=True)
        self.config = {"workspace": str(self.src), "input_root": str(self.src), "require_red": False}

    def test_register_once_without_changing_historical_project_binding(self):
        self.state.mkdir()
        record = self.state / "config.json"
        record.write_text(json.dumps({**self.config, "roles": {}}))
        with patch.dict("os.environ", POLYFLOW_STATE=str(self.state)):
            manage.init(self.src, writeback_copy=self.copy)
            manage.init(self.src)
            other = self.root / "another"
            subprocess.run(["git", "clone", "-q", "--no-local", str(self.src), str(other)], check=True)
            with self.assertRaisesRegex(ValueError, "已登记"):
                manage.init(self.src, writeback_copy=other)
        registered = json.loads(record.read_text())
        self.assertEqual(project_binding(registered), self.config)
        job = self.state / "jobs" / "example"
        location, receipts, kind = resolve_target(self.state, registered, job, 3)
        self.assertEqual((location, kind), (self.copy, "copy"))
        self.assertFalse(receipts.exists())
        self.assertTrue(receipts.is_relative_to(self.state / "writebacks"))
        self.copy.rename(self.root / "previous")
        other.rename(self.copy)
        with self.assertRaisesRegex(ValueError, "被替换"):
            resolve_target(self.state, registered, job, 3)

    def test_original_and_linked_checkout_cannot_be_registered_as_copies(self):
        with self.assertRaises(ValueError):
            copy_binding(self.src, self.state, self.config)
        linked = self.root / "linked"
        subprocess.run(["git", "-C", str(self.src), "worktree", "add", "-q", "--detach", str(linked)],
                       check=True)
        with self.assertRaisesRegex(ValueError, "独立"):
            copy_binding(linked, self.state, self.config)
