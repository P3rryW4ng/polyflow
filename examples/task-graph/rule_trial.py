"""Blind historical-test migration on a finite TypeScript API. No reference answers."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from schedule_trial import MODELS, digest, stage
from history_verify import unique_calls
from podcast_trial import inventory
from common import HERE, WorkflowError, materialize, read, save, sha, snapshot_digest, text_files
from intake import read_requirement
from providers import check_shape
import role_notes
import typescript_vitest as vitest
from rule_contract import (CONTRACT, DERIVE, DEVELOP, IMPLEMENTATION, INFER, TESTER,
                           points, require, resolve)

FIXTURE = Path(__file__).with_name("gallery")
DOMAIN = Path(__file__).with_name("vitest_domain.cjs")
SCOPE = "rule-extraction"


def signature(runner, body):
    raw = subprocess.run([runner.node, DOMAIN, runner.dependencies/"typescript"], input=body,
                         capture_output=True, timeout=15, env={"LANG": "en_US.UTF-8"})
    require(raw.returncode == 0, "无法安全提取有限输入域。" + raw.stderr.decode(errors="replace")[:300])
    return json.loads(raw.stdout)


def project():
    files = {p.relative_to(FIXTURE).as_posix(): (p.read_bytes(), False)
             for p in FIXTURE.rglob("*") if p.is_file() and p.suffix in (".json", ".ts")
             and not {"node_modules", "coverage", "dist"}.intersection(p.parts)}
    plan = vitest.inspect(set(files), lambda k: files[k][0].decode(), json.loads(files["package.json"][0]))
    require(plan and plan["profile"] == vitest.PROFILE and
            len(plan["test_files"]) == len(plan["production_files"]) == 1, "实验限单一纯函数与一个测试文件。")
    return files, plan


def prepare(root, policy, runner):
    files, plan = project()
    source, = plan["production_files"]
    test, = plan["test_files"]
    config = dict(workspace=str(root/"project"),
                  roles={r: dict(backend="codex", model=m) for r, m in MODELS.items()})
    config["role_notes"] = role_notes.capture(config)
    doc = read_requirement(policy, FIXTURE)
    doc["name"] = "policy.md"
    api = signature(runner, files[source][0])
    inputs = points(api)
    rows = inventory(runner, test, files[test][0])
    require(all(r["call"].startswith(api["name"]+"(") for r in rows), "旧断言未直接调用受测函数。")
    code, tests = {source: files[source]}, {test: files[test]}
    common = dict(requirement=[doc], old_code=text_files(code, code), signature=api)
    history = text_files(tests, tests)
    payloads = {
        "tester": dict(common, role_contract=INFER, history=history,
                       cases={r["id"]: r["quote"] for r in rows}),
        "coordinator": dict(common, role_contract=DERIVE, inputs=inputs),
        "developer": dict(common, role_contract=DEVELOP),
    }
    binding = dict(project=snapshot_digest(files), lock=runner.lock_sha256, runner=digest(plan),
                   requirements=doc["sha256"], inventory=digest(rows), api=digest(api),
                   roles=digest(config["roles"]), notes=digest(config["role_notes"]["sha256"]),
                   payloads=digest(payloads), parser=sha(DOMAIN.read_bytes()))
    cases = {r["title"]: (test, r["suite"], r["title"]) for r in rows}
    return dict(config=config, payloads=payloads, payload=payloads["tester"], scope=SCOPE, runner=runner,
                code=code, tests=tests, cases=cases, rows=rows, inputs=inputs, binding=binding,
                segments={s["id"]: s["text"] for s in doc["segments"]},
                settings={p: v for p, v in files.items() if p not in code and p not in tests})


def invoke(root, data, folder, role, schema):
    def task(rooms):
        payload = data["payloads"][role]
        save(folder/"input.json", payload)
        response = rooms.call(role, payload, schema)
        save(folder/"raw.json", response)
        require(check_shape(schema, response), "岗位答复结构不符。")
        return response
    stage(root, data["config"], folder, role, task, scope=SCOPE)


def sealed(folder, role, payload, schema):
    reply = read(folder/"result.json")
    call, = read(folder/"receipt.json")["calls"]
    require(check_shape(schema, reply) and read(folder/"input.json") == payload
            and read(folder/"raw.json") == reply and call["role"] == role and call["task"] == SCOPE
            and call["model"] == MODELS[role] and set(call["inputs"]) == set(payload) | {"private_note"},
            "岗位、输入或原始答复不一致。")
    unique_calls([folder])
    return reply


def decision(data, out):
    require(read(out/"binding.json") == data["binding"] and
            read(out/"project.json") == data["runner"].plan, "判定前项目或投递材料已改变。")
    answers = [sealed(out/name, name, data["payloads"][name], schema)
               for name, schema in (("tester", TESTER), ("coordinator", CONTRACT))]
    unique_calls([out/"tester", out/"coordinator"])
    resolution = resolve(data["segments"], data["inputs"], data["rows"], *answers)
    resolution.update(binding=digest(data["binding"]), answers=digest(answers))
    if resolution["state"] == "needs_clarification":
        resolution["question_id"] = digest(resolution)
    return resolution


def infer(root, data, out):
    out.mkdir(mode=0o700)
    save(out/"project.json", data["runner"].plan)
    save(out/"binding.json", data["binding"])
    invoke(root, data, out/"tester", "tester", TESTER)
    invoke(root, data, out/"coordinator", "coordinator", CONTRACT)
    verdict = decision(data, out)
    save(out/"decision.json", verdict)
    if verdict["state"] == "needs_clarification":
        save(out/"status.json", verdict)
        print(out.name, verdict["state"], verdict["question"])
        return
    require(verdict["changes"], "没有需迁移的旧断言。")
    invoke(root, data, out/"developer", "developer", IMPLEMENTATION)
    print(out.name, "independent decisions agree", len(verdict["changes"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--step", choices=("infer", "verify", "all"), default="all")
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(HERE):
        parser.error("请使用源码仓库外的新目录。")
    if args.step != "verify":
        out.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(prefix="polyflow-rules-") as tmp:
        root = Path(tmp).resolve()
        files, plan = project()
        materialize(root/"project", files)
        runner = vitest.prepare(root/"dependencies", files, plan)
        for name, policy in (("A", "clear.md"), ("B", "open.md")):
            data = prepare(root, policy, runner)
            if args.step != "verify":
                infer(root, data, out/name)
            if args.step != "infer":
                from rule_verify import verify
                verify(root, data, out/name)
        if args.step != "infer":
            from rule_verify import compare
            compare(out)


if __name__ == "__main__":
    main()
