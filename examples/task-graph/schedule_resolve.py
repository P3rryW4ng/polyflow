"""Decide or pause a local preflight. No business job is started."""
import argparse
from pathlib import Path
from uuid import uuid4

from schedule_trial import digest, read, save, sha, source, stage, WorkflowError
from schedule_decision import checked_analysis, decision
from coordinator_strategy import prepare_contract
from archive_job import job_lock


def pinned(root, job):
    request = read(job/"request.json")
    status = read(job/"status.json")
    findings = read(job/"tester/result.json")
    group, config, standards, docs = source(root)
    if (job.name != request["run_id"] or status["run_id"] != job.name
            or status["request"] != digest(request) or status["findings"] != digest(findings)
            or request["snapshot"] != digest(docs) or request["roles"] != config["roles"]
            or request["notes"] != config["role_notes"]["sha256"]
            or findings != checked_analysis({**docs, "policy.md":request["policy"]}, read(job/"tester/raw.json"))):
        raise WorkflowError("工单来源、旧实现、历史测试或诊断已改变。")
    if "round" in status:
        prior = read(job/f"round-{status['round']}/result.json")
        outcome = prior["decision"]
        if (digest(prior) != status["receipt"] or status["state"] != outcome["status"]
                or prior["answers"] != status["answers"] or prior["sources"][:1] != request["sources"]
                or prior["contract"] != read(job/f"round-{status['round']}/contract.json")):
            raise WorkflowError("先前的裁决记录已改变。")
        if status["state"] == "needs_clarification" and (
                status["questions"] != outcome["questions"]
                or status["question_id"] != digest([job.name, len(prior["answers"]), status["questions"]])):
            raise WorkflowError("待答问题或编号与原裁决不符。")
    return request, status, findings, group, config, standards


def accept(status, question_id, answer):
    """Return None on an exact retry, reject a stale or changed answer."""
    if not question_id or not answer or not answer.strip() or len(answer) > 12000:
        raise WorkflowError("须原样提供问题编号和有效答复。")
    for row in status.get("answers", []):
        if row["question_id"] == question_id:
            if row["answer"] == answer:
                return None
            raise WorkflowError("同一问题已收到其他答复。")
    if status["state"] != "needs_clarification" or question_id != status.get("question_id"):
        raise WorkflowError("问题不属于当前待答轮。")
    return dict(question_id=question_id, answer=answer, questions=status["questions"],
                source_ref=f"answer-{len(status.get('answers', []))+1}")


def resolve(root, job, question_id=None, answer=None):
    with job_lock(job):
        request, status, findings, group, config, standards = pinned(root, job)
        answers = list(status.get("answers", []))
        if question_id is not None or answer is not None:
            entry = accept(status, question_id, answer)
            if not entry:
                return status
            answers.append(entry)
        elif status["state"] != "diagnosed":
            return status
        docs = list(request["sources"])
        for n, item in enumerate(answers, 1):
            docs.append(dict(name=f"用户答复 {n}", sha256=sha(item["answer"].encode()), warnings=[],
                             segments=[dict(id=item["source_ref"], text=item["answer"])]))
        plan = dict(kind="python", profile=group["project"]["profile"], modules=[], evidence=[])
        number = len(answers) + 1
        folder = job/f"round-{number}"

        def coordinate(rooms):
            trace = {}
            try:
                contract = prepare_contract(rooms, docs, standards, plan, [], trace=trace,
                                            clarifications=answers, change_report=findings)
            finally:
                save(folder/"trace.json", trace)
            save(folder/"contract.json", contract)
            outcome = decision(docs, contract, findings["current"]["value"])
            return dict(sources=docs, contract=contract, answers=answers, decision=outcome)

        # Keep failed model attempts for diagnosis without reserving the next
        # round forever. Only a validated result advances the public status.
        if folder.exists():
            folder.rename(job/f"attempt-{number}-{uuid4()}")
        result = stage(root, config, folder, "coordinator", coordinate)
        outcome = result["decision"]
        updated = dict(run_id=job.name, request=digest(request), findings=digest(findings), answers=answers,
                       state=outcome["status"], round=number, receipt=digest(result))
        if outcome["status"] == "needs_clarification":
            questions = outcome["questions"]
            updated.update(questions=questions, question_id=digest([job.name, len(answers), questions]))
        save(job/"status.json", updated)
        return updated


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--case", choices=("A", "B"))
    parser.add_argument("--question")
    parser.add_argument("--answer")
    args = parser.parse_args()
    if (args.question or args.answer) and not args.case:
        parser.error("必须指定答复针对的工单")
    jobs = read(args.out/"jobs.json")
    for name in ([args.case] if args.case else jobs):
        directory = args.out.resolve()/jobs[name]
        status = resolve(args.root.resolve(strict=True), directory, args.question, args.answer)
        print(name, status["run_id"], status["state"], status.get("questions", []))
