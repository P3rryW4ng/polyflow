"""Offline, paired business-boundary blind test and input-only crossover."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

from boundary_trial import (BOUNDARY, MODES, NEW, ORDER, PROPERTY, SEEDS, WorkflowError, bind_cases,
                            design, digest, manifest, materials, plan_inputs, read, save, version)
from common import TESTER, materialize, sha
from mutation_testing import additions, compare, measure
from mutations import repeat
from project import run_checks
from transfer_score import restored, samples

ORACLE = Path(__file__).with_name("boundary_oracle.py")
ENTRY_POINTS = ("label", "listing", "detail")


def qualify(code, exam, folder):
    faults, controls = [samples(exam, code, k, include_label=True) for k in ("faults", "controls")]
    if (Counter(Path(m.path).stem for m in faults) != {n: 4 for n in ENTRY_POINTS}
            or Counter(Path(m.path).stem for m in controls) != {n: 2 for n in ENTRY_POINTS}
            or Counter(i["category"] for i in exam["faults"]) != {"boundary": 6, "other": 6}):
        raise WorkflowError("盲题与预定分组不符。")
    probe = ORACLE.read_bytes()
    for item, mutation in zip(exam["faults"], faults):
        n = item["witness"]
        if type(n) is not int or not 0 <= n <= 1023:
            raise WorkflowError("盲题见证不在输入域内。")
        probe += f"\nwitness({Path(mutation.path).stem!r}, {mutation.key!r}, {n})\n".encode()
    tests = {"tests/test_oracle.py": (probe, False)}
    for i in ("1", "2"):
        result = measure(code, tests, faults + controls, folder/i)
        if set(result["missed"]) != {m.key for m in controls}:
            raise WorkflowError("独立判据未区分全部错误与等价实现。")
        for m in faults:
            if "test_"+m.key not in {r["method_name"] for r in result["rows"][m.key]["failed"]}:
                raise WorkflowError("给出的见证输入未复现故障。")
        failures = {k:r["failed"] for k,r in result["rows"].items()}
        if i == "2" and failures != previous:
            raise WorkflowError("独立判据结论不稳定。")
        previous = failures
    return faults, controls


OBSERVER = b'''import sys

def capture(frame, event, unused):
    if event == "call" and frame.f_code.co_name == "render":
        name = frame.f_globals.get("__name__")
        if name in ("dispatch.listing", "dispatch.detail", "dispatch.label"):
            print("ENTER", name, repr(frame.f_locals["days"]), file=sys.stderr)
sys.setprofile(capture)
'''


def coverage(g, extra, linked, values, folder):
    with tempfile.TemporaryDirectory(prefix="polyflow-inputs-") as tmp:
        materialize(Path(tmp), {**g["code"], **extra, "tests/test_000_capture.py": (OBSERVER, False)})
        check = run_checks(Path(tmp), "python-unittest", folder, record_assertions=True)
    if check["status"] != "passed" or check["executed"] != len(linked) or check["skipped"]:
        raise WorkflowError("新增测试没有完整通过。")
    seen = {n: set() for n in ENTRY_POINTS}
    for line in (folder/"check.log").read_text().splitlines():
        if line.startswith("ENTER "):
            _, module, n = line.split()
            seen[module.split(".")[-1]].add(json.loads(n))
    save(folder/"coverage.json", {k:sorted(v) for k,v in seen.items()})
    if any(sorted(v) != values for v in seen.values()):
        raise WorkflowError(f"实测输入与计划不符，见 {folder}")


def replay_arm(folder, group, request, threads):
    arm = folder.name
    request = version(request, arm)
    _, _, usage = restored(folder, group, expected_request=request)
    raw = read(folder/"delivery.json")
    receipt = read(folder/"receipt.json")
    call, = receipt["calls"]
    data = plan_inputs(request, arm, raw)
    template = {key: raw[key] for key in TESTER["properties"]}
    record = read(folder/"sampling.json")
    record.pop("generation_ns")
    if (record != data or template != read(folder/"template.json")
            or digest(raw) != receipt["delivery_sha256"]
            or digest(template) != receipt["template_sha256"]
            or digest(data["batches"][0]["values"]) != receipt["values_sha256"]
            or call["strategy"] != NEW or call["thread_sha256"] in threads):
        raise WorkflowError("补测、依据、输入计划或测试岗上下文不符。")
    threads.add(call["thread_sha256"])
    for batch in data["batches"]:
        response = bind_cases(template, batch["values"])
        if (response != read(folder/"batches"/f"{batch['seed']}.json")
                or batch["seed"] == SEEDS[0] and response != read(folder/"response.json")):
            raise WorkflowError("无法从测试岗回执复现封存的测试。")
    return dict(template=template, request=request, data=data, usage=usage)


def verify(root, out, exam):
    if manifest(out) != read(out/"seal.json"):
        raise WorkflowError("封存的测试或输入有变动。")
    groups, _, requests = materials(root)
    if design(groups, requests, sha(exam.read_bytes())) != read(out/"design.json"):
        raise WorkflowError("原项目、配置、测试、输入材料或新题摘要已改变。")
    threads = set()
    arms = {}
    for mode, arm in ORDER:
        if read(out/mode/"shared.json") != requests[mode]:
            raise WorkflowError("共享材料已改变。")
        arms[mode, arm] = replay_arm(out/mode/arm, groups[mode], requests[mode], threads)
    return groups, arms


def supplemented(group, source, values, folder):
    response = bind_cases(source["template"], values)
    snapshot = {**group["code"], **group["tests"]}
    extra, linked = additions(response, source["request"], group["project"], snapshot)
    coverage(group, extra, linked, values, folder/"observation")
    return extra, linked


def evaluate(root, out, exam, dest):
    if any(dest.is_relative_to(p) for p in (root, out, exam.parent)):
        raise WorkflowError("请使用独立评分目录。")
    groups, arms = verify(root, out, exam)
    dest.mkdir(mode=0o700)
    plain = arms["plain", BOUNDARY]
    supplemented(groups["plain"], plain, plain["data"]["batches"][0]["values"], dest/"plain")
    paper = read(exam)
    faults, controls = qualify(groups["serial"]["code"], paper, dest/"qualification")
    categories = {item["key"]:item["category"] for item in paper["faults"]}
    report = dict(exam=sha(exam.read_bytes()), seal=digest(manifest(out)), categories=categories,
                  plain=dict(usage=plain["usage"], rules=plain["data"]["rules"]), groups={})
    for m in MODES:
        g = groups[m]
        code = g["code"]
        baseline = measure(code, g["tests"], faults, dest/m/"original")
        scores = report["groups"][m] = {}
        order = (PROPERTY, BOUNDARY) if m == "serial" else (BOUNDARY, PROPERTY)
        pairs = [(arm, arm, i) for i in range(len(SEEDS)) for arm in order]
        pairs.extend([(PROPERTY, BOUNDARY, 0), (BOUNDARY, PROPERTY, 0)])
        for template, provider, i in pairs:
            key = f"{template}-{provider}-{SEEDS[i]}"
            folder = dest/m/key
            source = arms[m, template]
            values = arms[m, provider]["data"]["batches"][i]["values"]
            extra, linked = supplemented(g, source, values, folder)
            tests = {**g["tests"], **extra}
            checks = repeat(code, tests, faults, folder/"exam")
            recovered = compare(baseline, checks, faults, extra, linked)
            valid = measure(code, tests, controls, folder/"controls")
            if valid["cases"] != checks["cases"]:
                raise WorkflowError("对照与盲题执行的测试集合不同。")
            hits = sorted(set(categories) - set(checks["missed"]))
            row = scores[key] = dict(template=template, provider=provider, seed=SEEDS[i],
                  usage=source["usage"] if template == provider and i == 0 else None,
                  inputs=values, tests=checks["tests_sha256"], median_ms=checks["elapsed_ms"],
                  samples_ms=checks["samples_ms"], hits=hits, missed=checks["missed"],
                  detected=checks["detected"], recovered=sorted(recovered),
                  by_category=Counter(categories[k] for k in hits),
                  false_alarms=[v.key for v in controls if v.key not in valid["missed"]],
                  correct_versions=len(controls)+1)
            print(m, key, len(hits), row["false_alarms"], row["missed"])
            save(folder/"summary.json", row)
    save(dest/"comparison.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("root", "out", "exam", "dest"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    evaluate(args.root.resolve(strict=True), args.out.resolve(strict=True),
             args.exam.resolve(strict=True), args.dest.resolve())
