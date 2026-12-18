"""Collect independent tester responses without opening the sealed exam."""
import argparse
from pathlib import Path
import re
from time import perf_counter_ns

from properties import PROPERTY, NEW, SEEDS, digest, dispatch, manifest, property_request
from mutations import MODES, load_pair
from live_plan import MODELS, engine
from common import HERE, TESTER, WorkflowError, obj, read, save, snapshot_digest, text_files
from business_boundaries import FINDINGS, GUIDE, neighbours, schedule, validated
from property_testing import bind_cases

BOUNDARY = "boundary-v1"
ORDER = (("serial", PROPERTY), ("serial", BOUNDARY), ("parallel", BOUNDARY),
         ("parallel", PROPERTY), ("plain", BOUNDARY))
SCHEMA = obj({**TESTER["properties"], "findings": FINDINGS})
FIXTURE = Path(__file__).with_name("boundary-fixture")
TASK = """本轮只交付一个新增的普通 tests/test_*.py 文件。依据 documents 的需求、公开函数和旧测试，
归纳公共输出的规则，并验证各调用方完整文案、参数传递和公共文案变化时的行为。保留原有接口和测试。
每个方法关联实际验证的验收项。不要读文件、检查实现细节、修改生产代码或声称已运行。
同一批生成输入用于所有相关入口，原有示例是证据，不枚举额外输入。只有程序能够执行测试。"""


def materials(root):
    groups, config, _ = load_pair(root)
    standards = dict(user=(HERE/"standards.md").read_text(), project={}, machine_rules=engine.load_policy(config))
    original = read(root/"inputs.json")
    if digest(standards) != original["standards_sha256"]:
        raise WorkflowError("项目标准与原实验不符。")
    groups["plain"] = groups["serial"]
    requests = {}
    for mode in (*MODES, "plain"):
        g = groups[mode]
        policy = original["request"]
        if mode != "plain":
            policy = (FIXTURE/"policy.md").read_text()
            code = {**g["code"], "src/dispatch/label.py": ((FIXTURE/"label.py").read_bytes(), False)}
            tests = {**g["tests"], "tests/test_policy.py": ((FIXTURE/"test_policy.py").read_bytes(), False)}
            g = groups[mode] = {**g, "code": code, "tests": tests}
        # Expose only the raw requirement, tracked production and existing tests.
        # Exclude historical verification hints and all prior fault descriptions.
        documents = {"policy.md": policy, **text_files(g["code"], g["code"]),
                     **text_files(g["tests"], g["tests"])}
        checks = [dict(id=key, check=goal, verification="test",
                       evidence=[dict(ref="policy.md", quote=policy)])
                  for key, goal in (("A1", "公共发货提示"), ("B1", "列表使用公共提示并保留前缀"),
                                    ("C1", "详情使用公共提示并保留前缀"))]
        request = dict(role_contract=TASK, contract=dict(acceptance=checks), documents=documents,
                       runner=g["project"]["profile"], owned_roots=g["project"]["test_roots"],
                       test_filename_patterns=["test_*.py"], standards=standards)
        requests[mode] = property_request(request)
    return groups, config, requests


def version(request, arm):
    if arm == PROPERTY:
        return request
    return {**request, "role_contract": request["role_contract"] + GUIDE}


def plan_inputs(request, arm, delivery):
    rules = validated(request["documents"], delivery["findings"]) if arm == BOUNDARY else []
    batches = [dict(seed=s, values=list(schedule(s, rules))) for s in SEEDS]
    info = [dict(item, points=neighbours(item, 1023)) for item in rules]
    return dict(rules=info, batches=batches)


def prepare(folder, request, arm, delivery):
    start = perf_counter_ns()
    data = plan_inputs(request, arm, delivery)
    save(folder/"sampling.json", dict(**data, generation_ns=perf_counter_ns()-start))
    template = {key: delivery[key] for key in TESTER["properties"]}
    for batch in data["batches"]:
        save(folder/"batches"/f"{batch['seed']}.json", bind_cases(template, batch["values"]))
    return template, data["batches"][0]["values"]


def design(groups, requests, exam_sha):
    return dict(exam_sha256=exam_sha, model=MODELS["tester"], order=list(map(list, ORDER)),
                seeds=list(SEEDS), primary=SEEDS[0], budget=96, maximum=1023,
                requests={m: digest(r) for m,r in requests.items()}, protocol=GUIDE,
                source={m:snapshot_digest(g["code"]) for m,g in groups.items()},
                tests={m:snapshot_digest(g["tests"]) for m,g in groups.items()},
                faults=12, categories={"boundary": 6, "other": 6}, controls=6, repeats=3,
                diagnostic="Swap primary input plans, never change assertions. Other seeds are sensitivity only.")


def run(root, out, exam_sha):
    if not re.fullmatch("[0-9a-f]{64}", exam_sha) or out.is_relative_to(root) or out.is_relative_to(HERE):
        raise WorkflowError("须提供新盲题摘要和独立输出目录。")
    groups, config, requests = materials(root)
    out.mkdir(mode=0o700)
    save(out/"design.json", design(groups, requests, exam_sha))
    for mode, request in requests.items():
        save(out/mode/"shared.json", request)
    threads = set()
    for mode, arm in ORDER:
        folder = out/mode/arm
        request = version(requests[mode], arm)
        usage = dispatch(root, folder, groups[mode], config, request, NEW, threads,
                         schema=SCHEMA if arm == BOUNDARY else TESTER,
                         prepare_test=lambda reply: prepare(folder, request, arm, reply))
        print(mode, arm, usage["elapsed_ms"], usage["total_tokens"])
    save(out/"seal.json", manifest(out))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("exam_sha256")
    args = p.parse_args()
    run(args.root.resolve(strict=True), args.out.resolve(), args.exam_sha256)
