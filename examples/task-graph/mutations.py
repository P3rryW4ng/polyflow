"""Frozen faults and paired measurements for the approved shipping example."""
import argparse
from pathlib import Path
from statistics import median

from live_plan import MODELS, PROBE, engine
from common import HERE, WorkflowError, blobs, read, save, sha, snapshot_digest
from mutation_testing import Mutation, measure, variants
from project import inspect_project
from task_graph import verify_delivery
from role_notes import capture


MODES = ("serial", "parallel")


def shipping_faults(code):
    """A closed set tied to the original three-page example, not arbitrary projects."""
    label = "src/dispatch/label.py"
    original = code[label][0].decode()

    def replace_once(text, before, after):
        if text.count(before) != 1:
            raise WorkflowError("示例实现已变化，须重新核对预设变异位置。")
        return text.replace(before, after).encode()

    faults = [
        Mutation("zero", label, replace_once(original, '"今天发货"', '"0 天后发货"'),
                 "A1", "配送天数为 0 时公共文案应为今天发货。"),
        Mutation("three", label, replace_once(original, "{days}", "{4 if days == 3 else days}"),
                 "A1", "保留已有的 3 天后发货文案。"),
    ]
    for module, prefix, ref in (("listing","列表","B1"), ("detail","详情","C1")):
        path = f"src/dispatch/{module}.py"
        text = code[path][0].decode()
        # Identical to the two ignored-return variants in live_replay.py.
        ignored = ("from . import label\n\n"
                   "def render(days):\n"
                   "    label.render(days)\n"
                   '    value = "今天发货" if days == 0 else f"{days} 天后发货"\n'
                   f'    return "{prefix}｜" + value\n')
        bypass = (f'if days == 3:\n        return f"{prefix}｜{{days}} 天后发货"\n'
                  '    return f"')
        faults.extend([
            Mutation(module+"_prefix", path, replace_once(text, prefix+"｜", ""),
                     ref, f"订单{prefix}保留原前缀。"),
            Mutation(module+"_ignored", path, ignored.encode(), ref,
                     f"订单{prefix}零天显示的文案应随公共配送函数的返回值变化，保留原前缀。"),
            Mutation(module+"_three", path, replace_once(text, 'return f"', bypass), ref,
                     f"订单{prefix}原有三天场景也应使用公共配送函数的返回值并保留原前缀。"),
        ])
    return faults


def load_pair(root):
    inputs = read(root/"inputs.json")
    repo = root/"project"
    plan = read(root/"plan.json")
    if (str(repo) != inputs["config"]["workspace"] or not (repo/".git").is_dir()
            or sha(PROBE.read_bytes()) != inputs["probe_sha256"]):
        raise WorkflowError("实验项目或独立检查脚本发生变化。")
    config = dict(workspace=str(repo),input_root=str(repo),
                  roles={r:dict(backend="codex",model=m) for r,m in MODELS.items()})
    config["role_notes"] = capture(config)
    if config != inputs["config"]:
        raise WorkflowError("模型或岗位说明与原单不符。")
    base = inputs["base"]
    fixed = blobs(repo,base,[engine.INTEGRATION_SOURCE])[engine.INTEGRATION_SOURCE]
    if sha(fixed[0]) != inputs["integration_sha256"]:
        raise WorkflowError("集成测试发生变化。")
    matrix = read(root/"replay/matrix.json")
    groups = {}
    for mode in MODES:
        record = read(root/mode/"result.json")
        job = root/"state/jobs"/record["run_id"]
        report = record["result"]
        folder = verify_delivery(job,config,report)
        if (report["base_commit"] != base or report["status"] != "dual_subtasks_passed"
                or report["plan_digest"] != plan["plan_digest"] or report["split"] != plan["split"]
                or read(folder/"contract.json") != engine._contract(plan["split"])):
            raise WorkflowError("计划或验收依据与原单不符。")
        commit = report["final_commit"]
        project = inspect_project(repo,commit)
        code = blobs(repo,commit,project["production_files"])
        tests = blobs(repo,commit,project["test_files"])
        if engine.INTEGRATION_TARGET in tests:
            raise WorkflowError("固定集成测试路径被占用。")
        tests[engine.INTEGRATION_TARGET] = fixed
        check = matrix[mode][mode]
        if (project["profile"] != "python-unittest" or check["status"] != "passed"
                or check["source_commit"] != commit
                or snapshot_digest(code) != check["production_sha256"]
                or snapshot_digest(tests) != check["tests_sha256"]):
            raise WorkflowError("已验收源码或测试与原始回放不符。")
        groups[mode] = dict(tests=tests, code=code, project=project, commit=commit,
                            job=job.name, evidence=report["evidence_id"])
    if groups["serial"]["code"] != groups["parallel"]["code"]:
        raise WorkflowError("两组生产代码不一致，停止配对比较。")
    return groups, config, plan


def protocol(groups, faults):
    production = groups["serial"]["code"]
    variants_by_id = variants(production, faults)
    return dict(source=snapshot_digest(production), groups={
        mode:dict(job=g["job"],commit=g["commit"],tests=snapshot_digest(g["tests"]),evidence=g["evidence"])
        for mode,g in groups.items()}, samples={m.key:dict(source=snapshot_digest(variants_by_id[m.key]),
            path=m.path,acceptance=m.acceptance_id,behavior=m.behavior) for m in faults})


def repeat(source, tests, faults, folder):
    runs = [measure(source,tests,faults,folder/str(k)) for k in range(1,4)]
    def stable(row):
        return row["cases"], {key:item["failed"] for key,item in row["rows"].items()}
    if any(stable(r) != stable(runs[0]) for r in runs):
        raise WorkflowError("重复运行的用例结果不稳定，停止计分。")
    times=[r["elapsed_ms"] for r in runs]
    return {**runs[0],"elapsed_ms":median(times),"samples_ms":times}


def baseline(root, out):
    groups, _, _ = load_pair(root)
    source = groups["serial"]["code"]
    faults = shipping_faults(source)
    spec = protocol(groups, faults)
    previous = read(root/"replay/diagnostics.json")
    for page in ("listing","detail"):
        if previous[page]["serial"]["production_sha256"] != spec["samples"][page+"_ignored"]["source"]:
            raise WorkflowError("上轮的丢弃返回值反例不一致。")
    if out.is_relative_to(root) or out.is_relative_to(HERE):
        raise WorkflowError("请为新实验选择独立的新目录。")
    out.mkdir(mode=0o700,parents=True)
    save(out/"protocol.json",spec)
    oracle = measure(source,{"tests/test_fixed.py":(PROBE.read_bytes(),False)},faults,out/"oracle")
    if oracle["missed"]:
        raise WorkflowError("独立行为检查无法证明变异确实影响需求。")
    result={}
    for mode in MODES:
        row = repeat(source, groups[mode]["tests"], faults, out/mode/"before")
        result[mode]=row
        print(mode,row["detected"],row["count"],row["missed"],row["elapsed_ms"])
    save(out/"before.json",result)


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    p.add_argument("out",type=Path)
    args=p.parse_args()
    baseline(args.root.resolve(strict=True),args.out.resolve())
