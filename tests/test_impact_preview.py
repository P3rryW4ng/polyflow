"""An impact preview is a read-only terminal result, never a delivery."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from common import ROLES, WorkflowError, read, save
import chat_session
import impact_preview as impact
import server
import typescript_trace as trace

ROOT = Path(__file__).resolve().parents[1]
TITLE = "取消场次过期未核销票，线上显示「线上复核」，窗口显示「窗口复核」。其他不变。"


def contract():
    return dict(summary=TITLE, bindings=[], questions=[], terms=[], acceptance=[
        dict(id="A", verification="test", verification_hint=TITLE,
             evidence=[dict(ref="chat", quote=TITLE)])])


class DecisionTests(unittest.TestCase):
    def setUp(self):
        flag = dict(name="web", values=[False, True])
        self.steps = {
            "base.ts": dict(name="policy", parameters=[flag]),
            "page.ts": dict(name="page", parameters=[flag], prefix="票｜", specifier="./base",
                            imported="policy", args=[dict(**{"not":"web"})])}
        self.routes, self.chain = trace.resolve(self.steps)
        self.history = {"h1":dict(input="i1", entry="page.ts", file="view.spec.ts",
                                  line=5, args=[True], expected="票｜待核对"),
                        "h2":dict(input="i2", entry="base.ts", file="base.spec.ts",
                                  line=6, args=[True], expected="线上复核")}
        self.plan = dict(update=["h1"], keep=["h2"], add=[dict(input="i1", function="policy")],
                         outputs=[dict(input="i1", expected="窗口复核")], questions=[])
        self.scope = dict(changes=[dict(input="i1", expected="窗口复核", acceptance="A")], questions=[])

    def decide(self, **changes):
        return impact.reconcile(self.steps, self.routes, self.chain, self.history, contract(),
                                self.scope, self.plan | changes)

    def test_propagates_prefix_and_does_not_duplicate_existing_assertions(self):
        result = self.decide()
        self.assertEqual(result["counts"], dict(update=1, add=1, keep=1))
        page, core = result["layers"]
        self.assertEqual(page["decisions"][0]["expected"], "票｜窗口复核")
        self.assertEqual(core["decisions"][1]["args"], [False])
        self.assertEqual(core["decisions"][0]["action"], "keep")

    def test_channel_swap_with_both_phrases_in_same_quote_is_not_a_match(self):
        self.scope["changes"][0]["expected"] = "线上复核"
        with self.assertRaisesRegex(WorkflowError, "两岗"):
            self.decide()

    def test_truncated_label_invented_source_and_wrong_acceptance_are_refused(self):
        for change in (dict(expected="复核"), dict(expected="窗口已退款"),
                       dict(acceptance="unknown"), dict(expected="复核\n伪造说明")):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                self.scope["changes"][0].update(change)
                self.decide(outputs=[dict(input="i1", expected=self.scope["changes"][0]["expected"])])
                self.fail("unexpected preview")

    def test_partial_plan_duplicated_assertion_wrong_caller_and_new_questions_stop(self):
        for change in (dict(update=[]), dict(keep=[]), dict(keep=["h2","h2"]), dict(add=[]),
                       dict(add=[dict(function="page", input="i1")]), dict(questions=["渠道？"]),
                       dict(outputs=[]), dict(outputs=self.plan["outputs"]*2)):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                self.decide(**change)

    def test_disputed_requirement_never_treated_as_a_keep(self):
        self.scope["questions"] = ["哪个入口？"]
        with self.assertRaises(WorkflowError):
            self.decide()


class PreviewJobTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.workspace = self.root / "source"
        self.workspace.mkdir()
        graph = ROOT / "examples/task-graph"
        for name in ("package.json","package-lock.json","tsconfig.json","vitest.config.ts"):
            shutil.copyfile(graph/"gallery"/name, self.workspace/name)
        for name in ("lib", "specs"):
            shutil.copytree(graph/"gallery-layers"/name, self.workspace/name)
        self.state = self.root/"state"
        self.config = dict(workspace=str(self.workspace), input_root=str(self.workspace),
                           roles={role:dict(backend="codex", model="test") for role in ROLES})
        save(self.state/"config.json", self.config)
        self.enterContext(patch.dict(os.environ, POLYFLOW_STATE=str(self.state)))
        self.launch = self.enterContext(patch.object(server, "_launch_worker",
            side_effect=lambda job, *_: server.work(job.name)))
        self.calls = []
        self.enterContext(patch("providers.call_role", side_effect=self.model))
        self.dev = self.enterContext(patch("workflow.run_generic", side_effect=AssertionError()))
        self.enterContext(patch("impact_preview.prepare", side_effect=self.runner))
        self.inspect = self.enterContext(patch("impact_preview._inspect",
            return_value=dict(layers=[], parameters=[], changes=[], counts=dict(update=0,keep=0,add=0))))
        self.identity = str(uuid4())
        chat_session.control("chat_on", self.state, self.identity, server.status)

    def runner(self, path, files, plan):
        return SimpleNamespace(plan=plan, node=Path(shutil.which("node") or "node").resolve(),
                               dependencies=Path(os.getenv("POLYFLOW_TYPESCRIPT_PATH",".")).resolve().parent)

    def model(self, backend, model, role, docs, schema):
        self.calls.append(role)
        if "requirement_sources" in docs:
            self.assertEqual(role,"coordinator")
            return contract(), {}
        if role == "coordinator":
            self.assertNotIn("history", docs)
            answer = dict(questions=[],changes=[dict(input=k, expected=v, acceptance="A")
                           for k,v in (("i6","线上复核"),("i12","窗口复核"))])
            if "compatibility" in schema["properties"]:
                answer["compatibility"] = []
            return answer, {}
        self.assertEqual(role,"tester")
        self.assertNotIn("changes", docs)
        changes = {"i6":"线上复核","i12":"窗口复核"}
        plan = dict(update=[],keep=[],questions=[],outputs=[dict(input=k,expected=v) for k,v in changes.items()],
                    add=[])
        covered = set()
        for key,r in docs["history"].items():
            plan["update" if r["input"] in changes else "keep"].append(key)
            covered.add((r["function"],r["input"]))
        for name, keys in docs["reachable"].items():
            plan["add"].extend(dict(function=name, input=k) for k in keys
                               if k in changes and (name,k) not in covered)
        if "compatibility" in schema["properties"]:
            plan["compatibility"] = []
        return plan, {}

    def start(self):
        request = dict(workflow="impact-preview", title=TITLE, request_id="one")
        return chat_session.dispatch_job(self.state,self.identity,None,request,server.start_job)

    def test_status_is_replay_only_and_grants_no_write_or_worktree_permission(self):
        first = self.start()
        key = first["run_id"]
        self.assertEqual(first["handoff"]["phase"], "impact_preview",first)
        self.assertEqual(first["execution"]["phase"], "impact_preview")
        self.assertEqual(self.start()["run_id"], key)
        self.assertNotIn("delivery", first)
        with self.assertRaises(ValueError):
            server.start_job(TITLE,request_id="one",workflow="feature")
        with self.assertRaises(ValueError):
            server.start_job(TITLE,workflow="impact-preview",subtasks=["x"])
        with self.assertRaisesRegex(ValueError,"只读"):
            server.create_worktree(key, "tree")
        with self.assertRaisesRegex(ValueError,"只读"):
            server.apply_change(key, True)
        with self.assertRaisesRegex(ValueError,"只读"):
            server.preview_change(key)
        self.assertEqual(server.get_usage(key)["outcome"],"impact_preview")
        self.assertIsNone(server.get_usage(key)["problem"])
        # Status describes the frozen ticket without reading the project again.
        with patch("workflow.view", side_effect=AssertionError()):
            latest = chat_session.control("chat_status", self.state, self.identity, server.status)
        self.assertEqual(first["handoff"], latest["handoff"])
        self.inspect.assert_called_once()
        self.launch.assert_called_once()
        self.dev.assert_not_called()
        self.assertEqual(self.calls, ["coordinator"])

    def test_unverifiable_or_missing_preview_suppresses_all_suggestions(self):
        job = self.start()
        folder = Path(job["artifacts_dir"])
        for file in (*impact.SOURCES,impact.MATERIAL,"report.json"):
            path=folder/file
            original = path.read_bytes()
            path.write_bytes(original+b"bad")
            status=server.status(job["run_id"])
            self.assertEqual(status["execution"]["phase"],"impact_unresolved")
            self.assertNotIn("impact",status["handoff"])
            self.assertIn("隐藏建议",status["handoff"]["reply"])
            path.write_bytes(original)
        (folder/impact.MATERIAL).rename(folder/"moved")
        self.assertEqual(server.status(job["run_id"])["handoff"]["phase"],"impact_unresolved")
        self.assertEqual(self.calls, ["coordinator"])

    def test_unsupported_project_declines_before_extension_or_model(self):
        save(self.state/"config.json",dict(self.config, adapters=["never-import"]))
        (self.workspace/"package.json").rename(self.workspace/"disabled.txt")
        with patch("extensions.route") as route:
            status = self.start()
        self.assertEqual(status["handoff"]["phase"], "blocked")
        self.assertIn("单包",status["handoff"]["reply"])
        route.assert_not_called()
        self.assertEqual(self.calls, [])
        self.dev.assert_not_called()

    def test_duplicate_flag_cannot_override_preview(self):
        for op in (["run"],["chat","start"]):
            p = subprocess.run([sys.executable, "-B", ROOT/"manage.py", *op, "--workflow", "impact-preview",
                                "--workflow", "feature", "--title", TITLE], capture_output=True, text=True)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("一次派单只能指定一个", p.stderr)
        self.assertFalse((self.state/"jobs").exists())

    @unittest.skipUnless(sys.platform=="darwin" and shutil.which("node") and os.getenv("POLYFLOW_TYPESCRIPT_PATH"),
                         "Requires the sandboxed TypeScript parser")
    def test_real_chain_and_real_dynamic_service_with_the_same_title(self):
        self.inspect.side_effect = self.original_inspect
        first = self.start()
        answer = first["handoff"]
        self.assertEqual(answer["phase"],"impact_preview",first)
        self.assertEqual(answer["impact"]["counts"], dict(update=3, add=5, keep=10))
        self.assertIn("退票｜线上复核",answer["reply"])
        self.assertIn("specs/refund.spec.ts:15",answer["reply"])
        self.assertIn('serviceLabel("expired", false, false)',answer["reply"])
        self.assertEqual(self.calls,["coordinator","coordinator","tester"])
        service = ROOT/"examples/task-graph/gallery-layers/ambiguous.txt"
        shutil.copyfile(service, self.workspace/"lib/service.ts")
        before = {p:p.read_bytes() for p in self.workspace.rglob("*") if p.is_file()}
        second = server.start_job(title=TITLE,workflow="impact-preview")
        stopped = second["handoff"]
        self.assertEqual(stopped["phase"],"impact_unresolved")
        self.assertIn("lib/service.ts",stopped["reply"])
        self.assertNotIn("layers",stopped["impact"])
        self.assertEqual(self.calls,["coordinator","coordinator","tester","coordinator"])
        for job in (first,second):
            self.assertFalse(list(Path(job["artifacts_dir"]).rglob("*.patch")))
        self.assertEqual(before, {p:p.read_bytes() for p in self.workspace.rglob("*") if p.is_file()})
        self.dev.assert_not_called()

    original_inspect = staticmethod(impact._inspect)
