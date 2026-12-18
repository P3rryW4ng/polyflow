"""An upgrade changes new jobs only. Never copy a private body into public evidence."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from common import ROLES, WorkflowError, canonical
from role_notes import capture, rooms_for_job
from workflow import run_job, sources_for


class RoleNotesTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.v1 = self.make_notes("runtime-1/private-roles")
        self.v2 = self.make_notes("runtime-2/private-roles")
        self.config = {"workspace": str(self.repo), "input_root": str(self.root),
                       "roles": {role: {"backend":"codex","model":"fixture"} for role in ROLES}}

    def make_notes(self, name):
        folder = self.root / name
        folder.mkdir(parents=True)
        for role in ROLES:
            (folder / (role + ".md")).write_text(f"Instructions for {role} in {name}")
        return folder

    def test_upgrade_keeps_the_old_source_and_isolated_markers(self):
        with patch("role_notes.HERE", self.v1.parent):
            old_job = {**self.config, "role_notes": capture(self.config)}
        self.assertNotIn(b"Instructions for", canonical(old_job))
        with patch("role_notes.HERE", self.v2.parent):
            new_job = {**self.config, "role_notes": capture(self.config)}
            before = rooms_for_job(self.repo, old_job, scope="A")
            again = rooms_for_job(self.repo, old_job, scope="B")
            after = rooms_for_job(self.repo, new_job)
        for role in ROLES:
            self.assertIn("runtime-1", before.notes[role]["text"])
            self.assertIn("runtime-2", after.notes[role]["text"])
            self.assertEqual(before.notes[role]["text"], again.notes[role]["text"])
            self.assertNotEqual(before.notes[role]["marker"], again.notes[role]["marker"])
        with self.assertRaises(PermissionError):
            before.read_note("tester", "developer")

    def test_pinned_note_changed_missing_or_redirected_fails_before_any_provider(self):
        config = {**self.config, "private_root": str(self.v1)}
        config["role_notes"] = capture(config)
        developer = self.v1 / "developer.md"
        with patch("providers.call_role") as model:
            developer.write_text("This text changed during a pause.")
            with self.assertRaisesRegex(WorkflowError, "不一致"):
                rooms_for_job(self.repo, config)
            developer.unlink()
            with self.assertRaisesRegex(WorkflowError, "developer"):
                rooms_for_job(self.repo, config)
            self.v1.rename(self.v1.with_name("retired"))
            self.v1.symlink_to(self.v2, target_is_directory=True)
            with self.assertRaisesRegex(WorkflowError, "失效"):
                rooms_for_job(self.repo, config)
            model.assert_not_called()

    def test_frozen_custom_directory_cannot_be_used_as_shared_input(self):
        notes = self.make_notes("team-guides")
        frozen = capture({**self.config, "private_root": str(notes)})
        old_job = {**self.config, "role_notes": frozen}
        with patch("intake.read_requirement") as reader:
            with self.assertRaisesRegex(WorkflowError, "私有"):
                sources_for(old_job, "", ["team-guides/tester.md"])
            reader.assert_not_called()
        with self.assertRaisesRegex(WorkflowError, "私有"):
            capture({**self.config, "private_root": str(notes), "standards": str(notes / "tester.md")})

    def test_worker_refuses_edited_instructions_before_dispatch(self):
        config = {**self.config, "private_root": str(self.v1)}
        config["role_notes"] = capture(config)
        (self.v1 / "reviewer.md").write_text("Unexpected instructions from a later revision.")
        with patch("providers.call_role") as model:
            report = run_job(config, "A public requirement", [], self.root / "artifacts")
            self.assertEqual(report["status"], "blocked")
            self.assertIn("岗位说明", report["reason"])
            self.assertNotIn(b"Unexpected instructions", canonical(report))
            model.assert_not_called()

    def test_legacy_job_works_but_malformed_new_identity_cannot_downgrade(self):
        config = {**self.config, "private_root": str(self.v1)}
        self.assertIn("runtime-1", rooms_for_job(self.repo, config).notes["tester"]["text"])
        self.assertNotIn("role_notes", config)
        for bad in (None, {}, {"root":str(self.v1)}, {"root": str(self.v1), "sha256":{}}):
            with self.subTest(bad=bad), self.assertRaises(WorkflowError):
                rooms_for_job(self.repo, {**config, "role_notes":bad})
