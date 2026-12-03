"""Verify that attachment parsing cannot turn role-private material into public inputs."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import manage
import workflow
from common import WorkflowError
from rooms import Rooms


class PrivateInputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo, self.inputs = self.root / "repo", self.root / "inputs"
        self.repo.mkdir()
        self.inputs.mkdir()
        self.private = self.inputs / "qa-handbook"
        self.private.mkdir()
        self.private_note = self.private / "tester.md"
        self.private_note.write_text("# Personal testing plan\nInternal testing detail across\nseveral requirement-sized lines.\n")
        self.config = {"workspace": str(self.repo), "input_root": str(self.inputs), "private_root": str(self.private)}
        (self.inputs / "feature.md").write_text("The public feature remains readable.\n")

    def assert_denied_before_read(self, config, attachment):
        with patch("intake.read_requirement") as reader:
            with self.assertRaises(WorkflowError):
                workflow.sources_for(config, "feature", [str(attachment)])
            reader.assert_not_called()

    def test_rejects_multiline_private_attachment_by_physical_location(self):
        for name in (self.private_note, "qa-handbook/tester.md"):
            with self.subTest(name=name):
                self.assert_denied_before_read(self.config, name)
        self.assertEqual(workflow.sources_for(self.config, "", ["feature.md"])[0]["segments"][0]["text"],
                         "The public feature remains readable.")

    def test_shared_root_set_to_private_or_child_is_invalid(self):
        nested = self.private / "manuals"
        nested.mkdir()
        (nested / "any.md").write_text("Confidential coaching notes")
        for root, file in [(self.private, "tester.md"), (nested, "any.md")]:
            with self.subTest(root=root):
                self.assert_denied_before_read({**self.config, "input_root": str(root)}, file)
        self.assert_denied_before_read({**self.config, "workspace": str(nested)}, "any.md")
        with self.assertRaisesRegex(WorkflowError, "独立"):
            Rooms(nested, {}, self.private)

    def test_reserved_private_root_is_blocked_without_custom_private_root(self):
        reserved = self.inputs / "private-roles"
        reserved.mkdir()
        (reserved / "tester.md").write_text(self.private_note.read_text())
        self.assert_denied_before_read({"workspace": str(self.repo), "input_root": str(reserved)}, "tester.md")
        self.assert_denied_before_read({"workspace": str(self.repo), "input_root": str(self.inputs)},
                                      "private-roles/tester.md")

    def test_symlink_and_hardlink_aliases_do_not_reach_the_parser(self):
        (self.inputs / "linked.md").symlink_to(self.private_note)
        (self.inputs / "bundle").symlink_to(self.private, target_is_directory=True)
        os.link(self.private_note, self.inputs / "copy.md")
        for name in ["linked.md", "bundle/tester.md", "copy.md"]:
            with self.subTest(name=name):
                self.assert_denied_before_read(self.config, name)

    def test_case_aliases_of_custom_private_directory_are_blocked_on_case_insensitive_filesystems(self):
        alias = self.inputs / self.private.name.upper()
        if not alias.exists() or not alias.samefile(self.private):
            self.skipTest("Case-alias branch needs a case-insensitive filesystem")
        self.assert_denied_before_read(self.config, alias / self.private_note.name)
        parent_alias = self.inputs.parent / self.inputs.name.upper()
        with self.assertRaisesRegex(WorkflowError, "独立"):
            Rooms(parent_alias, {}, self.private)

    def test_registration_rejects_private_inputs_and_rules_before_model_lookup(self):
        fake_package = self.root / "package"
        fake_package.mkdir()
        # Setup might be symlinked to a separately managed role directory with an arbitrary name.
        (fake_package / "private-roles").symlink_to(self.private, target_is_directory=True)
        with patch.object(manage, "HERE", fake_package), patch.object(manage.server, "state_dir", return_value=self.root / "state"), \
             patch.object(manage.server, "list_models") as models:
            for kwargs in ({"input_root": self.private}, {"input_root": self.inputs, "standards": self.private_note},
                           {"input_root": self.inputs, "policy": self.private_note}):
                with self.subTest(kwargs=kwargs), self.assertRaisesRegex(ValueError, "私有"):
                    manage.init(workspace=self.repo, **kwargs)
            models.assert_not_called()
        self.assertFalse((self.root / "state").exists())

    def test_custom_workspace_defaults_to_its_own_inputs_and_registers_four_private_notes(self):
        for role in manage.server.ROLES:
            (self.private / (role + ".md")).write_text(f"{role} private notes\nwith a separate line of instructions.")
        state = self.root / "state"
        with patch.object(manage.server, "state_dir", return_value=state), \
             patch.object(manage.server, "list_models", return_value={}), \
             patch.object(manage.server, "default_roles", return_value={}):
            manage.init(workspace=self.repo, private_root=self.private)
            config = manage.server.load_config()
        self.assertEqual(config["input_root"], str(self.repo))
        self.assertEqual(config["private_root"], str(self.private))
        self.assertEqual(Rooms(self.repo, {}, config["private_root"]).read_note("tester", "tester")["text"],
                         (self.private / "tester.md").read_text())
        self.assert_denied_before_read({**config, "input_root": str(self.inputs)}, "qa-handbook/tester.md")

    def test_missing_custom_note_stops_registration_before_model_lookup(self):
        with patch.object(manage.server, "state_dir", return_value=self.root / "state"), \
             patch.object(manage.server, "list_models") as models, self.assertRaisesRegex(ValueError, "四份"):
            manage.init(workspace=self.repo, private_root=self.private)
        models.assert_not_called()

    def test_no_arguments_keep_bundled_sample_inputs(self):
        with patch.object(manage.server, "state_dir", return_value=self.root / "state"), \
             patch.object(manage.server, "list_models", return_value={}), \
             patch.object(manage.server, "default_roles", return_value={}):
            manage.init()
            config = manage.server.load_config()
        self.assertEqual(config["input_root"], str(manage.HERE / "sample-inputs"))
        self.assertNotIn("private_root", config)


if __name__ == "__main__":
    unittest.main()
