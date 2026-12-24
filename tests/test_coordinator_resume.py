"""Ordinary Android contracts interrupted by transport failure, with a local provider stub."""
from concurrent.futures import ThreadPoolExecutor
import fcntl
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import coordinator_resume
from common import ROLES, git, read, save, sha
from provider_common import ModelCallError
import server

if __package__:
    from . import test_android_scope as scope
else:
    import test_android_scope as scope


class CoordinatorRetry(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name).resolve()
        self.repo = root/"app"
        self.repo.mkdir()
        git(self.repo, "init", "--template=", "-q")
        (self.repo/"build.gradle").write_text('plugins { id "com.android.application" }')
        for name, text in ((scope.SRC, "class ReserveOrder"), (scope.LINK, "class Badge")):
            (self.repo/name).parent.mkdir(parents=True)
            (self.repo/name).write_text(text + "\n")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "sample")
        self.file = root/"inputs"/"request.md"
        self.file.parent.mkdir()
        self.file.write_text("Show the item count.")
        self.state = root/"state"
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(self.state)))
        save(self.state/"config.json", dict(workspace=str(self.repo), input_root=str(self.file.parent),
             roles={r:dict(backend="codex", model="stub") for r in ROLES}))
        self.launch = self.enterContext(patch("server._launch_worker",
            side_effect=lambda job, active, initial: server.work(job.name)))
        self.provider = self.enterContext(patch("providers.call_role", side_effect=ModelCallError("timeout", kind="timeout")))
        self.enterContext(patch("model_recovery.time.sleep"))
        result = server.start_job(files=[str(self.file)], workflow=server.AUTO_DOCUMENT)
        self.assertTrue(result.get("can_resume_coordinator"), result.get("result"))
        self.assertEqual(result["coordinator_attempt"], 1)
        self.run = result["run_id"]
        self.job = self.state/"jobs"/self.run
        self.before = (self.job/"status.json").read_bytes()
        self.assertEqual(self.provider.call_count, 2)

    def two_module_discovery(self):
        """Only Gradle lookup and role replies are synthetic. Use the real scope selection and draft."""
        self.enterContext(patch.object(sys, "path", [str(scope.ADAPTER), *sys.path]))
        import android_discovery

        def query(repo, base, config, out):
            model = dict(included_builds=[], projects=[scope.project("lib"), scope.project("view")])
            path = out/"gradle-model.json"
            save(path, dict(model=model, base_commit=base, offline=True))
            return model, [], sha(path.read_bytes())

        self.enterContext(patch("android_discovery.discover",
                                side_effect=android_discovery.StaticModelUnavailable("dynamic settings")))
        gradle = self.enterContext(patch("gradle_model.query_model", side_effect=query))
        source = read(self.job/"artifacts/sources.json")[0]["segments"][0]
        acceptance = dict(id="A1", verification="test", verification_hint="Check quantity",
                          evidence=[dict(ref=source["id"], quote=source["text"])])
        contract = dict(summary="Item count", terms=[], bindings=[], questions=[], acceptance=[acceptance])
        search = dict(requests=[dict(module=":lib", paths=[scope.SRC], file_stems=[]),
                                dict(module=":view", paths=[scope.LINK], file_stems=[])])
        affected = [dict(ref=i, line=1, quote=text, reason="owner", kind="change", acceptance_ids=["A1"])
                    for i, text in enumerate(("class ReserveOrder", "class Badge"), 1)]
        plan = dict(affected=affected, first_step=dict(module=":lib", goal="Expose size", reason="owner",
                                                      source_refs=[1], acceptance_ids=["A1"]))
        draft = dict(decision="Expose size", read_more=[],
                     files=[dict(path=scope.SRC, content="class ReserveOrder(val size: Int)\n")])
        self.provider.side_effect = [(value, {}) for value in (contract, search, plan, draft)]
        return gradle

    def test_verified_multi_module_retry_hands_off_to_developer_once_on_the_same_job(self):
        gradle = self.two_module_discovery()
        # Discovery and the build environment are fixture data. The missing
        # test-route case below exercises the production preflight gate.
        with patch("android_test_route.preflight", return_value={"kind":"gradle","status":"partial"}) as preflight:
            first = server.resume_coordinator(self.run, 1)
        preflight.assert_called_once()
        replay = server.resume_coordinator(self.run, 1)
        for reply in (first, replay, server.status(self.run)):
            self.assertEqual(reply["run_id"], self.run)
            self.assertEqual(reply["result"]["status"], "development_draft", reply["result"])
            self.assertEqual(reply["result"]["module"], ":lib")
            self.assertEqual(reply["writeback"], "not_applied")
            self.assertFalse(reply["can_resume_coordinator"])
        gradle.assert_called_once()
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual([c.args[2] for c in self.provider.call_args_list[2:]],
                         ["coordinator"] * 3 + ["developer"])
        self.assertEqual(self.provider.call_args.args[3]["production_sources"], {scope.SRC:"class ReserveOrder\n"})
        draft = Path(first["artifacts_dir"])
        self.assertTrue((draft/"draft.patch").is_file())
        self.assertFalse((draft/"change.patch").exists())
        for name in ("plan.json", "reads.json"):
            self.assertEqual(read(draft/name), read(self.job/"artifacts/android/scope"/name))
        self.assertEqual((self.repo/scope.SRC).read_text(), "class ReserveOrder\n")

    def test_missing_test_source_roots_stop_before_developer(self):
        self.two_module_discovery()
        reply = server.resume_coordinator(self.run, 1)
        self.assertEqual(reply["result"]["status"], "blocked")
        self.assertEqual(reply["result"]["failed_stage"], "test_preflight")
        self.assertIn("测试源码根", reply["result"]["reason"])
        self.assertNotIn("developer", [c.args[2] for c in self.provider.call_args_list[2:]])
        self.assertFalse((Path(reply["artifacts_dir"])/"draft.patch").exists())

    def test_same_multi_module_failure_without_verified_marker_stops_before_development(self):
        self.two_module_discovery()
        def unmarked(*args, multiple):
            return scope.select(*args)
        with patch("android_scope.select", side_effect=unmarked):
            reply = server.resume_coordinator(self.run, 1)
        self.assertEqual(reply["result"]["status"], "blocked")
        self.assertEqual(reply["result"]["failed_stage"], "discovery")
        self.assertIn("多个直接变更模块", reply["result"]["reason"])
        self.assertNotIn("scope_plan_sha256", reply["result"])
        self.assertTrue((self.job/"artifacts/android/scope/plan.json").is_file())
        self.assertFalse((self.job/"android-discovery").exists())
        self.assertNotIn("developer", [c.args[2] for c in self.provider.call_args_list])

    def test_duplicate_new_and_late_retries_preserve_history_and_accounting(self):
        def resume(*args):
            return server.resume_coordinator(self.run, 1)
        self.provider.side_effect = None
        self.provider.return_value = (dict(summary="Count", acceptance=[], terms=[], bindings=[],
                                           questions=["Which page?"]), {})
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(resume, range(2)))
        for reply in [*results, resume()]:
            self.assertEqual(reply["run_id"], self.run)
            self.assertEqual(reply["coordinator_attempt"], 2)
            self.assertFalse(reply["can_resume_coordinator"])
            self.assertEqual(reply["result"]["status"], "needs_clarification")
        self.assertEqual(self.provider.call_count, 3)
        self.assertEqual(self.launch.call_count, 2)
        self.assertEqual((self.job/"coordinator-history/attempt-1/status.json").read_bytes(), self.before)
        history = list(coordinator_resume.history_files(self.job, read(self.job/"status.json")))
        self.assertEqual(len(history), 6)
        operations = server.get_usage(self.run)["usage"]["operations"]
        self.assertEqual([r["round"] for r in operations], [1, 1, 2])
        self.assertFalse(any("contract_validation" in r for r in operations[:2]))
        self.assertEqual(operations[2]["contract_validation"]["status"], "accepted")
        with self.assertRaises(ValueError):
            server.resume_coordinator(self.run, 2)
        (self.job/history[0]).write_text("{}")
        with self.assertRaises(ValueError):
            list(coordinator_resume.history_files(self.job, read(self.job/"status.json")))

    def test_new_timeout_requires_a_new_confirmation_and_preserves_both_failures(self):
        for expected in (1, 1, 2):
            reply = server.resume_coordinator(self.run, expected)
            self.assertTrue(reply["can_resume_coordinator"])
            self.assertEqual(reply["coordinator_attempt"], expected + 1)
        self.assertEqual(self.launch.call_count, 3)
        self.assertEqual(self.provider.call_count, 6)
        self.assertEqual(len(list(coordinator_resume.history_files(self.job, read(self.job/"status.json")))), 12)

    def test_changed_attachment_dirty_checkout_and_later_artifacts_are_refused(self):
        self.file.write_text("Changed.")
        with self.assertRaisesRegex(ValueError, "原始需求"):
            server.resume_coordinator(self.run, 1)
        self.file.write_text("Show the item count.")
        code = self.repo/"build.gradle"
        previous = code.read_bytes()
        code.write_text("changed")
        with self.assertRaisesRegex(ValueError, "未提交"):
            server.resume_coordinator(self.run, 1)
        code.write_bytes(previous)
        save(self.job/"artifacts/contract.json", {})
        with self.assertRaisesRegex(ValueError, "后续产物"):
            server.resume_coordinator(self.run, 1)
        self.assertEqual(self.before, (self.job/"status.json").read_bytes())
        self.assertEqual(self.launch.call_count, 1)

    def test_active_worker_future_round_and_spawn_failure_do_not_consume_round(self):
        with (self.job/"active.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "执行器"):
                server.resume_coordinator(self.run, 1)
        for arg in (True, None, -1, 0, 2):
            with self.assertRaises(ValueError):
                server.resume_coordinator(self.run, arg)
        with patch("server._launch_worker", return_value=False):
            with self.assertRaisesRegex(ValueError, "保留"):
                server.resume_coordinator(self.run, 1)
        self.assertEqual(self.before, (self.job/"status.json").read_bytes())
        self.assertEqual(server.resume_coordinator(self.run, 1)["coordinator_attempt"], 2)

    def test_worker_rechecks_saved_evidence_before_transport(self):
        def launch(job, active, initial):
            (job/"coordinator-history/attempt-1/sources.json").write_text("[]")
            server.work(job.name)
        self.launch.side_effect = launch
        result = server.resume_coordinator(self.run, 1)
        self.assertEqual(result["state"], "failed")
        self.assertTrue(result["can_resume_coordinator"])
        with self.assertRaises(ValueError):
            server.resume_coordinator(self.run, 2)
        self.assertEqual(self.provider.call_count, 2)
        self.assertEqual(server.resume_coordinator(self.run, 1)["coordinator_attempt"], 2)
        self.assertEqual(self.launch.call_count, 2)
        history = self.job/"coordinator-history/attempt-1/sources.json"
        history.write_bytes((self.job/"artifacts/sources.json").read_bytes())
        self.launch.side_effect = lambda job, active, initial: server.work(job.name)
        self.assertEqual(server.resume_coordinator(self.run, 2)["coordinator_attempt"], 3)
        self.assertEqual(self.provider.call_count, 4)
        self.assertEqual(server.resume_coordinator(self.run, 3)["coordinator_attempt"], 4)
        self.assertEqual(len(list(coordinator_resume.history_files(self.job, read(self.job/"status.json")))), 12)

    def test_query_only_never_spends_a_model_call(self):
        for _ in range(2):
            self.assertTrue(server.status(self.run)["can_resume_coordinator"])
        self.assertEqual(self.provider.call_count, 2)
