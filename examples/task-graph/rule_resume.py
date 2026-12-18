"""Resume a pending gallery question or explicitly open a partial revision."""
import argparse
from pathlib import Path
import tempfile

import rule_trial as trial
from archive_job import job_lock
from common import HERE, WorkflowError, materialize, read, save, sha
from history_verify import unique_calls
from rule_contract import IMPLEMENTATION, TESTER, require
from rule_delta import (ANSWER, PARTIAL, SCOPE, conflict, delta_payloads, freeze,
                        merge, recovery_payloads)
from schedule_resolve import accept
from schedule_trial import digest


def role_call(root, data, folder, role, payload, schema, *, replay):
    if not replay and not folder.exists():
        trial.invoke(root, dict(data, payloads={role: payload}), folder, role, schema)
    return trial.sealed(folder, role, payload, schema)


def original(data, job):
    pending = trial.decision(data, job)
    require(pending["state"] == "needs_clarification" and pending == read(job/"decision.json"),
            "原始待答问题已变化。")
    refs = {read(job/role/"result.json")["question_ref"] for role in PARTIAL}
    require(refs == {pending["ref"]}, "本实验只接续两岗指向同一出处的问题。")
    return pending


def checkpoint(root, data, job, pending, *, replay):
    folder = job/"continuation"
    if not replay:
        require(read(job/"status.json") == pending, "当前工单状态不允许补建。")
        folder.mkdir(mode=0o700, exist_ok=True)
        if not (folder/"pending.json").exists():
            save(folder/"pending.json", pending)
    require(read(folder/"pending.json") == pending, "原始暂停记录不符。")
    payloads = recovery_payloads(data, pending)
    prior = folder/"initial"
    if not replay:
        prior.mkdir(mode=0o700, exist_ok=True)
    results = {role: role_call(root, data, prior/role, role, payloads[role], schema, replay=replay)
               for role, schema in PARTIAL.items()}
    unique_calls([parent/role for parent in (job, prior) for role in PARTIAL])
    fixed = freeze(data, pending, **results)
    fixed.update(origin=digest(pending), inputs=digest(payloads), replies=digest(results))
    path = folder/"checkpoint.json"
    if not replay and not path.exists():
        save(path, fixed)
    saved = read(path)
    require(saved == fixed, "冻结的规则、待答输入或历史断言决定发生变化。")
    return saved


def run(root, data, job, action, question_id=None, answer=None):
    with job_lock(job):
        pending = original(data, job)
        if action == "revise" or (job/"continuation/round-2").exists():
            from rule_round import round_two
            return round_two(root, data, job, pending, action, question_id, answer)
        require(question_id == pending["question_id"], "问题编号不属于这张原单。")
        if action == "answer":
            answer_entry(pending, answer)
        restore = action == "answer" and not (job/"continuation").exists()
        frozen = checkpoint(root, data, job, pending, replay=action != "checkpoint" and not restore)
        if action == "checkpoint":
            print("Frozen", len(frozen["fixed"]["outcomes"]), "open", frozen["pending"])
            return
        return continue_job(root, data, job, pending, frozen, answer, replay=action == "verify")


def verify_continuation(root, data, job, pending):
    if read(job/"status.json") == pending:
        require(not (job/"continuation/accepted.json").exists(), "待答状态与受理记录不一致。")
        checkpoint(root, data, job, pending, replay=True)
    else:
        run(root, data, job, "verify", read(job/"status.json")["question_id"])


def answer_entry(pending, answer):
    return accept(dict(state="needs_clarification", questions=[pending["question"]], answers=[],
                       question_id=pending["question_id"]), pending["question_id"], answer)


def collect(root, data, folder, pending, frozen, entry, *, replay):
    payloads = delta_payloads(data, pending, frozen, entry["answer"])
    coord = role_call(root, data, folder/"coordinator", "coordinator",
                      payloads["coordinator"], SCOPE, replay=replay)
    rejection = conflict(data, frozen, entry["answer"], coord)
    if rejection:
        require(not replay, "已受理答复与本轮冲突校验不符。")
        save(folder/"rejection.json", dict(rejection, request=entry, checkpoint=digest(frozen)))
        raise WorkflowError(f"答复未获受理，仍待原问题答复。{rejection['reason']}")
    tester = role_call(root, data, folder/"tester", "tester", payloads["tester"], TESTER, replay=replay)
    resolved = merge(data, frozen, entry["answer"], tester, coord)
    resolved.update(checkpoint=digest(frozen), answer=digest(entry), judgments=digest([tester, coord]))
    return resolved


