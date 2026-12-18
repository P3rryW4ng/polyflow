"""Offline comparison of model-selected inputs and a precommitted integer property."""
import argparse
import json
from pathlib import Path
import tempfile

from properties import NEW, PROPERTY, ORDER, SEEDS, bind_cases, digest, plans, property_request
from transfer_score import additions, read, restored, save, score, verify_exam, WorkflowError
from common import materialize
from project import run_checks

MATCHED = "model-days"

# Supplementary eligibility check only. Keep the original oracle's failures
# identifiable so an empty replacement cannot inflate the primary denominator.
EMPTY_PROBE = '''
standard_probe = probe

def probe(days):
    standard_probe(days)
    for api, module, prefix in (("listing", listing, "列表｜"), ("detail", detail, "详情｜")):
        with patch.object(label, "render", return_value=""):
            value = module.render(days)
        assertion(f"{api}_{days}_empty", lambda v=value, p=prefix: v == p)

'''.encode()


def qualify_properties(code, exam, dest):
    verified = verify_exam(code, exam, dest, probe_extension=EMPTY_PROBE)
    rows = read(dest/"1/result.json")["rows"]
    secondary = []
    for item in exam["faults"]:
        prefix = f"test_{Path(item['path']).stem}_{item['witness']}_"
        if not any(c["method_name"].startswith(prefix) and not c["method_name"].endswith("_empty")
                   for c in rows[item["key"]]["failed"]):
            secondary.append(item["key"])
    save(dest/"supplemental-only.json", secondary)
    return verified


def arm(seed):
    return PROPERTY if seed == SEEDS[0] else f"{PROPERTY}-{seed}"


def restore(folder, group):
    """Secondary seeds reuse the exact first response, with zero extra model calls."""
    parent = folder.parent
    design = read(parent.parent/"design.json")
    common = read(parent/"shared.json")
    if (design["data"] != plans() or design["primary_seed"] != SEEDS[0]
            or design["order"] != list(map(list, ORDER))
            or digest(common) != design["requests"][parent.name]):
        raise WorkflowError("采样计划或共享材料已改变。")
    if folder.name == NEW:
        return restored(folder, group)
    request = property_request(common)
    base = parent/PROPERTY
    primary = restored(base, group, expected_request=request)
    receipt = read(base/"receipt.json")
    template = read(base/"template.json")
    if (digest(request) != design["generated_requests"][parent.name]
            or digest(template) != receipt["template_sha256"]
            or digest(design["data"][0]["values"]) != receipt["values_sha256"]):
        raise WorkflowError("属性模板、输入协议或首批数据与封存不符。")
    batch, = [b for b in design["data"] if arm(b["seed"]) == folder.name]
    response = bind_cases(template, batch["values"])
    if response != read(base/"batches"/f"{batch['seed']}.json"):
        raise WorkflowError("属性用例不能由同一模板和原种子复现。")
    if folder.name == PROPERTY:
        if response != read(base/"response.json"):
            raise WorkflowError("首批测试与实际交付不同。")
        return primary
    extra, linked = additions(response, request, group["project"], {**group["code"], **group["tests"]})
    return extra, linked, {"elapsed_ms": 0, "total_tokens": 0}


# A separate observation on the clean implementation. No observer is present
# during scoring. Count the real inputs, not loop lengths or subtest counts.
OBSERVER = b'''import json
import sys

def observe(frame, event, value):
    if event != "return" or frame.f_code.co_name != "render":
        return
    api = frame.f_globals.get("__name__")
    if api in ("dispatch.listing", "dispatch.detail"):
        print("CALL=" + json.dumps([api.split(".")[1], frame.f_locals["days"], value]), file=sys.stderr)

sys.setprofile(observe)
'''


def observed(group, extra, linked, folder):
    with tempfile.TemporaryDirectory(prefix="polyflow-observe-") as tmp:
        materialize(Path(tmp), {**group["code"], **extra, "tests/test_000_observe.py": (OBSERVER, False)})
        check = run_checks(Path(tmp), "python-unittest", folder, record_assertions=True)
    if check["status"] != "passed" or check["executed"] != len(linked) or check["skipped"]:
        raise WorkflowError("补测在独立观察中未完整通过。")
    seen = {"listing": set(), "detail": set()}
    changed = {page: set() for page in seen}
    for line in (folder/"check.log").read_text().splitlines():
        if line.startswith("CALL="):
            page, n, actual = json.loads(line[5:])
            seen[page].add(n)
            prefix = {"listing": "列表｜", "detail": "详情｜"}[page]
            if actual != prefix + ("今天发货" if n == 0 else f"{n} 天后发货"):
                changed[page].add(n)
    return {"days": {k: sorted(v) for k,v in seen.items()},
            "changed_label": {k: sorted(v) for k,v in changed.items()}}


def require_batch(days, expected):
    if not expected or any(days.get(page) != list(expected) for page in ("listing", "detail")):
        raise WorkflowError("列表和详情实际收到的天数须分别与本批输入完全一致。")


def evaluate(root, out, exam, dest):
    # Secondary diagnostic: keep the property assertions, substitute the
    # union of the control tester's observed days on clean pages.
    selected = {}

    def checked(folder, group):
        mode = folder.parent.name
        obs = dest/"observation"/mode/folder.name
        if folder.name == MATCHED:
            expected = selected[mode]
            response = bind_cases(read(folder.parent/PROPERTY/"template.json"), expected)
            request = property_request(read(folder.parent/"shared.json"))
            extra, linked = additions(response, request, group["project"], {**group["code"], **group["tests"]})
            usage = {"elapsed_ms": 0, "total_tokens": 0}
            save(obs.parent/"matched-response.json", response)
        else:
            extra, linked, usage = restore(folder, group)
            if folder.name != NEW:
                batch, = [b for b in plans() if arm(b["seed"]) == folder.name]
                expected = batch["values"]
        evidence = observed(group, extra, linked, obs)
        save(obs/"coverage.json", evidence)
        if folder.name == NEW:
            selected[mode] = sorted(set().union(*evidence["days"].values()))
        else:
            require_batch(evidence["days"], expected)
        return extra, linked, usage

    score(root, out, exam, dest, arms=(NEW, *map(arm, SEEDS), MATCHED),
          restore=checked, qualify=qualify_properties)
    report = read(dest/"comparison.json")
    supplemental = read(dest/"qualification/supplemental-only.json")
    report["supplemental_only"] = supplemental
    for scores in report["groups"].values():
        for row in scores.values():
            primary_misses = sorted(set(row["missed"]) - set(supplemental))
            total = row["count"] - len(supplemental)
            row["primary"] = dict(count=total, detected=total-len(primary_misses), missed=primary_misses)
    save(dest/"comparison.json", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "out", "exam", "dest"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    evaluate(args.root.resolve(strict=True), args.out.resolve(strict=True),
             args.exam.resolve(strict=True), args.dest.resolve())
