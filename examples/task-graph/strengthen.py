"""One isolated Polyflow tester per suite with missed shipping behaviors."""
import argparse
from pathlib import Path
import tempfile

from mutations import MODES, engine, load_pair, protocol, shipping_faults
from common import HERE, TESTER, WorkflowError, make_patch, materialize, read, save, sha
from live_plan import digest
from mutation_testing import additions, tester_request
import job_usage
import role_notes


def inputs(root, out):
    groups, config, plan = load_pair(root)
    faults = shipping_faults(groups["serial"]["code"])
    spec = protocol(groups, faults)
    if spec != read(out/"protocol.json") or read(out/"oracle/result.json")["missed"]:
        raise WorkflowError("样本、预检结果或原单身份有变化。")
    standards = dict(user=(HERE/"standards.md").read_text(), project={},
                     machine_rules=engine.load_policy(config))
    if digest(standards) != read(root/"inputs.json")["standards_sha256"]:
        raise WorkflowError("团队标准已变化。")
    before = read(out/"before.json")
    requests = {}
    for mode, group in groups.items():
        row = before[mode]
        misses = [f for f in faults if not row["rows"][f.key]["failed"]]
        if (row["tests_sha256"] != spec["groups"][mode]["tests"] or
                row["rows"]["clean"]["failed"] or row["rows"]["clean"]["source_sha256"] != spec["source"]
                or any(row["rows"][k]["source_sha256"] != val["source"] for k,val in spec["samples"].items())
                or row["missed"] != [f.key for f in misses] or row["detected"] != len(faults)-len(misses)):
            raise WorkflowError("原测试、变异样本或漏检清单不一致。")
        for attempt in ("1", "2", "3"):
            folder = out/mode/"before"/attempt
            run = read(folder/"result.json")
            if run["cases"] != row["cases"] or run["rows"].keys() != row["rows"].keys():
                raise WorkflowError("原测量与各次回执不符。")
            for key, item in run["rows"].items():
                log_hash = sha((folder/key/"check.log").read_bytes())
                if item != {**row["rows"][key], "log_sha256":log_hash} or (
                        item["case_artifact_sha256"] != sha((folder/key/"unittest.json").read_bytes())):
                    raise WorkflowError("原始断言或日志与回执不符。")
        if misses:
            requests[mode] = tester_request(group["tests"], engine._contract(plan["split"]),
                                            standards, group["project"], misses)
    return groups, config, faults, requests


def ask(root, folder, group, config, request, *, values=None, schema=TESTER, prepare_test=None):
    folder.mkdir(mode=0o700)
    save(folder/"request.json", request)
    raw = job_usage.initial()
    meter = job_usage.JobMeter(raw, lambda: save(folder/"meter.json", raw))
    rooms = role_notes.rooms_for_job(root/"project", config, meter=meter, scope="supplement")
    result = dict(status="blocked", request_sha256=digest(request))
    try:
        response = rooms.call("tester", request, schema)
        if prepare_test is not None:
            save(folder/"delivery.json", response)
            result["delivery_sha256"] = digest(response)
            response, values = prepare_test(response)
        if values is not None:
            from property_testing import bind_cases
            save(folder/"template.json", response)
            result.update(template_sha256=digest(response), values_sha256=digest(values))
            response = bind_cases(response, values)
        save(folder/"response.json", response)
        snapshot = {**group["code"], **group["tests"]}
        files, cases = additions(response, request, group["project"], snapshot)
        with tempfile.TemporaryDirectory(prefix="polyflow-extra-") as tmp:
            patch = make_patch(Path(tmp), snapshot, files)
        rooms.check(patch.decode())
        materialize(folder/"new-tests", files)
        (folder/"supplement.patch").write_bytes(patch)
        result.update(status="passed", registered=len(cases), patch_sha256=sha(patch),
                      response_sha256=digest(response))
    finally:
        meter.finish()
        result.update(calls=engine._public_calls(rooms), elapsed_ms=raw["elapsed_ms"],
                      usage=job_usage.summary({"state":"finished","_meter":raw,"result":result},details=True))
        save(folder/"meter.json", raw)
        save(folder/"receipt.json", result)
        print(folder.parent.name, result["status"], result["usage"]["total"]["total_tokens"], result["elapsed_ms"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--mode", choices=MODES)
    args = parser.parse_args()
    root, out = args.root.resolve(strict=True), args.out.resolve(strict=True)
    groups, config, _, requests = inputs(root, out)
    for mode in ([args.mode] if args.mode else MODES):
        if mode in requests:
            ask(root, out/mode/"tester", groups[mode], config, requests[mode])
        else:
            print(mode, "无需补测，不调用模型。")
