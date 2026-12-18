"""A blind transfer of the historical-test trial to a colocated Vitest project."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from history_trial import BRIEF, digest, propose
from schedule_trial import MODELS
from common import HERE, WorkflowError, materialize, read, save, sha, snapshot_digest, text_files
from intake import read_requirement
import role_notes
import typescript_vitest as vitest

FIXTURE = Path(__file__).with_name("podcast")
PARSER = Path(__file__).with_name("vitest_inventory.cjs")
RULE = "离线时，完整下载的节目也可以播放。未开始收听时按钮显示「开始播放」，已开始收听时显示「继续播放」。"


def project():
    files = {p.relative_to(FIXTURE).as_posix():(p.read_bytes(), False)
             for p in FIXTURE.rglob("*") if p.is_file() and p.suffix in (".json", ".ts")
             and not any(part in ("node_modules", "dist", "coverage") for part in p.parts)}
    plan = vitest.inspect(set(files), lambda k: files[k][0].decode(), json.loads(files["package.json"][0]))
    if not plan or plan["profile"] != vitest.PROFILE or len(plan["test_files"]) != 1:
        raise WorkflowError("本实验需要一个可以运行的单包 Vitest 项目和一个历史测试文件。")
    return files, plan


def inventory(runner, path, body):
    raw = subprocess.run([runner.node, PARSER, runner.dependencies/"typescript"], input=body,
                         capture_output=True, timeout=15, env={"LANG":"en_US.UTF-8"})
    if raw.returncode:
        raise WorkflowError("不支持的 Vitest 断言结构。" + raw.stderr.decode(errors="replace")[:300])
    return [dict(item, source=path, id=f"{path}:{item['line']}") for item in json.loads(raw.stdout)]


def reference(source):
    path = "features/player/domain/playable.ts"
    body, mode = source[path]
    old = b"return network === 'online';"
    if body.count(old) != 1:
        raise WorkflowError("播放条件的参考位置已变化。")
    return {**source, path:(body.replace(old, b"return network === 'online' || download === 'complete';"),mode)}


def prepare(root):
    files, plan = project()
    project_dir = root/"project"
    materialize(project_dir, files)
    config = dict(workspace=str(project_dir), roles={role:dict(backend="codex", model=model)
                                                    for role,model in MODELS.items()})
    config["role_notes"] = role_notes.capture(config)
    runner = vitest.prepare(root/"dependencies", files, plan)
    path, = plan["test_files"]
    rows = inventory(runner, path, files[path][0])
    policy = read_requirement("policy.md", FIXTURE)
    rules = [s["id"] for s in policy["segments"] if s["text"] == RULE]
    if len(rules) != 1:
        raise WorkflowError("合成题面的行为规则已变化，须重新核对评分依据。")
    source = {p:files[p] for p in plan["production_files"]}
    tests = {path:files[path]}
    settings = {k:v for k,v in files.items() if k not in source and k not in tests}
    payload = dict(role_contract=BRIEF + """
每个 case 为 cases 中的一个文件名及行号，按单条断言处理。同一 it 内也须逐条给出理由。
请自行核对需求和旧行为的差异，保留测试原来的排版、引号和分号。""",
                   requirement=[policy], old_code=text_files(source,source), history=text_files(tests,tests),
                   cases={row["id"]:row["quote"] for row in rows})
    target = reference(source)
    binding = dict(input_sha256=digest(payload), original=snapshot_digest(tests),
                   production=snapshot_digest(target), project=snapshot_digest(files),
                   settings=snapshot_digest(settings), lock=runner.lock_sha256, runner=digest(plan),
                   inventory=digest(rows), parser=sha(PARSER.read_bytes()), roles=digest(config["roles"]),
                   notes=digest(config["role_notes"]["sha256"]))
    cases = {r["title"]:(path, r["suite"], r["title"]) for r in rows}
    return dict(config=config, payload=payload, scope="podcast", rows=rows, cases=cases, binding=binding,
                settings=settings, code=source, target=target, tests=tests, runner=runner, decision={"ref":rules[0]},
                review_scope="""
请在 reason 中逐处核对变动及其他断言是否得到保留。区分 it 的通过情况与单条 expect 的证据。
code_quote 只能逐字摘录一条新增断言，保留分号，不含 diff 加号，不换行也不拼接。
如果退回，选择直接造成问题的那一行。""")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--step", choices=("propose","compare","verify","all"), default="all")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(HERE):
        parser.error("输出目录须在源码仓库外。")
    with tempfile.TemporaryDirectory(prefix="polyflow-podcast-") as tmp:
        root = Path(tmp).resolve()
        data = prepare(root)
        if args.step in ("propose", "all"):
            propose(root, data, out)
            save(out/"project.json", data["runner"].plan)
        if args.step in ("all","compare"):
            from podcast_review import compare
            compare(root, data, out)
        if args.step != "propose":
            from podcast_verify import verify
            verify(data, out)


if __name__ == "__main__":
    main()
