import unittest

from common import WorkflowError
from property_testing import bind_cases, integer_cases, property_request


class IntegerCasesTests(unittest.TestCase):
    def test_default_sample_is_reproducible_and_varies_with_seed(self):
        values = integer_cases(0)
        self.assertEqual(len(values), 96)
        self.assertEqual(values, tuple(sorted(set(values))))
        self.assertTrue(all(type(value) is int for value in values))
        self.assertEqual((values[0], values[-1]), (0, 1023))
        self.assertNotEqual(values, integer_cases(1))
        self.assertEqual(values, integer_cases(0))

    def test_budget_limits_and_exhaustive_small_domains(self):
        self.assertEqual(integer_cases(0, maximum=1), (0, 1))
        self.assertEqual(integer_cases(1, maximum=6, budget=9), tuple(range(7)))
        self.assertEqual(integer_cases(2, maximum=17, budget=2), (0, 17))
        values = integer_cases(2**63 - 1, maximum=1_000_000, budget=4096)
        self.assertEqual(len(set(values)), 4096)
        self.assertEqual((values[0], values[-1]), (0, 1_000_000))

    def test_distinct_examples_and_endpoints_must_fit(self):
        examples = iter([53, 11, 53, 0, 100])
        self.assertEqual(integer_cases(3, maximum=100, budget=4, examples=examples),
                         (0, 11, 53, 100))
        with self.assertRaises(WorkflowError):
            integer_cases(3, maximum=100, budget=3, examples=[53, 11])

    def test_invalid_parameters(self):
        for name, invalid in (
            ("seed", (True, "5", -1, 2**63)),
            ("maximum", (True, 5.0, 0, 1_000_001)),
            ("budget", (False, 2.5, 1, 4097)),
            ("examples", (None, 5, [True], [2.0], [-1], [1024])),
        ):
            for value in invalid:
                with self.subTest(name=name, value=value), self.assertRaises(WorkflowError):
                    integer_cases(**{"seed": 0, name: value})


TEMPLATE = """import unittest

seen = []

class Days(unittest.TestCase):
    def test_weeks(self):
        for day in POLYFLOW_CASES:
            with self.subTest(day=day):
                seen.append(day)
                self.assertEqual(divmod(day, 7)[0], day // 7)
"""


def response(content=TEMPLATE):
    path = "tests/test_weeks.py"
    return dict(files=[dict(path=path, content=content)],
                cases=[dict(source=path, method_name="test_weeks", acceptance_ids=["A1"])])


class BindCasesTests(unittest.TestCase):
    def test_only_the_protocol_changes_the_tester_request(self):
        shared = dict(runner="python-unittest", role_contract="same",
                      observable_test_requests=["one public gap"], existing_tests=[])
        request = property_request(shared)
        protocol = request.pop("role_contract")
        self.assertEqual(shared, {**request, "role_contract": "same"})
        self.assertTrue(protocol.startswith("same"))
        self.assertIn("POLYFLOW_CASES", protocol)
        self.assertNotIn("1023", protocol)
        with self.assertRaises(WorkflowError):
            property_request({**shared, "runner": "node-test"})

    def test_bound_file_runs_every_value_and_preserves_metadata(self):
        original = response()
        values = (0, 6, 7, 15)
        bound = bind_cases(original, values)
        self.assertIsNot(bound, original)
        self.assertEqual(original, response())
        self.assertEqual(bound["cases"], original["cases"])
        file, = bound["files"]
        self.assertEqual(file["path"], original["files"][0]["path"])
        scope = {}
        exec(file["content"], scope)
        scope["Days"]("test_weeks").debug()
        self.assertEqual(scope["seen"], list(values))

    def test_requires_one_test_file(self):
        for files in ([], response()["files"] * 2, [{}], [None]):
            with self.subTest(files=files), self.assertRaises(WorkflowError):
                bind_cases({**response(), "files": files}, (0, 1))

    def test_requires_unmodified_cases_loop_and_subtests(self):
        for source in (
            TEMPLATE.replace("for day in POLYFLOW_CASES:", "day = 1\n        if True:"),
            TEMPLATE.replace("with self.subTest(day=day):", "if day >= 0:"),
            "POLYFLOW_CASES = (1,)\n" + TEMPLATE,
            TEMPLATE.replace("POLYFLOW_CASES", "POLYFLOW_CASES[:1]"),
            TEMPLATE.replace("seen.append(day)", "break"),
            TEMPLATE.replace("seen.append(day)", "continue"),
            TEMPLATE.replace("seen.append(day)", "return"),
            TEMPLATE.replace("test_weeks(self)", "test_weeks(self, POLYFLOW_CASES=())"),
        ):
            with self.subTest(source=source), self.assertRaises(WorkflowError):
                bind_cases(response(source), (0, 1))

    def test_rejects_invalid_values(self):
        for values in ((), (1, 1), (0, True), (-1, 0), (2, 1), (0, 1.5)):
            with self.subTest(values=values), self.assertRaises(WorkflowError):
                bind_cases(response(), values)


if __name__ == "__main__":
    unittest.main()