def delivery(data, entry, verdict):
    reply = entry["answer"]
    doc = dict(name="用户答复 1", sha256=sha(reply.encode()), warnings=[],
               segments=[dict(id=ANSWER, text=reply)])
    requirements = [*data["payload"]["requirement"], doc]
    developer = dict(data["payloads"]["developer"], requirement=requirements,
                     question=entry["questions"][0])
    return dict(data, payload=dict(data["payload"], requirement=requirements),
                payloads=dict(developer=developer),
                binding=dict(data["binding"], question_id=entry["question_id"],
                             checkpoint=verdict["checkpoint"], answer=digest(entry)))


def continue_job(root, data, job, pending, frozen, answer, *, replay, parent_status=None):
    from rule_verify import verify_delivery
    require(parent_status is None or replay, "历史版本只允许回放。")
    current = parent_status if parent_status is not None else read(job/"status.json")
    base = job/"continuation"
    receipt = base/"accepted.json"
    if receipt.exists():
        saved = read(receipt)
        entry = answer_entry(pending, saved["answer"])
        require(saved == entry, "答复记录与问题不符。")
        if not replay:
            require(entry["answer"] == answer, "同一问题已收到其他答复。")
    else:
        require(not replay and current == pending, "未找到受理记录或原单已改变。")
        entry = answer_entry(pending, answer)
    folder = base/digest(entry)
    if not replay:
        folder.mkdir(mode=0o700, exist_ok=True)
    verdict = collect(root, data, folder, pending, frozen, entry, replay=replay or receipt.exists())
    path = folder/"decision.json"
    if not receipt.exists():
        save(path, verdict)
        save(receipt, entry)
    require(read(path) == verdict, "增量结论已改变。")
    task = delivery(data, entry, verdict)
    active = dict(state="accepted", question_id=entry["question_id"], answer_id=ANSWER,
                  continuation=str(folder.relative_to(job)), decision=digest(verdict))
    if current == pending and not replay:
        save(job/"status.json", active)
        current = active
    require(current == active or current["state"] == "verified", "原单续办状态不一致。")
    closed = current["state"] == "verified"
    if replay or closed:
        require((folder/"status.json").is_file() and (folder/"evidence.json").is_file(),
                "没有完整的续办回执。")
    role_call(root, task, folder/"developer", "developer", task["payloads"]["developer"],
              IMPLEMENTATION, replay=replay or closed)
    result = verify_delivery(root, task, folder, verdict)
    contexts = unique_calls([parent/role for parent in (job, base/"initial", folder) for role in PARTIAL]
                            + [folder/"developer", folder/"exact/reviewer", folder/"control/reviewer"])
    approved = result["reviews"]["exact"]
    status = dict(active, state="verified", receipt=digest(result), contexts=contexts,
                  reused=verdict["reused"], recalculated=verdict["recalculated"],
                  candidate_id=approved["candidate_id"], evidence_id=approved["evidence_id"],
                  approved=approved["approved"], writeback="not_applied")
    if not replay and not closed:
        save(job/"status.json", status)
    if parent_status is not None:
        require(parent_status == status, "首轮批准和受测版本不符。")
        return status
    require(read(job/"status.json") == status, "当前状态与同版验收回执不符。")
    print(status)
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("job", type=Path)
    parser.add_argument("--question", required=True)
    options = parser.add_mutually_exclusive_group(required=True)
    options.add_argument("--checkpoint", action="store_true")
    options.add_argument("--answer")
    options.add_argument("--revise", help="对已验收的第一次答复提出局部修订，等待第二次答复")
    options.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    job = args.job.resolve(strict=True)
    if job.is_relative_to(HERE):
        parser.error("请指定源码仓库外原单所在目录。")
    action = ("checkpoint" if args.checkpoint else "verify" if args.verify else
              "revise" if args.revise is not None else "answer")
    with tempfile.TemporaryDirectory(prefix="polyflow-continue-") as tmp:
        root = Path(tmp).resolve()
        files, plan = trial.project()
        materialize(root/"project", files)
        runner = trial.vitest.prepare(root/"dependencies", files, plan)
        data = trial.prepare(root, "open.md", runner)
        try:
            return run(root, data, job, action, args.question,
                       args.revise if action == "revise" else args.answer)
        except WorkflowError as exc:
            parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
