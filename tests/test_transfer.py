"""Local-only scoring gates, independent of real models and real holdout data."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, read, save, sha

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from transfer import manifest
    from transfer_score import samples, score
    from properties import ORDER, PROPERTY, SEEDS, digest, plans
    from properties_score import arm, restore
    import properties_score
    from property_testing import bind_cases, property_request


class TransferTests(unittest.TestCase):
    def test_no_missing_page_or_extra_values_in_property_comparison(self):
        expected = [0, 2, 5]
        properties_score.require_batch({"listing": expected, "detail": expected}, expected)
        for actual in ([], [0, 2], [0, 2, 3, 5]):
            with self.subTest(actual=actual), self.assertRaises(WorkflowError):
                properties_score.require_batch({"listing": expected, "detail": actual}, expected)

    def test_supplemental_witness_does_not_enter_primary_score(self):
        exam = dict(faults=[dict(path="detail.py", key=k, witness=2) for k in ("one", "two")])
        rows = {"one": {"failed": [{"method_name": "test_detail_2_empty"}]},
                "two": {"failed": [{"method_name": "test_detail_2_empty"},
                                   {"method_name": "test_detail_2_call"}]}}
        with tempfile.TemporaryDirectory() as tmp, patch.object(properties_score, "verify_exam"):
            folder = Path(tmp)
            save(folder/"1/result.json", dict(rows=rows))
            properties_score.qualify_properties({}, exam, folder)
            self.assertEqual(read(folder/"supplemental-only.json"), ["one"])

    def test_replay_binds_each_seed_to_the_same_model_response(self):
        common = dict(runner="python-unittest", role_contract="shared",
                      contract=dict(acceptance=[dict(id="X", verification="test")]),
                      standards=dict(machine_rules=dict(max_changed_files=1, protected_paths=[])))
        path = "tests/test_numbers.py"
        template = dict(files=[dict(path=path, content="""import unittest

class Numbers(unittest.TestCase):
    def test_number(self):
        for n in POLYFLOW_CASES:
            with self.subTest(n=n):
                self.assertGreaterEqual(n, 0)
""")], cases=[dict(source=path, method_name="test_number", acceptance_ids=["X"])])
        group = dict(project=dict(profile="python-unittest", test_roots=["tests"], test_files=[]),
                     code={}, tests={})
        request = property_request(common)
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)/"serial"
            folder = parent/PROPERTY
            data = plans()
            save(parent/"shared.json", common)
            save(parent.parent/"design.json", dict(data=data, primary_seed=SEEDS[0], order=ORDER,
                 requests=dict(serial=digest(common)), generated_requests=dict(serial=digest(request))))
            save(folder/"request.json", request)
            save(folder/"template.json", template)
            for batch in data:
                save(folder/"batches"/f"{batch['seed']}.json", bind_cases(template, batch["values"]))
            response = bind_cases(template, data[0]["values"])
            save(folder/"response.json", response)
            (folder/"supplement.patch").write_bytes(b"sample")
            (folder/"new-tests/tests").mkdir(parents=True)
            (folder/"new-tests"/path).write_text(response["files"][0]["content"])
            save(folder/"receipt.json", dict(request_sha256=digest(request), response_sha256=digest(response),
                 template_sha256=digest(template), values_sha256=digest(data[0]["values"]),
                 patch_sha256=sha(b"sample"), usage=dict(roles=dict(tester=dict(total_tokens=99)))))
            primary, linked, paid = restore(folder, group)
            other = parent/arm(SEEDS[1])
            second, same, free = restore(other, group)
            self.assertNotEqual(primary, second)
            self.assertEqual(linked, same)
            self.assertEqual((paid["total_tokens"], free["total_tokens"]), (99, 0))
            save(folder/"batches"/f"{SEEDS[1]}.json", response)
            with self.assertRaisesRegex(WorkflowError, "原种子"):
                restore(other, group)
            save(folder/"template.json", {})
            with self.assertRaisesRegex(WorkflowError, "属性模板"):
                restore(folder, group)

    def test_tampered_exam_or_tester_blocks_before_running_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root/"experiment"
            exam = root/"hidden"/"exam.json"
            save(exam,{})
            save(run/"design.json",dict(exam_sha256=sha(exam.read_bytes())))
            save(run/"answer.json",{"done":True})
            save(run/"seal.json",manifest(run))
            save(exam,{"altered":True})
            dest=root/"reports"
            with self.assertRaisesRegex(WorkflowError,"盲题摘要"):
                score(root/"upstream",run,exam,dest)
            save(exam,{})
            save(run/"answer.json",{"done":False})
            with self.assertRaisesRegex(WorkflowError,"封存"):
                score(root/"upstream",run,exam,dest)
            self.assertFalse(dest.exists())

    def test_pages_cannot_change_api_or_invoke_external_code(self):
        path = "src/dispatch/detail.py"
        body = "from . import label\ndef render(days): return label.render(days)\n"
        def check(name, content):
            row=dict(key="f01",path=name,content=content,description="fixture")
            return samples({"faults":[row]}, {path:(body.encode(),False)}, "faults")
        self.assertEqual(check(path,body)[0].acceptance_id,"C1")
        for name, content in (("tests/test_other.py",body),
                              (path,body.replace("render(days):","render(days,x):")),
                              (path,body.replace("label.render(days)","open('other')")),
                              (path,body.replace("label.render(days)","label.other(days)"))):
            with self.subTest(path=name,content=content), self.assertRaises(WorkflowError):
                check(name,content)
