import unittest

from business_boundaries import schedule, validated
from common import WorkflowError
from property_testing import integer_cases


SOURCE = "src/label.py"
GUARD = "if days >= 18:"
CODE = f"def render(days):\n    {GUARD}\n        return 'late'\n    return 'ok'\n"
POLICY = dict(source="policy.md", quote="从第 18 天起显示 late")
OLD_TEST = dict(source="tests/test_label.py", quote="assert render(18) == 'late'")
DOCUMENTS = {SOURCE: CODE, POLICY["source"]: POLICY["quote"] + "。\n",
             OLD_TEST["source"]: "def test_label():\n    " + OLD_TEST["quote"] + "\n"}
FINDING = dict(value=18, op=">=", source=SOURCE, condition=GUARD,
               reason="第 18 天开始显示 late，旧测试缺少前一天。", references=[POLICY])


class BoundaryEvidenceTests(unittest.TestCase):
    def test_literal_and_module_constant_point_to_the_comparison(self):
        self.assertEqual(validated(DOCUMENTS, []), [])
        self.assertEqual(validated(DOCUMENTS, [FINDING]), [dict(FINDING, line=2)])
        guard = "if days >= LIMIT:"
        code = "LIMIT = 18\n\n" + CODE.replace(GUARD, guard)
        finding = dict(FINDING, condition=guard, references=[OLD_TEST])
        self.assertEqual(validated({**DOCUMENTS, SOURCE: code}, [finding]), [dict(finding, line=4)])
        for ambiguous in ("LIMIT = 17\n" + code, code + "from config import LIMIT\n",
                          code.replace("render(days)", "render(days, *, LIMIT=17)")):
            with self.subTest(code=ambiguous), self.assertRaises(WorkflowError):
                validated({**DOCUMENTS, SOURCE: ambiguous}, [finding])

    def test_every_quote_must_match_its_source_and_one_must_be_external(self):
        for refs in ([], [dict(source=SOURCE, quote=GUARD)],
                     [dict(POLICY, source="absent.md")], [dict(POLICY, quote="")],
                     [POLICY, dict(OLD_TEST, quote=POLICY["quote"])]):
            with self.subTest(refs=refs), self.assertRaises(WorkflowError):
                validated(DOCUMENTS, [dict(FINDING, references=refs)])

    def test_rejects_wrong_source_incomplete_condition_mismatch_and_duplicate(self):
        docs = {**DOCUMENTS, "tests/copy.py": CODE}
        for change in (dict(source="tests/copy.py"), dict(source="src/unknown.py"),
                       dict(condition="days >= 18"), dict(value=19), dict(op=">"), dict(reason=" ")):
            with self.subTest(change=change), self.assertRaises(WorkflowError):
                validated(docs, [dict(FINDING, **change)])
        with self.assertRaises(WorkflowError):
            validated(docs, [FINDING, dict(FINDING, references=[OLD_TEST])])

    def test_matching_text_alone_does_not_prove_a_direct_integer_comparison(self):
        for code, guard, value in (
            (CODE.replace("render", "other"), GUARD, 18),
            (CODE, "if days + 1 >= 18:", 18),
            (CODE, "if days >= -1:", -1),
            (CODE, "if days >= True:", 1),
            (CODE, "if days >= 1:", True),
        ):
            with self.subTest(guard=guard, value=value), self.assertRaises(WorkflowError):
                validated({**DOCUMENTS, SOURCE: code.replace(GUARD, guard)},
                          [dict(FINDING, condition=guard, value=value)])


def rules_for(*comparisons):
    findings = []
    for op, n in comparisons:
        reason = f"当 days {op} {n} 时显示 late。"
        findings.append(dict(FINDING, op=op, value=n, condition=f"if days {op} {n}:",
                             reason=reason, references=[dict(source="policy.md", quote=reason)]))
    body = "".join(f"    {item['condition']}\n        return 'late'\n" for item in findings)
    policy = "\n".join(item["reason"] for item in findings)
    return validated({"policy.md": policy, SOURCE: "def render(days):\n" + body}, findings)


class BoundaryScheduleTests(unittest.TestCase):
    def test_only_missing_points_replace_samples(self):
        base = integer_cases(0)
        self.assertEqual(schedule(0, []), base)
        rules = validated(DOCUMENTS, [FINDING])
        values = schedule(0, rules)
        self.assertEqual(values, schedule(0, rules))
        self.assertNotEqual(values, schedule(1, rules))
        self.assertEqual(values, tuple(sorted(set(values))))
        self.assertEqual(len(values), len(base))
        self.assertEqual((values[0], values[-1]), (0, 1023))
        required = {17, 18, 19}
        self.assertTrue(required <= set(values))
        self.assertEqual(set(values) - set(base), required - set(base))

    def test_strict_operators_add_one_more_point_on_the_matching_side(self):
        for op, expected in (("==", (17, 18, 19)), (">=", (17, 18, 19)), ("<=", (17, 18, 19)),
                             (">", (17, 18, 19, 20)), ("<", (16, 17, 18, 19))):
            with self.subTest(op=op):
                rules = rules_for((op, 18))
                budget = len(expected) + 2
                self.assertEqual(schedule(3, rules, maximum=40, budget=budget), (0, *expected, 40))
                with self.assertRaises(WorkflowError):
                    schedule(3, rules, maximum=40, budget=budget - 1)

    def test_clip_and_deduplicate_overlapping_neighbours_before_counting(self):
        rules = rules_for(("<", 1), ("==", 2), (">", 9))
        self.assertEqual(schedule(4, rules, maximum=10, budget=7), (0, 1, 2, 3, 8, 9, 10))


if __name__ == "__main__":
    unittest.main()
