"""Offline replay. The supplied output directory must be new."""
import argparse
from pathlib import Path

from strengthen import inputs
from live_plan import MODELS, digest
from mutations import repeat
from common import WorkflowError, read, save, sha
from mutation_testing import additions, compare


def score(root, experiment, destination):
    groups, _, faults, requests = inputs(root, experiment)
    before = read(experiment/"before.json")
    if destination.is_relative_to(root):
        raise WorkflowError("请使用原工单以外的全新目录。")
    destination.mkdir(mode=0o700)
    result = {}
    contexts = set()
    for mode, g in groups.items():
        old = before[mode]
        if mode not in requests:
            result[mode] = dict(status="already_covered", added_calls=0)
            continue
        folder = experiment/mode/"tester"
        receipt = read(folder/"receipt.json")
        request, response = read(folder/"request.json"), read(folder/"response.json")
        call, = receipt["calls"]
        if (request != requests[mode] or receipt["status"] != "passed"
                or receipt["request_sha256"] != digest(request)
                or receipt["response_sha256"] != digest(response)
                or receipt["patch_sha256"] != sha((folder/"supplement.patch").read_bytes())
                or call["role"] != "tester" or call["model"] != MODELS["tester"]
                or call["foreign_markers"] or not call.get("thread_sha256")
                or call["thread_sha256"] in contexts):
            raise WorkflowError("补测请求、测试岗回执或独立上下文无法核实。")
        contexts.add(call["thread_sha256"])
        extra, registered = additions(response, request, g["project"], {**g["code"], **g["tests"]})
        if any((folder/"new-tests"/p).read_bytes() != body for p,(body,_) in extra.items()):
            raise WorkflowError("补充测试文件与实际交付不一致。")
        after = repeat(g["code"], {**g["tests"], **extra}, faults, destination/mode)
        gains = compare(old, after, faults, extra, registered)
        prior = read(root/mode/"usage.json")["roles"]["tester"]
        added = receipt["usage"]["roles"]["tester"]
        if (added["calls"] != 1 or prior["missing_usage_calls"] or added["missing_usage_calls"]
                or added["total_tokens"] != call["usage"]["total_tokens"]):
            raise WorkflowError("测试岗用量回执不完整。")
        result[mode] = dict(
            status="remaining_gaps" if after["missed"] else "covered",
            measures={k:{key:row[key] for key in ("detected","missed","count","elapsed_ms","samples_ms","tests_sha256")}
                      for k,row in (("before",old),("after",after))},
            recovered=gains, tests=[len(old["cases"]),len(after["cases"])],
            tester={key:dict(before=prior[key], added=added[key], after=prior[key]+added[key])
                    for key in ("total_tokens","input_tokens","output_tokens","elapsed_ms","calls")},
            model=call["model"], thread_sha256=call["thread_sha256"],
            output_patch=receipt["patch_sha256"])
        print(mode, old["detected"], "->", after["detected"], "of", after["count"],
              "missed", after["missed"], "time", after["elapsed_ms"])
    save(destination/"comparison.json", dict(
        protocol_sha256=digest(read(experiment/"protocol.json")), groups=result))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("experiment", type=Path)
    p.add_argument("destination", type=Path)
    a = p.parse_args()
    score(a.root.resolve(strict=True), a.experiment.resolve(strict=True), a.destination.resolve())
