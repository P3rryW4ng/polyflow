import unittest

from common import WorkflowError
from schedule_decision import decision


OLD_LIMIT = 84
VAGUE = "备货天数过长时，将整条提示改为「发货时间待确认」。"


def rule(days):
    return f"只有备货天数超过 {days} 天时，才将整条提示改为「发货时间待确认」。"


def sources(policy, answer=None):
    text = "本次延长排产确认期限。" + policy
    docs = [dict(name="policy.md", segments=[dict(id="p1", text=text)])]
    if answer is not None:
        docs.append(dict(name="用户答复 1", segments=[dict(id="answer-1", text=answer)]))
    return docs


def contract(quote, ref="p1", verification="test"):
    evidence = [dict(ref=ref, quote=quote)] if quote is not None else []
    return dict(questions=[], acceptance=[dict(id="A1", verification=verification, evidence=evidence)])


class ScheduleDecisionTests(unittest.TestCase):
    def test_quoted_policy_sets_the_new_limit(self):
        for days in (90, 113):
            with self.subTest(days=days):
                quote = rule(days)
                result = decision(sources(quote), contract(quote), OLD_LIMIT)
                self.assertEqual(result["status"], "resolved")
                self.assertEqual(result["limit"], days)
                self.assertEqual(result["ref"], "p1")

    def test_pending_question_leaves_the_limit_unset(self):
        pending = dict(questions=["备货天数超过多少天时显示「发货时间待确认」？"], acceptance=[])
        result = decision(sources(VAGUE), pending, OLD_LIMIT)
        self.assertEqual(result["status"], "needs_clarification")
        self.assertNotIn("limit", result)

    def test_vague_policy_cannot_authorize_a_limit_without_clarification(self):
        for draft in (dict(questions=[], acceptance=[]), contract(VAGUE), contract(rule(OLD_LIMIT))):
            with self.subTest(draft=draft), self.assertRaises(WorkflowError):
                decision(sources(VAGUE), draft, OLD_LIMIT)

    def test_repeating_the_old_limit_cannot_fulfill_an_extension(self):
        unchanged = rule(OLD_LIMIT)
        with self.assertRaises(WorkflowError):
            decision(sources(unchanged), contract(unchanged), OLD_LIMIT)

    def test_quoting_one_of_two_conflicting_limits_cannot_resolve_them(self):
        with self.assertRaises(WorkflowError):
            decision(sources(rule(90) + rule(113)), contract(rule(90)), OLD_LIMIT)

    def test_clarification_must_be_attributed_to_the_answer(self):
        for days in (95, 102):
            with self.subTest(days=days):
                answer = f"备货天数超过 {days} 天时，显示「发货时间待确认」。"
                draft = contract(answer, ref="answer-1")
                result = decision(sources(VAGUE, answer), draft, OLD_LIMIT)
                self.assertEqual(result["status"], "resolved")
                self.assertEqual(result["limit"], days)
                self.assertEqual(result["ref"], "answer-1")

    def test_answer_cannot_be_omitted_or_quoted_as_the_original_policy(self):
        answer = "备货天数超过 95 天时，显示「发货时间待确认」。"
        for draft in (contract(VAGUE), contract(answer, ref="p1")):
            with self.subTest(draft=draft), self.assertRaises(WorkflowError):
                decision(sources(VAGUE, answer), draft, OLD_LIMIT)

    def test_explicit_limit_needs_a_complete_exact_quote_in_a_testable_clause(self):
        policy = rule(90)
        for draft in (contract(None), contract("90"), contract("备货天数超过 90 天"),
                      contract(rule(OLD_LIMIT)), contract(policy.replace("超过", "达到")),
                      contract(policy, ref="missing"), contract(policy, verification="review")):
            with self.subTest(draft=draft), self.assertRaises(WorkflowError):
                decision(sources(policy), draft, OLD_LIMIT)


if __name__ == "__main__":
    unittest.main()
