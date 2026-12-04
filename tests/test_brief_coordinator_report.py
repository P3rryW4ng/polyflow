"""The paired summary keeps all assigned jobs, even when a role never runs."""
import importlib.util
from pathlib import Path
import tempfile
import unittest


source = Path(__file__).resolve().parents[1] / "examples/brief-coordinators/report.py"
spec = importlib.util.spec_from_file_location("brief_coordinator_report", source)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def trial(case, strategy, passed=True, elapsed=100, rework=0):
    return {"case": case, "strategy": strategy, "final_pass": passed,
            "first_candidate_pass": passed, "zero_rework_pass": passed and rework == 0,
            "calls": 4 if passed else 1, "rework_calls": int(rework != 0),
            "rework_tokens": rework, "known_rework_tokens": rework or 0,
            "missing_rework_receipts": int(rework is None),
            "total_role_tokens": 100, "known_role_tokens": 100,
            "native_job_ms": elapsed, "through_gate_ms": elapsed + 20,
            "roles": {r: {"calls": 1, "elapsed_ms": 10} if passed or r == "coordinator"
                      else {"calls": 0, "elapsed_ms": 0} for r in report.ROLES}}


class BriefReportTests(unittest.TestCase):
    def test_rejects_a_reported_pass_if_junit_skipped_the_method(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            (path / "junit-1.xml").write_text(
                '<testsuite><testcase classname="example.Frozen" name="saves"><skipped/></testcase></testsuite>')
            gradle = {"xml_files": ["junit-1.xml"], "cases": [
                {"class_name": "example.Frozen", "method_name": "saves", "status": "passed"}]}
            with self.assertRaisesRegex(ValueError, "JUnit XML"):
                report.junit_cases(path, gradle)
            gradle["cases"][0]["status"] = "skipped"
            self.assertEqual(report.junit_cases(path, gradle), [("example.Frozen", "saves", "skipped")])

    def test_contract_retry_and_blocked_job_have_distinct_outcomes(self):
        rows = [trial("one", "classic-v1", rework=8), trial("two", "classic-v1", passed=False, elapsed=2),
                trial("three", "classic-v1", passed=False, elapsed=4, rework=None)]
        group = report.strategy_summary(rows)
        self.assertEqual(group["first_candidate_acceptance"]["passed"], 1)
        self.assertEqual(group["first_candidate_acceptance"]["assigned"], 3)
        self.assertEqual(group["zero_rework_acceptance"]["passed"], 0)
        self.assertEqual(group["final_acceptance"]["passed"], 1)
        self.assertIsNone(group["rework_tokens"])
        self.assertEqual(group["known_rework_tokens"], 8)
        self.assertEqual(group["missing_rework_receipts"], 1)
        self.assertEqual(group["native_job_ms_median_all"], 4)
        self.assertEqual(group["native_job_ms_median_accepted"], 100)
        self.assertEqual(group["role_time"]["tester"], {
            "jobs_reaching_role": 1, "median_ms_all_assigned": 0, "median_ms_when_called": 10})

    def test_deltas_use_paired_successes_and_refuse_missing_or_duplicate_arms(self):
        classic, two_stage = report.STRATEGIES
        rows = [trial("one", classic), trial("one", two_stage, elapsed=120),
                trial("two", two_stage, passed=False, elapsed=2), trial("two", classic)]
        pairs = report.compare_pairs(rows, ["one", "two"])
        self.assertEqual(pairs["both_accepted_pairs"], 1)
        self.assertEqual(pairs["median_paired_native_job_delta_ms"], 20)
        self.assertIsNone(pairs["cases"][1]["through_gate_ms_two_stage_minus_classic"])
        with self.assertRaises(ValueError):
            report.compare_pairs(rows[:-1], ["one", "two"])
        with self.assertRaises(ValueError):
            report.compare_pairs(rows[:-1] + [rows[0]], ["one", "two"])
