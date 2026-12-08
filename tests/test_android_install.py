"""The distributed kit and its generated console must support Android handoff."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import manage
from macos.build_launcher import KIT_FILES, PROJECT, copy_source


class AndroidInstallTest(unittest.TestCase):
    def test_finder_kit_exposes_resume_with_device_resources(self):
        with tempfile.TemporaryDirectory() as temp:
            kit = Path(temp).resolve() / "Polyflow"
            for name in KIT_FILES:
                copy_source(PROJECT / name, kit / name)
            self.assertTrue((kit / "adapters/android/instrumentation.init.gradle").is_file())
            # Exercise modules the MCP server loads only when the corresponding tool runs.
            smoke_import = ("import sys; sys.path.insert(0, sys.argv[1]); import android_maintenance, revision_archive; "
                            "from adapters.android.device_runner import resolve_target, run_device, run_regression")
            subprocess.run([sys.executable, "-I", "-c", smoke_import, str(kit)], cwd=temp, check=True, timeout=10)

            request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            reply = subprocess.check_output(
                [sys.executable, "-I", str(kit / "server.py")],
                input=json.dumps(request) + "\n", text=True, cwd=temp, timeout=10,
            )
            tools = {item["name"] for item in json.loads(reply)["result"]["tools"]}
            self.assertIn("resume_android_repair", tools)

    def test_fresh_and_upgraded_factory_console_resolve_a_bare_job_id(self):
        previous = (PROJECT / "tests/fixtures/console-before-id-handoff.md").read_bytes()
        self.assertEqual(hashlib.sha256(previous).hexdigest(),
                         "fb92d269cf6a2571cad5482d5de44a4c6575f660f611868e876a9715a38fbde4")
        catalog = {"codex": {"installed": True, "catalog_status": "ok", "isolation_status": "checked",
                             "isolated_auth_status": "signed_in", "models": [{"id": "demo", "kind": "model"}]}}
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp).resolve() / "state"
            with (
                patch.dict(os.environ, POLYFLOW_STATE=str(state)),
                patch.object(manage.server, "list_models", return_value=catalog),
            ):
                console = Path(manage.init()["console"])
                instructions = console / "AGENTS.md"
                template = (PROJECT / "AGENTS.md").read_bytes()
                self.assertEqual(instructions.read_bytes(), template)
                self.assertTrue(any("UUID" in rule and "polyflow.status(run_id)" in rule
                                    for rule in template.decode().splitlines()))

                instructions.write_bytes(previous)
                manage.init()
                self.assertEqual(instructions.read_bytes(), template)
