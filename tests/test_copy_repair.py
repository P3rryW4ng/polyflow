"""Negative controls for deciding whether to delegate a failure to development."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import copy_repair
from common import WorkflowError, read


class DiagnosisTests(unittest.TestCase):
    def setUp(self):
        self.notice = dict(code="TS2366", file="domain/terms.ts", line=9, message="Missing return")
        self.first = dict(status="failed", diagnostics=[self.notice], version="5", command=["tsc"],
                          lock_sha256="lock", sources=["domain/terms.ts"], snapshot_sha256="failed")
        self.control = dict(self.first, status="passed", diagnostics=[], snapshot_sha256="clean")
        self.summary = dict(status="failed", attempt=1, vitest_status="passed", typecheck=self.first)
        self.record = dict(result=dict(changed_sources=[self.notice["file"]], change_id="c", evidence_id="e"))
        self.response = dict(status="regression_failed", approval_id="id", regression=self.summary)

    def test_automatic_diagnosis_is_single_use_and_requires_a_direct_failure(self):
        self.assertEqual(copy_repair.checkpoint(self.record, self.response)["code"], "TS2366")
        for key in ("copy_diagnosis", "copy_repair"):
            self.assertIsNone(copy_repair.checkpoint(dict(self.record, **{key:True}), self.response))
        self.assertIsNone(copy_repair.checkpoint(self.record, dict(self.response, status="preview")))
        self.assertIsNone(copy_repair.checkpoint(self.record, dict(status="regression_failed")))
        for override in (dict(install_error=True, typecheck={}), dict(vitest_status="failed"),
                         dict(attempt=2), dict(typecheck=dict(self.first, diagnostics=[])),
                         dict(typecheck=dict(self.first, diagnostics=[self.notice, self.notice])),
                         dict(typecheck=dict(self.first, diagnostics=[dict(self.notice, file="other.ts")]))):
            with self.subTest(override=override):
                reply = dict(self.response, regression=dict(self.summary, **override))
                self.assertIsNone(copy_repair.checkpoint(self.record, reply))

    def test_reproduces_the_same_error_only_on_the_new_code(self):
        repeat = deepcopy(self.first)
        self.assertTrue(copy_repair._isolated(self.first, repeat, self.control))
        for change in (dict(status="passed"), dict(version="6"), dict(lock_sha256="other"),
                       dict(sources=[]), dict(snapshot_sha256="other"), dict(command=["other"]),
                       dict(diagnostics=[dict(self.notice, line=10)])):
            self.assertFalse(copy_repair._isolated(self.first, dict(repeat, **change), self.control))
        for change in (dict(status="failed"), dict(snapshot_sha256="failed"), dict(command=["other"])):
            self.assertFalse(copy_repair._isolated(self.first, repeat, dict(self.control, **change)))

    def test_tester_cannot_override_conflicting_evidence(self):
        meta = copy_repair.checkpoint(self.record, self.response)
        choice = dict(classification="code", reason="missing return", file=meta["file"], code=meta["code"])
        self.assertTrue(copy_repair._matches(meta, choice))
        for change in (dict(reason=" "), dict(classification="uncertain"), dict(file="x"), dict(code="TS9")):
            self.assertFalse(copy_repair._matches(meta, dict(choice, **change)))

    def test_worker_spawn_failure_keeps_v1_and_does_not_announce_a_repair(self):
        import server
        with tempfile.TemporaryDirectory() as tmp, patch("server.subprocess.Popen", side_effect=OSError):
            job = Path(tmp).resolve()
            (job/"active.lock").touch()
            current = dict(self.record, state="finished", run_id=job.name, _confirmed_preview={"id":"original"})
            server.save_json(job/"status.json", current)
            result = server._start_copy_diagnosis(job, copy_repair.checkpoint(self.record, self.response),
                                                   dict(self.response, reply="V1"))
            self.assertEqual(result["status"], "regression_failed")
            self.assertIn("未能启动", result["reply"])
            saved = read(job/"status.json")
            self.assertEqual(saved.pop("copy_diagnosis")["classification"], "uncertain")
            self.assertEqual(saved, current)

    def test_an_inconclusive_experiment_or_changed_copy_preserves_the_failed_copy(self):
        for error in (None, WorkflowError("changed")):
            with tempfile.TemporaryDirectory() as tmp, patch("copy_repair._diagnose", side_effect=error,
                    return_value=({}, dict(classification="uncertain", reason="not reproduced"))), \
                    patch("copy_repair.repair_confirmed") as develop:
                job = Path(tmp).resolve()
                (job/"confirmed").mkdir()
                report, finding = copy_repair.run(job, {}, {}, None)
                self.assertIsNone(report)
                self.assertEqual(finding["classification"], "uncertain")
                self.assertEqual(read(job/"confirmed/repair/diagnosis.json"), finding)
                develop.assert_not_called()
                with self.assertRaises(WorkflowError):
                    copy_repair.run(job, {}, {}, None)
