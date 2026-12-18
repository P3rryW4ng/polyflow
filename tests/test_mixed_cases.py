"""A changed assertion and a new case must both fail on the previous source."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from common import WorkflowError

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    import rule_gap
    import rule_verify

PATH = "specs/refund.spec.ts"
HISTORY = """import { describe, expect, it } from 'vitest';
import { label } from '../lib/refund';
describe('票', () => {
  it('线上', () => {
    expect(label('web', true)).toBe('申请复核');
    expect(label('web', false)).toBe('已过期');
  });
  it('窗口', () => {
    expect(label('desk', false)).toBe('已过期');
  });
});
"""
EXACT = HISTORY.replace("'申请复核'", '"人工复核"').removesuffix("});\n") + """
  it("窗口取消", () => {
    expect(label("desk", true)).toBe("人工复核");
  });
});
"""


def row(line, title, channel, cancelled, expected):
    quote = (HISTORY if line < 11 else EXACT).splitlines()[line-1].strip()
    return dict(id=f"{PATH}:{line}", source=PATH, suite="票", title=title, line=line, quote=quote,
                args=[channel, cancelled], call=quote[7:quote.index(").toBe")], expected=expected)


class MixedCaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)/"before-development"
        runner = patch.object(rule_gap, "HistoryRunner")
        self.adapter = runner.start().return_value
        self.addCleanup(runner.stop)
        rows = [row(5, "线上", "web", True, "申请复核"), row(6, "线上", "web", False, "已过期"),
                row(9, "窗口", "desk", False, "已过期")]
        new = row(13, "窗口取消", "desk", True, "人工复核")
        after = EXACT.splitlines()[4].strip()
        self.rows = [dict(rows[0], quote=after, expected="人工复核"), *rows[1:], new]
        self.inventory = Mock(return_value=self.rows)
        inputs = {r["id"]: r["args"] for r in self.rows}
        outcomes = {r["id"]: dict(ref="answer-2" if r["args"][1] else "doc", expected=r["expected"])
                    for r in self.rows}
        decisions = [dict(case=r["id"], input=r["id"], before=r["expected"],
                          action="update" if i == 0 else "keep", ref=outcomes[r["id"]]["ref"],
                          after=outcomes[r["id"]]["expected"]) for i, r in enumerate(rows)]
        self.verdict = dict(outcomes=outcomes, decisions=decisions,
                            changes=[dict(source=PATH, line=5, before=rows[0]["quote"], after=after)],
                            additions=[dict(input=new["id"], title=new["title"], **outcomes[new["id"]])])
        self.groups = [(PATH, "票", title) for title in ("线上", "窗口", "窗口取消")]
        self.lines = [("specs/each.spec.ts", "", f"line-{r['line']}") for r in self.rows]
        self.data = dict(inputs=inputs, rows=rows, payload=dict(signature=dict(name="label")),
                         tests={PATH: (HISTORY.encode(), True)}, code={"lib/refund.ts": (b"old", False)},
                         cases={k[2]: k for k in self.groups[:2]}, binding={}, runner=None)
        self.red = dict(failed=[self.groups[0], self.groups[2]])
        self.each = dict(failed=[self.lines[0], self.lines[3]])

    def prove(self, replay=False):
        rule_gap.prove_gap(self.data, self.verdict, self.folder, self.inventory, replay=replay)

    def test_exact_patch_and_two_independent_measurements(self):
        run = self.adapter.run
        run.side_effect = [self.red, self.each]
        self.prove()
        self.inventory.assert_called_once_with(None, PATH, EXACT.encode())
        group, each = run.call_args_list
        self.assertEqual(group.args, (self.folder, self.data["code"], {PATH: (EXACT.encode(), True)},
                                      set(self.groups)))
        self.assertEqual(each.args[:2], (self.folder/"each", self.data["code"]))
        self.assertEqual(each.args[3], set(self.lines))
        isolated = each.args[2]["specs/each.spec.ts"][0].decode()
        for r in self.rows:
            self.assertIn(r["quote"], isolated)
        self.assertEqual(self.data["binding"], dict(before_development=self.red,
                                                   before_development_each=self.each))
        self.assertEqual(self.data["augmented"]["new_cases"], {self.groups[2]})
        self.assertEqual(self.data["augmented"]["rows"], self.rows)
        self.assertEqual(self.data["tests"][PATH][0], HISTORY.encode())
        self.assertEqual(self.data["rows"][0]["expected"], "申请复核")

    def test_replay_requires_both_original_measurements(self):
        self.adapter.replay.side_effect = [self.red, WorkflowError("缺少逐条证据")]
        with self.assertRaisesRegex(WorkflowError, "缺少逐条证据"):
            self.prove(replay=True)
        self.adapter.run.assert_not_called()
        self.assertEqual(self.data["binding"], {})
        self.assertNotIn("augmented", self.data)

    def test_rejects_missing_or_extra_failing_methods_and_lines(self):
        for keys, prior in ((self.groups, []), (self.lines, [self.red])):
            for failures in ([keys[0]], [keys[-1]], [keys[1], keys[-1]], keys):
                with self.subTest(failures=failures), self.assertRaises(WorkflowError):
                    self.adapter.run.side_effect = [*prior, dict(failed=failures)]
                    self.prove()
                self.assertNotIn("augmented", self.data)
                self.assertEqual(self.data["binding"], {})

    def test_rejects_inventory_drift_before_execution(self):
        changed, kept, other, new = self.rows
        for rows in ([changed, other, kept, new], [dict(changed, call="label('desk', true)"), kept, other, new],
                     [changed, dict(kept, expected="放宽"), other, new], [changed, kept, other],
                     [changed, kept, other, dict(new, args=["web", True])]):
            with self.subTest(rows=rows), self.assertRaises(WorkflowError):
                self.inventory.return_value = rows
                self.prove()
        self.adapter.run.assert_not_called()

    def test_rejects_weaker_or_unapproved_historical_edit(self):
        edit, = self.verdict["changes"]
        for after in (edit["after"].replace("toBe", "toContain"), edit["after"].replace("人工", "窗口")):
            with patch.dict(edit, after=after), self.assertRaises(WorkflowError):
                self.prove()
        with patch.dict(self.verdict["outcomes"][self.rows[0]["id"]], expected="其他"):
            with self.assertRaises(WorkflowError):
                self.prove()
        self.adapter.run.assert_not_called()
