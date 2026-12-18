"""Confirmed line edits, exact additions and independent per-assertion copies."""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from common import WorkflowError, snapshot_digest
import impact_preview
import impact_suite
import typescript_history
import typescript_trace as trace

FIXTURE = Path(__file__).resolve().parents[1] / "examples/task-graph/gallery-layers"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")


def contract(quote):
    return dict(acceptance=[dict(id="A", evidence=[dict(ref="chat", quote=quote)])], questions=[])


class ConfirmedSuiteTests(unittest.TestCase):
    def setUp(self):
        flag = dict(name="on", values=[False, True])
        steps = {"core.ts":dict(name="read", parameters=[flag]),
                 "view.ts":dict(name="show", parameters=[flag], prefix=">>", specifier="./core",
                                imported="read", args=[{"not":"on"}])}
        self.steps = steps
        self.enterContext(patch.object(trace, "parse", return_value=steps))
        self.runner = SimpleNamespace(plan=dict(production_files=list(steps), test_files=["a.test.ts","b.spec.ts"]))
        self.files = {path:(b"frozen", False) for path in steps}
        before = "expect(show(true)).toBe( '>>old' );"
        keep = 'expect(show(false)).toBe(">>keep");'
        self.files["a.test.ts"] = (
            f"\ufeffdescribe('a', () => {{\r\n  it('both', () => {{\r\n    {before}\r\n    {keep}\r\n  }});\r\n}});".encode(), True)
        self.files["b.spec.ts"] = (b"describe('b', () => {\n  it('one', () => {\n"
                                   b"    expect(read(true)).toBe('keep');\n  });\n});\n", False)
        one = dict(file="a.test.ts", line=3, quote=before, title="both", suite="a", entry="view.ts",
                   function="show", args=[True], input="i1", core_args=[False], expected=">>old")
        two = dict(one, line=4, quote=keep, args=[False], input="i2", core_args=[True], expected=">>keep")
        three = dict(two, file="b.spec.ts", line=3, quote="expect(read(true)).toBe('keep');",
                     title="one", suite="b", entry="core.ts", function="read", args=[True], expected="keep")
        self.rows = [one, two, three]
        self.after = [dict(one, quote=before.replace("old", "new"), expected=">>new"), two.copy(), three.copy(),
                      dict(three, line=7, quote='expect(read(false)).toBe("new");', title="missing",
                           args=[False], input="i1", core_args=[False], expected="new")]
        self.inventory = self.enterContext(patch.object(typescript_history, "inventory"))
        self.contract = contract("关闭时改为「new」。")
        scope = dict(changes=[dict(input="i1", expected="new", acceptance="A")], questions=[])
        plan = dict(update=["h1"], keep=["h2","h3"], add=[dict(function="read",input="i1")],
                    outputs=scope["changes"], questions=[])
        checked = impact_preview.reconcile(steps, *trace.resolve(steps), dict(h1=one,h2=two,h3=three),
                                           self.contract, scope, plan)
        self.preview = dict(checked, phase="impact_preview", snapshot=snapshot_digest(self.files))
        self.update = dict(file="a.test.ts", line=3, input="i1", expected=">>new")
        self.add = dict(function="read", args=["false"], input="i1", title="missing", expected="new")
        self.rooms = Mock()

    def propose(self, **changes):
        self.inventory.side_effect = [self.rows, self.after]
        answer = dict(update=[self.update], add=[self.add], questions=[])
        self.rooms.call.return_value = answer | changes
        return impact_suite.propose(self.runner, self.files, self.preview, self.contract, self.rooms)

    def test_only_authorized_literal_and_new_exact_method_change(self):
        frozen = self.files.copy()
        tests, meta = self.propose()
        self.assertEqual(self.files, frozen)
        self.assertEqual(tests["a.test.ts"], (frozen["a.test.ts"][0].replace(b">>old", b">>new"), True))
        self.assertEqual(tests["b.spec.ts"], (frozen["b.spec.ts"][0][:-4] +
            b'\n  it("missing", () => {\n    expect(read(false)).toBe("new");\n  });\n});\n', False))
        self.assertEqual(set(tests), set(self.runner.plan["test_files"]))
        self.assertEqual(self.inventory.call_args.args[1], frozen | tests)
        role, docs, schema = self.rooms.call.call_args.args
        self.assertEqual((role, schema), ("tester", impact_suite.PROPOSAL))
        self.assertEqual(docs["confirmed"]["add"][0]["args"], ["false"])
        self.assertEqual(docs["history"], self.rows)
        self.assertEqual(meta["counts"], dict(update=1,keep=2,add=1))
        self.assertEqual([r["acceptance"] for r in meta["assertions"]], ["A","","","A"])
        self.assertEqual([r["action"] for r in meta["assertions"]], ["update","keep","keep","add"])
        split = impact_suite.split_suite(json.loads(json.dumps(meta)))
        for row in meta["assertions"]:
            source = split[row["file"]][0].decode()
            self.assertEqual(source.count(row["quote"]), 1)
            self.assertIn(f'it("{row["split_title"]}"', source)
        self.assertEqual(split["a.test.ts"][0].count(b"  it("), 2)

    def test_rejects_wrong_or_missing_edits_and_arbitrary_code(self):
        for change in (dict(update=[]), dict(update=[self.update]*2), dict(questions=["待确认"]),
                       dict(files=[]), dict(update=[dict(self.update, matcher="toContain")]),
                       dict(update=[dict(self.update, line=4)]), dict(update=[dict(self.update, file="core.ts")]),
                       dict(update=[dict(self.update, input="i2")]), dict(update=[dict(self.update, expected="new")])):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                self.propose(**change)

    def test_rejects_wrong_caller_arguments_target_and_duplicate_cases(self):
        for new in ([], [self.add]*2, [dict(self.add, title="one")], [dict(self.add, title=" \n ")],
                    [dict(self.add, args=[False])], [dict(self.add, args=["true"])],
                    [dict(self.add, input="i2")], [dict(self.add, function="show")],
                    [dict(self.add, expected="ne")]):
            with self.subTest(add=new), self.assertRaises(WorkflowError):
                self.propose(add=new)

    def test_same_entry_across_files_preserves_duplicates_and_only_adds_one_case(self):
        self.files["c.spec.ts"] = self.files["b.spec.ts"]
        self.runner.plan["test_files"].append("c.spec.ts")
        self.rows.append(dict(self.rows[-1], file="c.spec.ts"))
        self.after.append(self.rows[-1].copy())
        self.preview["snapshot"] = snapshot_digest(self.files)
        core = self.preview["layers"][-1]["decisions"]
        core.insert(1, dict(core[0], file="c.spec.ts"))
        self.preview["counts"]["keep"] += 1
        tests, meta = self.propose()
        self.assertNotIn("c.spec.ts", tests)
        self.assertEqual(set(impact_suite.split_suite(meta)), set(self.runner.plan["test_files"]))
        self.assertEqual([r["file"] for r in meta["assertions"] if r["action"] == "add"], ["b.spec.ts"])

    def test_missing_entry_file_cannot_be_replaced_by_a_different_test_import(self):
        self.files.pop("b.spec.ts")
        self.runner.plan["test_files"].remove("b.spec.ts")
        self.rows.pop()
        scope = dict(changes=self.preview["changes"], questions=[])
        plan = dict(update=["h1"], keep=["h2"], add=[dict(function="read",input="i1")],
                    outputs=scope["changes"], questions=[])
        checked = impact_preview.reconcile(self.steps, *trace.resolve(self.steps),
            dict(h1=self.rows[0], h2=self.rows[1]), self.contract, scope, plan)
        self.preview = dict(checked, phase="impact_preview", snapshot=snapshot_digest(self.files))
        with self.assertRaisesRegex(WorkflowError, "直接测试文件"):
            self.propose()
        self.rooms.call.assert_not_called()

    def test_tampered_or_unresolved_preview_stops_before_tester(self):
        for changes in (dict(phase="impact_unresolved"), dict(snapshot="stale"), dict(counts={}),
                        dict(changes=[]), dict(layers=self.preview["layers"][1:])):
            with self.subTest(change=changes), patch.dict(self.preview, changes), self.assertRaises(WorkflowError):
                self.propose()
        original = self.preview["layers"][0]["decisions"][0]
        for changes in (dict(args=[1]), dict(old="wrong"), dict(expected="new"), dict(line=4), dict(action="keep")):
            with self.subTest(change=changes), patch.dict(original, changes), self.assertRaises(WorkflowError):
                self.propose()
        self.contract = contract("关闭时改为「newer」。")
        with self.assertRaises(WorkflowError):
            self.propose()
        self.rooms.call.assert_not_called()

    def test_reparse_checks_unmodified_history_and_new_case_independently(self):
        for index, change in ((0, dict(quote="expect(show(true)).toContain('new');")),
                              (1, dict(title="moved")), (2, dict(line=4)), (3, dict(args=[True]))):
            with self.subTest(change=change), patch.dict(self.after[index], change), self.assertRaises(WorkflowError):
                self.propose()
        self.after.pop()
        with self.assertRaises(WorkflowError):
            self.propose()

    def test_escaping_preserves_existing_single_quote_delimiter(self):
        before = r"expect(show(true)).toBe('it\'s old');"
        self.assertEqual(impact_suite._replace(before, "it's \\new"),
                         r"expect(show(true)).toBe('it\'s \\new');")


