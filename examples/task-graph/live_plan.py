"""Freeze one real coordinator decision for the live task-graph comparison."""
import argparse
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import demo
from common import HERE, ROLES, canonical, git, read, save, sha
import dual_subtasks as engine
import graph_plan
import job_usage
import role_notes

MODELS = dict(coordinator="gpt-6.2-astra", developer="gpt-6.2-sol",
              tester="gpt-6.2-sol", reviewer="gpt-6.2-astra")
PROBE = Path(__file__).with_name("postcheck.py")


def digest(value):
    return sha(canonical(value))


def freeze(output):
    output = output.resolve()
    if output.is_relative_to(HERE):
        raise ValueError("Choose a fresh folder outside the Polyflow source tree.")
    output.mkdir(mode=0o700, parents=True)
    sample = demo.Fixture(output)
    repo, base = sample.repo, sample.base
    config = sample.config
    config["roles"] = {role:dict(backend="codex", model=MODELS[role]) for role in ROLES}
    config["role_notes"] = role_notes.capture(config)
    project = engine.inspect_project(repo, base)
    docs = engine.workflow.sources_for(config, demo.REQUEST, [])
    standards = dict(user=(HERE/"standards.md").read_text(), project={}, machine_rules=engine.load_policy(config))
    symbols = engine.public_index(repo, base, project)
    identity = dict(base=base, config=config, request=demo.REQUEST, standards_sha256=digest(standards),
                    probe_sha256=sha(PROBE.read_bytes()), integration_sha256=sha((repo/engine.INTEGRATION_SOURCE).read_bytes()),
                    inputs=digest([docs,project,standards,symbols,[]]))
    save(output/"inputs.json", identity)
    raw = job_usage.initial()
    meter = job_usage.JobMeter(raw, lambda:save(output/"plan-meter.json", raw))
    rooms = role_notes.rooms_for_job(repo, config, meter=meter, scope="job")
    result = {"status":"blocked"}
    try:
        tasks, questions = graph_plan.split(rooms, docs, project, standards, symbols)
        result.update(split=tasks, questions=questions)
        if questions or graph_plan.waves(tasks) != [["A"],["B","C"]]:
            raise ValueError("The real coordinator did not select the paired layout. Inspect before dispatch.")
        result.update(status="planned", plan_digest=digest([base,tasks,standards,docs,identity["integration_sha256"]]))
    finally:
        meter.finish()
        result.update(calls=engine._public_calls(rooms), elapsed_ms=raw["elapsed_ms"],
                      usage=job_usage.summary({"state":"finished","_meter":raw,"result":result},details=True))
        save(output/"plan-meter.json",raw)
        save(output/"plan.json",result)
    print(result["plan_digest"], result["usage"]["total"]["total_tokens"], result["elapsed_ms"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output",type=Path)
    freeze(p.parse_args().output)
