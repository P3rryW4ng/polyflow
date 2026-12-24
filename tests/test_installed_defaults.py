"""Local release checks and a separate, explicitly simulated installed Skill turn."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4
import zipfile

import build_release


ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "examples/model-recovery/installed_defaults.py"
checks = runpy.run_path(str(CHECK))


class InstalledDefaultsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = dict(HOME=str(self.root), PATH="/usr/bin:/bin", TMPDIR=str(self.root),
                        CODEX_HOME=str(self.root / "host"), CODEX_THREAD_ID=str(uuid4()),
                        POLYFLOW_RELEASE_DIR=str(self.root / "release"),
                        POLYFLOW_SKILL_HOME=str(self.root / "installed"),
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")

    def call(self, *args):
        return json.loads(subprocess.check_output([sys.executable, "-IB", *args], env=self.env,
                                                  cwd=self.root, timeout=45))

    def test_overrides_rejected_before_install_even_when_empty_or_equal_to_the_default(self):
        for key, value in (("POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS", "900"),
                           ("POLYFLOW_CODEX_REASONING_EFFORT", "medium"),
                           ("ROLE_CODEX_BIN", "/fake/codex"), ("ROLE_CLAUDE_BIN", ""),
                           ("DEMO_EVENTS", "events.jsonl"), ("DEMO_PROGRESS", "1")):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, key):
                checks["require_defaults"]({**self.env, key: value})
        self.env.update(POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS="900", POLYFLOW_CODEX_REASONING_EFFORT="medium")
        result = subprocess.run([sys.executable, "-IB", CHECK, self.root], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS", result.stderr)
        self.assertIn("POLYFLOW_CODEX_REASONING_EFFORT", result.stderr)

    def test_release_installer_and_report_check_without_a_provider(self):
        release = self.root / "release"
        manifest, _ = build_release.build("0.0.1", release)
        path = self.root / "report.json"
        receipt = dict(backend="codex", role="coordinator", model="example", model_source="thread/start.model",
                       reasoning_effort="medium", reasoning_effort_source="thread/start.reasoningEffort",
                       turn_timing=dict(idle_timeout_seconds=150, total_timeout_seconds=900, elapsed_ms=161000,
                                        max_idle_ms=100000, progress_events=1, last_progress_ms=61000))
        call = dict(role="coordinator", requested_model="example", receipt=receipt)
        calls = [dict(failure_kind="provider_error"), call]
        path.write_text(json.dumps(dict(model_calls=calls)))
        result = self.call(CHECK, release, "--report", path)
        self.assertEqual(result["installed"], dict(json.loads(manifest.read_bytes()), idle_timeout_seconds=150,
                                                   total_timeout_seconds=900))
        self.assertEqual(result["reports"], [dict(checked_receipts=1, roles=["coordinator"],
                                                  failed_without_receipt=1, max_elapsed_ms=161000)])
        path.write_text("{}")
        log = path.with_name("calls.json")
        log.write_text(json.dumps(calls))
        self.assertEqual(checks["check_report"](path), result["reports"][0])
        for bad in (dict(reasoning_effort_source="environment"), dict(turn_timing={}),
                    dict(turn_timing=dict(receipt["turn_timing"], idle_timeout_seconds=None)),
                    dict(turn_timing=dict(receipt["turn_timing"], total_timeout_seconds=150))):
            log.write_text(json.dumps([call, dict(call, receipt={**receipt, **bad})]))
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checks["check_report"](path)
        log.write_text(json.dumps(calls[:1]))
        with self.assertRaisesRegex(ValueError, "未找到"):
            checks["check_report"](path)

    def test_probe_rejects_a_valid_zip_with_a_stale_runtime_even_if_the_checkout_is_current(self):
        release = self.root / "release"
        manifest, archive = build_release.build("0.0.1", release)
        with zipfile.ZipFile(archive) as package:
            files = {name: package.read(name) for name in package.namelist()}
        files["provider_codex.py"] += b"\nTURN_IDLE_SECONDS = 900\n"
        with zipfile.ZipFile(archive, "w") as package:
            for name, body in files.items():
                package.writestr(name, body)
        manifest.write_text(json.dumps(dict(version="0.0.1", sha256=hashlib.sha256(archive.read_bytes()).hexdigest())))
        result = subprocess.run([sys.executable, "-IB", CHECK, release], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("turn_timing", result.stderr)

    def test_packaged_skill_dispatches_a_simulated_turn_with_unmodified_default_timeouts(self):
        manifest, archive = build_release.build("0.0.1", self.root / "release")
        with zipfile.ZipFile(archive) as package:
            for name in build_release.SKILL_FILES:
                package.extract(name, self.root)
        skill = self.root / "skills/polyflow/scripts/polyflow.py"
        # The simulator is used only here. It must never qualify for release acceptance.
        binary = self.root / "simulated-codex"
        fixture = shlex.join([sys.executable, "-IB", str(CHECK.with_name("fake_codex.py"))])
        binary.write_text(f'#!/bin/sh\nexec {fixture} "$@"\n')
        binary.chmod(0o700)
        log = self.root / "events.jsonl"
        log.touch()
        self.env.update(ROLE_CODEX_BIN=str(binary), DEMO_EVENTS=str(log))
        plan = self.call(skill, "check")
        self.assertEqual(plan["sha256"], json.loads(manifest.read_bytes())["sha256"])
        opened = self.call(skill, "activate", "--sha256", plan["sha256"])
        self.assertTrue(opened["enabled"])
        self.assertEqual(opened["action"], "install")
        run_id = self.call(skill, "start", "--request-id", str(uuid4()), "--title", "请修改整数零天的发货提示。")["run_id"]
        final = self.call(skill, "wait", "--run-id", run_id)
        self.assertEqual(final["run_id"], run_id)
        self.assertIn("pending_question", final)
        self.assertEqual(json.loads(log.read_text())["stage"], "question")
        report = self.root / "installed/sample/state/jobs" / run_id / "artifacts/report.json"
        call, = json.loads(report.read_bytes())["model_calls"]
        receipt = call["receipt"]
        self.assertIsNone(receipt["reasoning_effort"])
        self.assertIsNone(receipt["reasoning_effort_source"])
        self.assertEqual(receipt["turn_timing"]["idle_timeout_seconds"], 150)
        self.assertEqual(receipt["turn_timing"]["total_timeout_seconds"], 900)
        with self.assertRaisesRegex(ValueError, "演示模型"):
            checks["check_report"](report)