@unittest.skipUnless(sys.platform == "darwin" and NODE and TYPESCRIPT, "Needs macOS sandbox-exec and TypeScript")
class CompilerSuiteTests(unittest.TestCase):
    def test_five_layers_keep_six_methods_add_five_and_split_all_eighteen_assertions(self):
        files = {p.relative_to(FIXTURE).as_posix():(p.read_bytes(), False)
                 for folder in ("lib", "specs") for p in (FIXTURE / folder).glob("*.ts")}
        sources = {p:v for p,v in files.items() if p.startswith("lib/")}
        runner = SimpleNamespace(node=Path(NODE).resolve(), dependencies=Path(TYPESCRIPT).resolve().parent,
            plan=dict(production_files=list(sources), test_files=sorted(files.keys() - sources.keys())))
        agreement = contract("取消场次，过期未核销票线上显示「线上复核」，窗口显示「窗口复核」。")
        changes = [dict(input=tag, expected=value, acceptance="A")
                   for tag, value in (("i6","线上复核"),("i12","窗口复核"))]
        approval = Mock()
        approval.call.side_effect = [
            dict(changes=changes, questions=[]),
            dict(outputs=changes, questions=[], update=["h1","h5","h10"],
                 keep=[f"h{i}" for i in range(1,14) if i not in (1,5,10)],
                 add=[dict(function=name, input=tag) for name,tag in (
                     ("buttonText","i6"), ("serviceLabel","i6"), ("serviceLabel","i12"),
                     ("lookupLabel","i6"), ("refundLabel","i12"))])]
        plan = impact_preview._inspect(runner, files, approval, agreement)
        preview = dict(plan, phase="impact_preview", snapshot=snapshot_digest(files))

        def tester(role, docs, schema):
            result = deepcopy(docs["confirmed"])
            for item in result["add"]:
                item["title"] = '取消场次 "过期" ' + item["input"]
            return dict(result, questions=[])

        tests, meta = impact_suite.propose(runner, files, preview, agreement, SimpleNamespace(call=tester))
        self.assertEqual(meta["counts"], dict(update=3, keep=10, add=5))
        self.assertEqual(len({(r["file"],r["title"]) for r in meta["assertions"]}), 11)
        self.assertEqual(tests["specs/page.spec.ts"][0],
                         files["specs/page.spec.ts"][0].replace("申请复核".encode(), "线上复核".encode()))
        split = impact_suite.split_suite(meta)
        rows = typescript_history.inventory(runner, split, *trace.resolve(trace.parse(runner, sources)))
        self.assertEqual(len(rows), 18)
        self.assertEqual([(r["file"], r["title"], r["suite"], r["quote"]) for r in rows],
                         [(r["file"], r["split_title"], r["suite"], r["quote"]) for r in meta["assertions"]])
