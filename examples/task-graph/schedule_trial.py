"""Prepare and diagnose two policy changes with independent Polyflow testers."""
import argparse
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from boundary_trial import materials, digest, engine, MODELS, NEW
from common import HERE, WorkflowError, read, save, sha, snapshot_digest, text_files
from intake import read_requirement
from schedule_decision import ANALYSIS, TESTER_BRIEF, checked_analysis
import job_usage
import role_notes

FIXTURE = Path(__file__).with_name("schedule-conflict")
HISTORY = "tests/test_schedule_history.py"


def source(root):
    groups, config, requests = materials(root)
    g = groups["serial"]
    g["tests"][HISTORY] = ((FIXTURE/"test_schedule_history.py").read_bytes(), False)
    files = {**g["code"], **g["tests"]}
    return g, config, requests["serial"]["standards"], text_files(files, files)


def stage(root, config, folder, role, execute, *, scope="schedule"):
    folder.mkdir(mode=0o700)
    raw = job_usage.initial()
    meter = job_usage.JobMeter(raw, lambda: save(folder/"meter.json", raw))
    active = deepcopy(config)
    if role == "tester":
        active["roles"][role]["strategy"] = NEW
    rooms = role_notes.rooms_for_job(root/"project", active, meter=meter, scope=scope)
    result = dict(status="blocked")
    try:
        reply = execute(rooms)
        calls = engine._public_calls(rooms)
        if not calls or any(c["role"] != role or c["model"] != MODELS[role]
                or c["foreign_markers"] or c.get("reachable_mcp_services") != 0
                or not c.get("thread_sha256") for c in calls):
            raise WorkflowError("岗位、模型或上下文不符。")
        result.update(status="complete", output_sha256=digest(reply))
        save(folder/"result.json", reply)
        return reply
    finally:
        meter.finish()
        result.update(calls=engine._public_calls(rooms), elapsed_ms=raw["elapsed_ms"],
                      usage=job_usage.summary({"state":"finished","_meter":raw,"result":result}, details=True))
        save(folder/"receipt.json", result)
        print(folder.parent.name, folder.name, result["status"], result["elapsed_ms"],
              result["usage"]["total"]["total_tokens"])


def assess(root, job):
    _, config, _, docs = source(root)
    request = read(job/"request.json")
    if digest(docs) != request["snapshot"]:
        raise WorkflowError("诊断前来源改变。")
    documents = {**docs, "policy.md": request["policy"]}
    payload = dict(role_contract=TESTER_BRIEF, documents=documents)
    folder = job/"tester"

    def perform(rooms):
        save(folder/"input.json", payload)
        response = rooms.call("tester", payload, ANALYSIS)
        save(folder/"raw.json", response)
        return checked_analysis(documents, response)

    findings = stage(root, config, folder, "tester", perform)
    save(job/"status.json", dict(run_id=job.name, state="diagnosed", request=digest(request),
                                findings=digest(findings)))


def start(root, out):
    if out.is_relative_to(root) or out.is_relative_to(HERE):
        raise WorkflowError("请在原项目与维护检出之外选新目录。")
    group, config, _, docs = source(root)
    out.mkdir(mode=0o700)
    jobs = {}
    for case, name in (("A", "specified.md"), ("B", "unspecified.md")):
        path = FIXTURE/name
        requirement = read_requirement(path, FIXTURE)
        requirement["name"] = "policy.md"
        job = out/str(uuid4())
        jobs[case] = job.name
        save(job/"request.json", dict(run_id=job.name, sources=[requirement], policy=path.read_text(),
                                      snapshot=digest(docs), roles=config["roles"], notes=config["role_notes"]["sha256"],
                                      source=snapshot_digest(group["code"]), tests=snapshot_digest(group["tests"])))
    save(out/"jobs.json", jobs)
    for name in jobs.values():
        assess(root, out/name)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    args = p.parse_args()
    start(args.root.resolve(strict=True), args.out.resolve())
