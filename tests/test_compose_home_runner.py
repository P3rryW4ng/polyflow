"""Exercise single-job dispatch, historical evidence replay and the final approval gate."""
import contextlib
import io
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


SPEC = spec_from_file_location("compose_home_runner", Path(__file__).resolve().parents[1] / "examples/compose-home/run.py")
runner = module_from_spec(SPEC)
SPEC.loader.exec_module(runner)


class ComposeRunnerTests(unittest.TestCase):
    def test_only_one_neutral_dispatch_and_role_config_on_resume(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner.demo, "call", return_value={"run_id": "job"}) as call:
            root = Path(tmp).resolve() / "experiment"
            with contextlib.redirect_stdout(io.StringIO()):
                experiment = runner.launch(root, None, False)
                self.assertEqual(runner.launch(root, None, True), experiment)
            call.assert_called_once_with(root / "after", "start_job", {"title": "新增收藏 Tab", "request_id": "compose-home-tab"})
            self.assertEqual(experiment["jobs"], {"after": "job"})
            config = runner.demo.read(root / "after/config.json")
            self.assertNotIn("developer_context_mode", config)
            self.assertEqual(set(config["roles"]), set(runner.demo.ROLES))
            self.assertTrue(all(cfg == {"model": runner.MODEL, "backend": "codex"} for cfg in config["roles"].values()))
            experiment["jobs"] = {}
            runner.demo.save(root / "experiment.json", experiment)
            with self.assertRaisesRegex(ValueError, "没有唯一可恢复"):
                runner.launch(root, None, True)
            runner.demo.save(root / "after/jobs/job/request.json", {"title": runner.demo.REQUEST, "files": [], "config": config})
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.launch(root, None, True)["jobs"], {"after": "job"})
            self.assertEqual(call.call_count, 1)

    def test_historical_comparison_stops_before_reusing_mismatched_report(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runner.demo, "call") as call:
            root = Path(tmp)
            runner.demo.save(root / "experiment.json", {"example": "mixed-tabs", "model": runner.MODEL,
                             "request": runner.demo.REQUEST, "jobs": {"after": "first"}})
            job = root / "after/jobs/first"
            runner.demo.save(job / "status.json", {"state": "finished", "run_id": "first", "result": {"status": "passed"}})
            runner.demo.save(job / "artifacts/report.json", {"status": "needs_changes"})
            with self.assertRaisesRegex(ValueError, "原始报告"):
                runner.history(root)
            call.assert_not_called()

    def test_saved_review_cannot_be_silently_replaced_or_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = {"launcher_stack": "Jetpack Compose", "final_review_passed": True}
            experiment = {"device_review_required": True}
            def checks(*args):
                return {"bound_gradle_and_initial_review": True}
            with patch.object(runner, "characterize", checks), \
                 patch.object(runner, "write_result", side_effect=lambda root, row, checks: all(checks.values())), \
                 patch.object(runner.demo, "device_review") as device:
                self.assertFalse(runner.summarize(root, experiment, row, None, False, None))
                device.assert_not_called()
                runner.demo.save(root / "device/after/review-device.json", {})
                def refuse(*args, existing_only):
                    self.assertTrue(existing_only)
                    row.update(final_review_passed=False, device_review={"verified": True, "approved": False})
                device.side_effect = refuse
                self.assertFalse(runner.summarize(root, experiment, row, None, True, None))
                self.assertEqual(device.call_count, 1)
