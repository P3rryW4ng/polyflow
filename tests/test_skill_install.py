"""Exercise the standalone Skill against local versioned release assets."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import build_release


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "skills/polyflow/scripts/polyflow.py"


class SkillInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.installation = self.root / "installed"
        self.project = self.root / "ordinary-project"
        self.project.mkdir()
        (self.project / "original").write_text("keep")
        self.source = self.root / "source"
        self.source.mkdir()
        # Keep the installer, control plane and CLI real. Avoid querying model backends.
        for filename in build_release.KIT_FILES:
            destination = self.source / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / filename, destination)
        (self.source / "providers.py").write_text(
            "def list_providers():\n"
            "    return {'codex': {'installed': True, 'catalog_status': 'ok',\n"
            "        'isolation_status': 'checked_on_call', 'isolated_auth_status': 'signed_in',\n"
            "        'models': [{'id': 'fixture', 'kind': 'model', 'default': True}]}}\n"
        )
        self.env = {**os.environ, "CODEX_THREAD_ID": str(uuid4()), "POLYFLOW_SKILL_HOME": str(self.installation)}

    def publish(self, version):
        release = self.root / version
        with patch.object(build_release, "PROJECT", self.source):
            manifest, archive = build_release.build(version, release)
        self.env["POLYFLOW_RELEASE_DIR"] = str(release)
        return json.loads(manifest.read_text())["sha256"], archive

    def call(self, *args, ok=True, env=None):
        process = subprocess.run([sys.executable, "-I", str(HELPER), *map(str, args)],
                                 env=self.env if env is None else env, text=True, capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 0 if ok else 1, process.stderr or process.stdout)
        return json.loads(process.stdout)

    def test_install_same_version_update_and_corrupt_update_keep_project_and_chat(self):
        original_digest, first = self.publish("0.1.0")
        preview = self.call("check", "--workspace", self.project)
        self.assertEqual((preview["action"], preview["current_version"], preview["source"]), ("install", None, str(first)))
        self.assertFalse(self.call("status")["enabled"])
        self.assertFalse(self.installation.exists())
        self.call("start", "--request-id", str(uuid4()), "--title", "rejected", ok=False)
        rejected = self.call("activate", "--sha256", "0"*64, "--workspace", self.project, ok=False)
        self.assertIn("清单已变化", rejected["error"])
        self.assertFalse((self.installation / "current.json").exists())
        opened = self.call("activate", "--sha256", original_digest, "--workspace", self.project)
        self.assertEqual((opened["version"], opened["chat_id"], opened["workspace"]),
                         ("0.1.0", self.env["CODEX_THREAD_ID"], str(self.project)))
        self.assertTrue(opened["enabled"])
        self.assertFalse(any(self.installation.glob("**/console")))
        self.assertFalse(any(self.installation.glob("**/jobs")))
        other = self.call("status", env={**self.env, "CODEX_THREAD_ID": str(uuid4())})
        self.assertFalse(other["enabled"])
        inode = Path(opened["target"], "manage.py").stat().st_ino
        first.unlink()
        same = self.call("activate", "--sha256", original_digest)
        self.assertEqual(same["action"], "same")
        self.assertEqual(Path(opened["target"], "manage.py").stat().st_ino, inode)

        new_digest, archive = self.publish("0.1.1")
        self.assertEqual(self.call("check")["action"], "update")
        package = archive.read_bytes()
        archive.write_bytes(b"bad download")
        failed = self.call("activate", "--sha256", new_digest, ok=False)
        self.assertIn("保留先前版本 0.1.0", failed["error"])
        self.assertIn("SHA-256", failed["error"])
        previous = self.call("status")
        self.assertTrue(previous["enabled"])
        self.assertEqual(previous["version"], "0.1.0")
        self.assertEqual(len(list((self.installation / "runtimes").iterdir())), 1)

        archive.write_bytes(package)
        updated = self.call("activate", "--sha256", new_digest)
        self.assertEqual((updated["action"], updated["version"]), ("update", "0.1.1"))
        self.assertEqual(updated["chat_id"], opened["chat_id"])
        self.assertFalse(self.call("off")["enabled"])
        self.assertEqual(list(self.project.iterdir()), [self.project / "original"])
        self.assertEqual((self.project / "original").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
