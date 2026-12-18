"""Only complete, comparable runs with genuine assertion failures count."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import WorkflowError, canonical, read
from mutation_testing import (Mutation, additions, checked_cases, compare, measure,
                              tester_request, variants)


SOURCE = {"src/label.py": (b"values = [0, 3]", False)}
TESTS = {"tests/test_label.py": (b"""import unittest
import label

class Labels(unittest.TestCase):
    def check_value(self, index):
        self.assertGreaterEqual(label.values[index], 0)

    def test_days(self):
        for index in (0, 1):
            with self.subTest(index=index):
                self.check_value(index)
""", False)}


def change(key, body):
    return Mutation(key, "src/label.py", body, "A1", "Keep zero and three.")


class MutationTests(unittest.TestCase):
    def test_tester_only_gets_the_gap_and_cannot_overwrite_the_original(self):
        project = dict(profile="python-unittest", test_roots=["tests"], test_files=list(TESTS))
        rules = dict(machine_rules=dict(max_changed_files=1, protected_paths=[]))
        contract = dict(acceptance=[dict(id=key, verification="test") for key in ("A1","B1")])
        fault = change("example", b"secret_mutant = 1")
        request = tester_request(TESTS, contract, rules, project, [fault])
        self.assertNotIn(b"secret_mutant", canonical(request))
        self.assertEqual(request["contract"]["acceptance"], contract["acceptance"][:1])
        self.assertEqual(len(contract["acceptance"]), 2)
        for path in ("tests/test_label.py", "tests/test_LABEL.py", "src/test_gap.py"):
            with self.subTest(path=path), self.assertRaises(WorkflowError):
                additions(dict(files=[dict(path=path, content="pass")], cases=[]),
                          request, project, {**SOURCE, **TESTS})

    def test_related_public_ids_are_optional_and_cannot_replace_the_seed(self):
        project = dict(profile="python-unittest", test_roots=["tests"], test_files=list(TESTS))
        request = dict(contract=dict(acceptance=[dict(id="S",verification="test")]),
                       related_acceptance=[dict(id="R",verification="test"),dict(id="P",verification="policy")],
                       standards=dict(machine_rules=dict(max_changed_files=1,protected_paths=[])))
        path = "tests/test_new.py"
        def register(ids):
            response = dict(files=[dict(path=path,content="def test_rule(): pass")],
                            cases=[dict(source=path,method_name="test_rule",acceptance_ids=ids)])
            return additions(response,request,project,{**SOURCE,**TESTS})[1]
        for ids in (["S"],["S","R"]):
            self.assertEqual(register(ids), {(path,"test_rule"):sorted(ids)})
        for ids in (["R"],["S","P"],["S","unknown"]):
            with self.subTest(ids=ids), self.assertRaises(WorkflowError):
                register(ids)

    def test_rejects_empty_invalid_duplicate_and_unchanged_samples(self):
        bad = change("bad", b"values = [-1, 3]")
        for faults in ([], [change("broken", b"values =")], [change("../outside", bad.body)],
                       [change("same", SOURCE["src/label.py"][0])], [bad, bad],
                       [bad, change("duplicate", bad.body)]):
            with self.subTest(faults=faults), self.assertRaises(WorkflowError):
                variants(SOURCE, faults)


@unittest.skipUnless(sys.platform == "darwin" and Path("/usr/bin/sandbox-exec").is_file(),
                     "Requires the native sandboxed unittest runner.")
class MutationRunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name).resolve()

    def test_counts_one_fault_per_variant_even_with_multiple_failed_subtests(self):
        faults = [change("negative", b"values = [-1, -3]"), change("miss", b"values = [0, 4]")]
        report = measure(SOURCE, TESTS, faults, self.out / "run")
        self.assertEqual((report["detected"], report["count"], report["missed"]), (1, 2, ["miss"]))
        self.assertEqual(report["rows"]["clean"]["failed"], [])
        self.assertEqual(report["rows"]["negative"]["failed"][0]["method_name"], "test_days")
        self.assertEqual(SOURCE["src/label.py"][0], b"values = [0, 3]")

    def test_mismatched_cases_or_artifacts_cannot_count(self):
        measure(SOURCE, TESTS, [change("bad", b"values = [-1, 3]")], self.out / "run")
        folder = self.out / "run/bad"
        result = read(folder / "checks.json")
        with self.assertRaises(WorkflowError):
            checked_cases(folder, result, TESTS, expected={("tests/test_label.py", "Labels", "other")})
        with (folder / "unittest.json").open("a") as output:
            output.write(" ")
        with self.assertRaises(WorkflowError):
            checked_cases(folder, result, TESTS)

    def test_improvements_require_an_executed_assertion_for_the_right_requirement(self):
        faults = [change("negative", b"values = [-1, 3]"), change("wrong", b"values = [0, 4]")]
        path = "tests/test_gap.py"
        new = {path: (b"import unittest, label\nclass Gap(unittest.TestCase):\n"
                      b"    def test_value(self): self.assertEqual(label.values[1], 3)\n", False)}
        old = measure(SOURCE, TESTS, faults, self.out / "old")
        now = measure(SOURCE, {**TESTS, **new}, faults, self.out / "now")
        declared = {(path,"Gap.test_value"): ["A1"]}
        self.assertEqual(list(compare(old, now, faults, new, declared)), ["wrong"])
        for bad in ({}, {(path,"other"): ["A1"]}, {(path,"test_value"): ["B1"]}):
            with self.assertRaises(WorkflowError):
                compare(old, now, faults, new, bad)
        now["rows"]["negative"]["failed"].clear()
        with self.assertRaises(WorkflowError):
            compare(old, now, faults, new, declared)

    def test_rejects_red_control_or_incomplete_variant(self):
        bad = change("bad", b"values = [-1, 3]")
        with self.assertRaises(WorkflowError):
            measure({"src/label.py": (b"values = [0, -3]", False)}, TESTS, [bad], self.out / "red")
        self.assertFalse((self.out / "red/bad").exists())
        # First subtest fails an assertion, then the same method errors or skips.
        for key, body in (("error", b"values = [-1]"),
                          ("skip", b"import unittest\nclass Values:\n"
                                   b"    def __getitem__(self, i):\n"
                                   b"        if i: raise unittest.SkipTest('missing')\n"
                                   b"        return -1\nvalues = Values()")):
            with self.subTest(key=key), self.assertRaises(WorkflowError):
                measure(SOURCE, TESTS, [change(key, body)], self.out / key)
            self.assertFalse((self.out / key / "result.json").exists())
