"""Run two full graph workers on one recorded plan. Real provider calls only."""
import argparse
from copy import deepcopy
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from live_plan import MODELS, PROBE, digest, demo, engine, git, graph_plan, job_usage, read, save, sha
import task_graph


def check(value, message):
    if not value:
        raise ValueError(message)


def run(root, name, limit, identity, plan):
    config = identity["config"]
    repo = root/"project"
    base = identity["base"]
    check(config["workspace"] == config["input_root"] == str(repo), "Wrong sample folder")
    check(sha(PROBE.read_bytes()) == identity["probe_sha256"], "Postcheck changed")
    check(config["roles"] == {key:dict(backend="codex",model=model) for key,model in MODELS.items()},
          "Model selection changed")
    check(git(repo,"rev-parse","HEAD").stdout.decode().strip()==base and
          not git(repo,"status","--porcelain").stdout, "Sample changed")
    check(plan["status"]=="planned" and not plan["questions"], "Missing plan")
    check(identity["request"]==demo.REQUEST, "Request changed")
    job = root/"state"/"jobs"/str(uuid.uuid4())
    job.mkdir(parents=True)
    folder = root/name
    folder.mkdir()
    save(folder/"job.json",dict(run_id=job.name,concurrency=limit,base=base,plan_digest=plan["plan_digest"]))

    def frozen_split(rooms, docs, project, standards, symbols, questions=(), *, legacy=False):
        check(not legacy and digest([docs,project,standards,symbols,list(questions)])==identity["inputs"],
              "Coordinator input changed")
        check(digest([base, plan["split"], standards, docs, identity["integration_sha256"]])==plan["plan_digest"],
              "Changed coordinator output")
        return deepcopy(plan["split"]), []

    print(name,job.name,"start",flush=True)
    raw = job_usage.initial()
    meter = job_usage.JobMeter(raw, lambda:save(folder/"meter.json",raw))
    result = {"status":"blocked"}
    start = time.monotonic_ns()
    try:
        # Only the split is shared. Do not replace any role, executor or approval.
        with patch.object(graph_plan, "split", new=frozen_split):
            result = engine.run_dual_subtasks(job, config, demo.REQUEST, [], limit, meter=meter, graph=True)
    finally:
        elapsed = time.monotonic_ns() - start
        meter.finish()
        save(folder/"meter.json", raw)
        usage=job_usage.summary({"state":"finished","_meter":raw,"result":result},details=True)
        save(folder/"usage.json",usage)
        save(folder/"result.json",dict(run_id=job.name, elapsed_ns=elapsed, result=result))
        print(name,result["status"],result.get("reason"),elapsed/1e9,usage["total"]["total_tokens"],flush=True)
    if result["status"]=="dual_subtasks_passed":
        task_graph.verify_delivery(job,config,result)
        check(result["plan_digest"]==plan["plan_digest"],"Plan mismatch")
        commit=result["final_commit"]
        save(folder/"delivery.json", dict(commit=commit,tree=git(repo,"rev-parse",commit+"^{tree}").stdout.decode().strip()))
        (folder/"production.patch").write_bytes(git(repo,"diff",base,commit,"--","src").stdout)
        (folder/"tests.patch").write_bytes(git(repo,"diff",base,commit,"--","tests").stdout)
        save(folder/"cleanup.json",demo._retire(SimpleNamespace(config=config),job,commit))
    check(not git(repo,"status","--porcelain").stdout,"Unexpected sample change")


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root",type=Path)
    parser.add_argument("--first",choices=("serial","parallel"),default="serial")
    args=parser.parse_args()
    root=args.root.resolve(strict=True)
    identity,plan=read(root/"inputs.json"),read(root/"plan.json")
    order=[("serial",1),("parallel",2)]
    for mode,limit in (order if args.first=="serial" else reversed(order)):
        run(root,mode,limit,identity,plan)
