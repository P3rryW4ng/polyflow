"""A compatibility check must come from the request and be visible in the delivered suite."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from common import WorkflowError, snapshot_digest
import compatibility
import impact_preview
import impact_suite
from intake import read_requirement
from providers import check_shape
import typescript_history
import typescript_trace as trace


CHANGE = "取消场次，过期未核销票线上显示「线上复核」，窗口显示「窗口复核」。"
PRESERVE = "历史订单的渠道为 null 时，取消场次的过期未核销票仍显示「申请复核」。"
TITLE = CHANGE + PRESERVE
ARGS = [None, "expired", True]
CORE = "lib/refund.ts"
SPEC = "specs/refund.spec.ts"
FIXTURE = Path(__file__).resolve().parents[1] / "examples/task-graph/gallery-layers"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")


def contract():
    return dict(acceptance=[dict(id=ref, evidence=[dict(ref="chat", quote=text)])
                            for ref, text in (("A", CHANGE), ("B", PRESERVE))])


def chat(text=TITLE):
    return [dict(segments=[dict(id="chat", text=text)])]


def attachment(agreement):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        path = root/"需求.md"
        path.write_text(CHANGE + "\n\n" + PRESERVE)
        doc = read_requirement(path, root)
    for row, segment in zip(agreement["acceptance"], doc["segments"], strict=True):
        row["evidence"][0]["ref"] = segment["id"]
    return doc


def proposal(**changes):
    return dict(dict(function="refundLabel", arguments_json=json.dumps(ARGS), expected="申请复核",
                     acceptance="B", quote=PRESERVE, reason="原渠道只声明了线上和窗口两种。"), **changes)


def history_row(*args, expected="申请复核"):
    tag = typescript_history.legacy_tag(args) if None in args else "i6"
    return dict(entry=CORE, input=tag, args=list(args), expected=expected)


class QualificationTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(layers=[dict(file=CORE, function="refundLabel")],
                         parameters=["channel", "status", "cancelled"],
                         changes=[dict(core_args=[c, "expired", True]) for c in ("web", "desk")],
                         counts=dict(update=3, keep=10, add=5))
        self.history = {"h1": history_row("web", "expired", True)}
        self.contract = contract()
        self.left = [proposal()]
        self.right = [proposal(action="add", reason="旧测试有相同文案但实参不同。")]

    def qualify(self, title=TITLE, *, requirements=None):
        compatibility.qualify(self.plan, self.history, self.contract, chat(title) if requirements is None else requirements,
                              dict(compatibility=self.left), dict(compatibility=self.right))

    def test_attachment_only_rule_requires_the_exact_segment_and_catches_omissions(self):
        doc = attachment(self.contract)
        first, second = doc["segments"]
        self.assertTrue(second["id"].endswith("#L3"))
        cite = self.contract["acceptance"][1]["evidence"][0]
        with patch.dict(cite, ref=first["id"]), self.assertRaises(WorkflowError):
            self.qualify(requirements=[doc])
        with patch.dict(cite, quote="伪造前文。" + PRESERVE), self.assertRaises(WorkflowError):
            self.qualify(requirements=[doc])
        with self.assertRaises(WorkflowError):
            self.qualify(requirements=[doc, *chat("其他渠道为 null 时显示「其他」。")])
        with self.assertRaises(WorkflowError):
            self.qualify(requirements=[dict(segments=[dict(second, text="历史订单的渠道为 null 时，"),
                                                      dict(id="another", text="仍显示「申请复核」。")])])
        with self.assertRaisesRegex(WorkflowError, "原文涉及"):
            compatibility.qualify(self.plan, self.history, self.contract, [doc],
                                  dict(compatibility=[]), dict(compatibility=[]))
        self.qualify(requirements=[doc])
        self.assertEqual(self.plan["counts"]["add"], 6)

    def test_preview_and_delivery_replay_the_same_attachment_without_a_chat_title(self):
        doc = attachment(self.contract)
        params = [dict(name=name, values=values) for name, values in
                  (("channel", ["web","desk"]), ("status", ["expired"]), ("cancelled", [True]))]
        steps = {CORE:dict(name="refundLabel", parameters=params)}
        files = {CORE:(b"source", False), "package.json":(b"{}", False)}
        runner = SimpleNamespace(plan=dict(production_files=[CORE], test_files=[SPEC]))
        history = [dict(history_row("web", "expired", True), file=SPEC, line=3, input="i1")]
        changes = [dict(input=tag, acceptance="A", expected=text)
                   for tag, text in (("i1","线上复核"), ("i2","窗口复核"))]
        rooms = Mock()
        rooms.call.side_effect = [
            dict(changes=changes, questions=[], compatibility=self.left),
            dict(outputs=changes, questions=[], compatibility=self.right, update=["h1"], keep=[],
                 add=[dict(function="refundLabel", input="i2")])]
        with patch.object(trace, "parse", return_value=steps), patch.object(typescript_history, "inventory", return_value=history):
            plan = impact_preview._inspect(runner, files, rooms, self.contract, [doc])
            for call in rooms.call.call_args_list:
                self.assertEqual(call.args[1]["request_segments"], doc["segments"])
            self.assertEqual(plan["changes"][0]["source"], doc["segments"][0]["id"])
            self.assertEqual(plan["counts"], dict(update=1, keep=0, add=2))
            preview = dict(plan, phase="impact_preview", snapshot=snapshot_digest(files))
            impact_suite._baseline(runner, files, preview, self.contract, [doc])
            del preview["compatibility"]
            preview["counts"]["add"] -= 1
            with self.assertRaisesRegex(WorkflowError, "原文涉及"):
                impact_suite._baseline(runner, files, preview, self.contract, [doc])

    def test_matching_text_is_not_matching_coverage(self):
        self.history["h2"] = history_row(None, "expired", False)
        self.qualify()
        self.assertEqual(self.plan["counts"], dict(update=3, keep=10, add=6))
        self.assertEqual(self.plan["compatibility"]["case"],
                         dict(file=CORE, function="refundLabel", args=ARGS, expected="申请复核"))

    def test_every_existing_assertion_must_match_the_preservation_rule(self):
        self.history.update(h2=history_row(*ARGS), h3=history_row(*ARGS, expected="窗口复核"))
        self.right = [proposal(action="keep")]
        with self.assertRaises(WorkflowError):
            self.qualify()
        self.history["h3"] = history_row(*ARGS)
        self.right = [proposal(action="add")]
        with self.assertRaises(WorkflowError):
            self.qualify()
        self.right = [proposal(action="keep")]
        self.qualify()
        self.assertEqual(self.plan["counts"]["add"], 5)

    def test_silence_is_only_valid_if_no_preservation_rule_needs_resolution(self):
        self.left = []
        with self.assertRaises(WorkflowError):
            self.qualify()
        self.right = []
        with self.assertRaises(WorkflowError):
            self.qualify()
        self.qualify(CHANGE)
        self.assertNotIn("compatibility", self.plan)

    def test_disagreement_and_missing_or_contradictory_citations_stop_the_plan(self):
        for changes in (dict(expected="窗口复核"), dict(arguments_json='[null,"expired",false]'),
                        dict(quote="申请复核"), dict(reason=" "), dict(acceptance="A"), dict(action="keep")):
            with self.subTest(changes=changes), patch.dict(self.right[0], changes), self.assertRaises(WorkflowError):
                self.qualify()
        for title in (CHANGE, TITLE + "渠道为 null 时改为「窗口复核」。"):
            with self.subTest(title=title), self.assertRaises(WorkflowError):
                self.qualify(title)
        self.contract["acceptance"][1]["evidence"][0]["ref"] = "standard"
        with self.assertRaises(WorkflowError):
            self.qualify()
        self.assertNotIn("compatibility", self.plan)
        self.assertEqual(self.plan["counts"]["add"], 5)

    def test_even_unanimous_proposals_need_one_missing_enum_and_matching_other_values(self):
        for raw in ('["null","expired",true]', '[null,"expired","true"]', '[null,"expired",1]',
                    '[null,"expired",false]', '[null,null,true]', '[null]', "not JSON"):
            with self.subTest(raw=raw), self.assertRaises(WorkflowError):
                self.left = [proposal(arguments_json=raw)]
                self.right = [proposal(arguments_json=raw, action="add")]
                self.qualify()
        self.plan["changes"] = [dict(core_args=["web", "expired", flag]) for flag in (True, False)]
        self.left = [proposal(arguments_json='["web", "expired", null]')]
        self.right = [dict(self.left[0], action="add")]
        with self.assertRaises(WorkflowError):
            self.qualify()


@unittest.skipUnless(sys.platform == "darwin" and NODE and TYPESCRIPT, "Needs macOS sandbox-exec and TypeScript")
class CompatibilitySuiteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sources = [CORE, "lib/repository.ts"]
        tests = [SPEC, "specs/repository.spec.ts"]
        cls.files = {p: ((FIXTURE / p).read_bytes(), False) for p in sources + tests}
        cls.files["package.json"] = (b'{"name":"gallery"}', False)
        cls.runner = SimpleNamespace(node=Path(NODE).resolve(), dependencies=Path(TYPESCRIPT).resolve().parent,
                                     plan=dict(production_files=sources, test_files=tests))

    def preview(self, files, action="add"):
        changes = [dict(input=tag, expected=value, acceptance="A")
                   for tag, value in (("i6", "线上复核"), ("i12", "窗口复核"))]
        def answer(role, docs, schema):
            self.assertEqual(docs["request_segments"], chat()[0]["segments"])
            if role == "coordinator":
                reply = dict(questions=[], changes=changes, compatibility=[proposal()])
            else:
                self.assertEqual(role, "tester")
                self.assertNotIn("compatibility", docs)
                self.assertNotIn("changes", docs)
                self.assertIn(CORE, docs["sources"])
                history = docs["history"]
                updates = [k for k, row in history.items() if row["input"] in ("i6", "i12")]
                reply = dict(questions=[], outputs=[dict(input=c["input"], expected=c["expected"]) for c in changes],
                             update=updates, keep=[k for k in history if k not in updates],
                             add=[dict(function="refundLabel", input="i12"), dict(function="lookupLabel", input="i6")],
                             compatibility=[proposal(action=action, reason="对照历史调用路径和参数。")])
            self.assertTrue(check_shape(schema, reply))
            return reply
        result = impact_preview._inspect(self.runner, files, SimpleNamespace(call=answer), contract(), chat())
        return dict(result, phase="impact_preview", snapshot=snapshot_digest(files))

    def propose(self, files, preview):
        def deliver(role, docs, schema):
            self.assertEqual(role, "tester")
            reply = deepcopy(docs["confirmed"])
            for row in reply["add"]:
                row["title"] = "补建 " + row["input"]
            return dict(reply, questions=[])
        return impact_suite.propose(self.runner, files, preview, contract(), SimpleNamespace(call=deliver), requirements=chat())

    def test_unregistered_gap_is_delivered_once_and_on_next_preview_is_kept(self):
        files = self.files.copy()
        preview = self.preview(files)
        self.assertEqual(preview["counts"], dict(update=2, keep=7, add=3))
        self.assertIn('refundLabel(null, "expired", true)', "\n".join(impact_preview._summary(preview)))
        tests, meta = self.propose(files, preview)
        self.assertEqual(set(tests), {SPEC, "specs/repository.spec.ts"})
        row, = [r for r in meta["assertions"] if r.get("compatibility")]
        self.assertEqual((row["action"], row["acceptance"], row["args"]), ("add", "B", ARGS))
        self.assertEqual(row["quote"], 'expect(refundLabel(null!, "expired", true)).toBe("申请复核");')
        self.assertEqual(impact_suite.split_suite(meta)[SPEC][0].decode().count(row["quote"]), 1)
        self.assertEqual(self.files, files)
        # Rebuild a baseline with only the discovered regression test, no business update yet.
        body = files[SPEC][0].decode()
        method = impact_suite._method(row["title"], row["quote"])
        files[SPEC] = (body.removesuffix("});\n") + method + "});\n").encode(), False
        covered = self.preview(files, action="keep")
        self.assertEqual(covered["counts"], dict(update=2, keep=8, add=2))
        tests, meta = self.propose(files, covered)
        self.assertEqual(tests[SPEC][0].decode().count(row["quote"]), 1)
        kept, = [r for r in meta["assertions"] if r.get("compatibility")]
        self.assertEqual((kept["action"], kept["acceptance"]), ("keep", "B"))

    def test_tampered_exception_cannot_reach_the_delivery_role(self):
        preview = self.preview(self.files)
        sources = {p: self.files[p] for p in self.runner.plan["production_files"]}
        steps = trace.parse(self.runner, sources)
        rows = typescript_history.inventory(self.runner, self.files, *trace.resolve(steps))
        rooms = Mock()
        with patch.object(trace, "parse", return_value=steps), patch.object(typescript_history, "inventory", return_value=rows):
            for key, value in (("input", "i6"), ("case", dict(preview["compatibility"]["case"], args=["null", "expired", True])),
                               ("assessment", proposal(action="keep")), ("scope", proposal(acceptance="A"))):
                with self.subTest(key=key), patch.dict(preview["compatibility"], {key: value}), self.assertRaises(WorkflowError):
                    impact_suite.propose(self.runner, self.files, preview, contract(), rooms, requirements=chat())
            del preview["compatibility"]
            preview["counts"]["add"] -= 1
            with self.assertRaises(WorkflowError):
                impact_suite.propose(self.runner, self.files, preview, contract(), rooms, requirements=chat())
        rooms.call.assert_not_called()
