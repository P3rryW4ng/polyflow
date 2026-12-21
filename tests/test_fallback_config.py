"""A backup is an explicit per-role choice frozen in each job."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import manage
import server
from provider_common import ModelCallError


class FallbackConfigTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = root / "state"
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(self.state)))
        provider = dict(installed=True, catalog_status="ok", isolation_status="checked_on_call",
                        isolated_auth_status="signed_in", models=[
                            {"id":"primary", "kind":"model", "default":True},
                            {"id":"backup", "kind":"model"}, {"id":"other", "kind":"model"},
                            {"id":"alias", "kind":"alias"}, {"id":"invalid id", "kind":"model"},
                            {"id":"blocked", "kind":"model", "availability":"denied"},
                            {"id":"offline", "kind":"model", "availability":"unavailable"}])
        self.enterContext(patch.object(server, "list_models", return_value={"codex":provider, "claude":provider}))
        repo = root / "sample"
        repo.mkdir()
        (repo / "home.py").write_text("def count(n): return n\n")
        (repo / "tests").mkdir()
        (repo / "tests/test_home.py").write_text("import unittest\n")
        manage.init(workspace=repo, headless=True)

    def cli(self, *args):
        with patch.object(sys, "argv", ["manage.py", *args]), patch("sys.stdout", new_callable=io.StringIO) as out:
            manage.main()
        return json.loads(out.getvalue())["roles"]

    def test_cli_opt_in_and_removal_keep_unrelated_roles_and_strategy(self):
        server.set_role_strategy("developer", "impact-v1")
        before = self.cli("roles")
        self.assertTrue(all("fallback_model" not in spec for spec in before.values()))
        command = ("set", "developer", "codex", "primary")
        enabled = self.cli(*command, "--fallback-model", "backup")
        self.assertEqual(enabled, {**before, "developer":{**before["developer"], "fallback_model":"backup"}})
        self.assertEqual(self.cli("roles"), enabled)
        self.assertEqual(self.cli(*command), enabled)
        self.assertEqual(self.cli(*command, "--clear-fallback"), before)

    def test_change_backend_or_primary_requires_new_authorization(self):
        for backend, model in (("claude", "primary"), ("codex", "other")):
            self.cli("set", "tester", "codex", "primary", "--fallback-model", "backup")
            spec = {"backend":backend, "model":model}
            self.assertEqual(server.set_roles({"tester":spec})["roles"]["tester"], spec)

    def test_mcp_rejects_invalid_backup_without_partial_writes(self):
        def assign(spec):
            return server.dispatch({"jsonrpc":"2.0", "id":1, "method":"tools/call",
                "params":{"name":"set_roles", "arguments":{"roles":{
                    "tester":{"backend":"codex", "model":"other"}, "coordinator":spec}}}})["result"]
        initial = (self.state / "config.json").read_bytes()
        role = {"backend":"codex", "model":"primary"}
        for invalid in ("primary", "alias", "invalid id", "offline", "blocked", "absent", "", 5, {}, []):
            with self.subTest(invalid=invalid):
                self.assertTrue(assign({**role, "fallback_model":invalid})["isError"])
        self.assertTrue(assign({**role, "backend":"claude", "fallback_model":"backup"})["isError"])
        self.assertEqual((self.state / "config.json").read_bytes(), initial)
        for model in ("backup", None):
            self.assertFalse(assign({**role, "fallback_model":model}).get("isError"))
            expected = {**role, "fallback_model":model} if model else role
            self.assertEqual(self.cli("roles")["coordinator"], expected)

    def test_only_new_jobs_use_new_config_and_replaying_does_not_change_the_choice(self):
        question = dict(summary="Range", acceptance=[], bindings=[], terms=[], questions=["Which account?"])
        self.enterContext(patch.object(server, "_launch_worker", side_effect=lambda job, *_: server.work(job.name)))
        model = self.enterContext(patch("providers.call_role", return_value=(question, {})))

        def submit(key):
            return server.start_job(title="Show a count. fallback_model=other", request_id=key)["run_id"]

        first = submit("before")
        self.cli("set", "coordinator", "codex", "primary", "--fallback-model", "backup")
        second = submit("enabled")
        self.cli("set", "coordinator", "codex", "primary", "--clear-fallback")
        self.assertEqual(submit("before"), first)
        self.assertEqual(submit("enabled"), second)
        self.assertEqual(model.call_count, 2)
        for run_id, expected in ((first, None), (second, "backup")):
            request = server.read_json(server.job_dir(run_id) / "request.json")
            self.assertEqual(request["config"]["roles"]["coordinator"].get("fallback_model"), expected)
            self.assertEqual(server.status(run_id)["result"]["status"], "needs_clarification")

    def test_exhausted_coordinator_stays_on_one_blocked_job(self):
        self.enterContext(patch.object(server, "_launch_worker", side_effect=lambda job, *_: server.work(job.name)))
        self.enterContext(patch("model_recovery.time.sleep"))
        error = ModelCallError("Codex 服务器繁忙。", kind="server_overloaded")
        model = self.enterContext(patch("providers.call_role", side_effect=error))
        self.cli("set", "coordinator", "codex", "primary", "--fallback-model", "backup")
        run_id = server.start_job(title="Show a count.", request_id="overloaded")["run_id"]
        for _ in range(2):
            result = server.status(run_id)
            self.assertEqual(result["result"]["status"], "blocked")
            self.assertEqual(result["model_recovery"][0]["phase"], "exhausted")
            self.assertIn("已用完", result["handoff"]["reply"])
            self.assertEqual(result["active_roles"], [])
        self.assertEqual([call.args[1:3] for call in model.call_args_list],
                         [("primary", "coordinator")]*2 + [("backup", "coordinator")])
        self.assertEqual([p.name for p in (self.state/"jobs").iterdir() if p.is_dir()], [run_id])
