"""Independently review one measured test diff per fresh context."""
import tempfile
from pathlib import Path

from history_trial import PLAN, arguments, digest, load_inputs, read, save, stage
from history_update import VERDICT, allowed_changes, patch, proposed_suite, replace_lines, require_verdict
from common import WorkflowError, materialize, sha, snapshot_digest, text_files
from mutation_testing import case_id, checked_cases
from project import run_checks
from providers import check_shape

REVIEW = """只评审本次历史断言更新能否接受。根据需求原文、实际差异、测试源码和受测版本逐项核对。
原有测试方法名为稳定编号，保留不改。独立的新边界套件另行验证，本次关注历史用例原输入上的保护能力。
approved 表示是否批准本次历史测试变更。reason 说明依据和具体影响，code_quote 逐字摘录修改后的断言整行。
observed 只写已执行的结果，inferred 写可从代码推断的行为，给出一个具体的错误输出并说明该断言能否拦住。
原样填写 candidate_id 和 evidence_id。不运行命令，不假定存在未提供的测试结果。"""


def run_suite(folder, code, suite, expected):
    with tempfile.TemporaryDirectory(prefix="polyflow-history-") as tmp:
        materialize(Path(tmp), {**code, **suite})
        run_checks(Path(tmp), "python-unittest", folder, record_assertions=True)
    return read_suite(folder, code, suite, expected)


def read_suite(folder, code, suite, expected):
    result = read(folder/"checks.json")
    cases, failed = checked_cases(folder, result, suite, expected)
    return dict(source=snapshot_digest(code), suite=snapshot_digest(suite),
                cases=sorted(map(list, cases)), failed=sorted([list(case_id(f)) for f in failed]),
                unittest_sha256=result["case_artifact_sha256"])


def test_pair(folder, data, tests, execute=run_suite):
    cases = set(data["cases"].values())
    evidence = {key:execute(folder/key, data[key], tests, cases) for key in ("code", "target")}
    if (evidence["code"]["failed"] != sorted(map(list, data["failed"])) or evidence["target"]["failed"]):
        raise WorkflowError("历史用例的红绿对照不一致。")
    return evidence


def review_input(data, tests, evidence):
    original = data["tests"]
    diff = patch(original, tests)
    candidate = snapshot_digest({**data["target"], **tests})
    binding = dict(candidate_id=candidate, **data["binding"], measurements=evidence, diff_sha256=sha(diff.encode()))
    return dict(role_contract=REVIEW + data.get("review_scope", ""), requirement=data["payload"]["requirement"],
                old_tests=data["payload"]["history"], old_source=data["payload"]["old_code"],
                target_source=text_files(data["target"], data["target"]), diff=diff,
                candidate_id=candidate, evidence_id=digest(binding), evidence=binding)


def verify_review(reply, payload):
    require_verdict(reply, payload["candidate_id"], payload["evidence_id"])
    if not any(line.startswith("+ ") and line[1:].strip() == reply["code_quote"].strip()
               for line in payload["diff"].splitlines()):
        raise WorkflowError("评审未准确引用本轮新增断言。")


def review(root, data, folder, payload):
    def task(rooms):
        save(folder/"input.json", payload)
        reply = rooms.call("reviewer", payload, VERDICT)
        save(folder/"raw.json", reply)
        verify_review(reply, payload)
        return reply

    return stage(root, data["config"], folder, "reviewer", task, scope=data.get("scope", "schedule"))


def variants(data, tester):
    tests = proposed_suite(data, tester)
    changes = list(allowed_changes(data).values())
    if len(changes) != 1:
        raise WorkflowError("当前对照只支持一个冲突点。")
    day = data["decision"]["changed_interval"][0]
    # The synthetic negative control is never a tester submission.
    weak = dict(changes[0], after=f"self.assertTrue(label.render({day}).startswith('预售，'))")
    return {"exact":tests, "prefix":replace_lines(data["tests"], [weak])}


def read_plan(data, out):
    if read(out/"binding.json") != data["binding"]:
        raise WorkflowError("原裁决或旧测试在分析后发生变化。")
    plan = read(out/"tester/result.json")
    if (not check_shape(PLAN, plan) or read(out/"tester/input.json") != data["payload"]
            or digest(plan) != read(out/"tester/receipt.json")["output_sha256"]):
        raise WorkflowError("测试岗的投递或回执不一致。")
    return plan


def submissions(data, out):
    return variants(data, read_plan(data, out))


def compare(root, run, verification, out):
    data = load_inputs(root, run, verification)
    review_suites(root, data, out, submissions(data, out))


def review_suites(root, data, out, suites, *, execute=run_suite):
    payloads = {}
    for name, suite in suites.items():
        folder = out/name
        folder.mkdir(mode=0o700)
        measurements = test_pair(folder, data, suite, execute)
        payloads[name] = review_input(data, suite, measurements)
        (folder/"change.patch").write_text(payloads[name]["diff"])
    for name, payload in payloads.items():
        review(root, data, out/name/"reviewer", payload)


if __name__ == "__main__":
    args = arguments(__doc__)
    compare(args.root, args.run, args.verification, args.out)
