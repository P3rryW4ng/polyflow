"""Read-only follow-up to a resolved schedule check. Only the tester sees the old suite first."""
import argparse
from pathlib import Path

from schedule_check import decision, expectations, pinned, probe, reference
from schedule_trial import digest, stage
from common import HERE, STR, WorkflowError, array, obj, read, save, snapshot_digest, text_files
from mutation_testing import case_id, checked_cases

PLAN = obj(dict(decisions=array(obj(dict(
    case=STR, action={"type":"string", "enum":["keep", "update"]},
    refs=array(STR), reason=STR, before=STR, after=STR)))))
BRIEF = """独立处理一次历史测试迁移，依据 requirement 逐项审查旧断言。代码只用于了解原来的行为。
每个 case 原样填写一次。写明 keep 或 update、判断理由、对应需求原文的段落编号 refs。
仅在新需求确实改变预期时，交付可直接替换的旧断言 before 和新断言 after，各一整行、不含缩进。
保留项的 before 和 after 都填空字符串。原有方法名只是稳定的用例编号，本轮不改名，不新增用例。
只维护既有断言，不修改被测接口或输入。不能执行代码或声称测试已通过。"""


def load_inputs(root, run, verification):
    """Recheck the approved source and the four prior measurements, not just a job ID."""
    check = read(verification/"verification.json")
    job = run/read(run/"jobs.json")["A"]
    _, state, facts, group, config, _ = pinned(root, job)
    if (state["state"] != "resolved" or state["run_id"] != check["run_id"]
            or state["receipt"] != check["receipt"] or not check["reference_only"]):
        raise WorkflowError("未绑定 A 单当前已确定的裁决。")
    prior = read(job/f"round-{state['round']}/result.json")
    old = facts["current"]["value"]
    result = decision(prior["sources"], prior["contract"], old)
    if result != check["decision"] or result != prior["decision"]:
        raise WorkflowError("需求、条件与原核验不一致。")
    code, tests = group["code"], group["tests"]
    target = reference(code, old, result["limit"])
    expected = expectations(old, result["limit"])
    probes = probe(expected)
    runs = {}
    for name, production in (("old", code), ("reference", target)):
        for kind, suite in (("history", tests), ("target", probes)):
            key = name+"-"+kind
            folder = verification/key
            row = check["rows"][key]
            cases, failed = checked_cases(folder, read(folder/"checks.json"), suite)
            if (row["code"] != snapshot_digest(production) or row["tests"] != snapshot_digest(suite)
                    or row["count"] != len(cases) or row["failed"] != [[f["source"],f["method_name"]] for f in failed]):
                raise WorkflowError("原核验与本单快照或原始用例记录不符。")
            runs[key] = cases, {case_id(f) for f in failed}
    if (runs["old-history"][1] or runs["reference-target"][1]
            or any(runs["old-"+k][0] != runs["reference-"+k][0] for k in ("history", "target"))):
        raise WorkflowError("原始回执缺少可比的通过对照。")
    cases = {c[1]+"."+c[2]: c for c in sorted(runs["old-history"][0])}
    if len(cases) != len(runs["old-history"][0]):
        raise WorkflowError("历史测试编号不唯一。")
    payload = dict(role_contract=BRIEF, requirement=prior["sources"],
                   old_code=text_files(code, code), history=text_files(tests, tests), cases=list(cases))
    return dict(payload=payload, cases=cases, config=config, code=code, tests=tests, target=target,
                probe_ids=runs["reference-target"][0], job=job, round=state["round"],
                failed=runs["reference-history"][1], expected=expected, facts=facts, decision=result,
                binding=dict(run_id=job.name, receipt=state["receipt"], verification=digest(check),
                             original=snapshot_digest(tests), production=snapshot_digest(target),
                             input_sha256=digest(payload)))


def propose(root, data, out):
    out.mkdir(mode=0o700)
    save(out/"binding.json", data["binding"])
    folder = out/"tester"

    def task(rooms):
        save(folder/"input.json", data["payload"])
        return rooms.call("tester", data["payload"], PLAN)

    stage(root, data["config"], folder, "tester", task, scope=data.get("scope", "schedule"))


def arguments(description):
    parser = argparse.ArgumentParser(description=description)
    for label in ("root", "run", "verification", "out"):
        parser.add_argument(label, type=lambda path: Path(path).resolve())
    args = parser.parse_args()
    if any(args.out.is_relative_to(parent) for parent in (HERE, args.root, args.run, args.verification)):
        parser.error("必须在源码、原单与核验目录外运行")
    return args


if __name__ == "__main__":
    args = arguments(__doc__)
    propose(args.root, load_inputs(args.root, args.run, args.verification), args.out)
