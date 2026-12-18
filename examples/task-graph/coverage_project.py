"""Discover the local gallery fixture's direct TypeScript exports and exact test calls."""
import json
from pathlib import Path
import posixpath
import subprocess

import rule_trial as trial
from common import sha, snapshot_digest, text_files
from intake import read_requirement
from rule_contract import DERIVE, DEVELOP, points, require
from schedule_trial import MODELS, digest
import role_notes

FIXTURE = Path(__file__).with_name("gallery-modules")
PARSER = Path(__file__).with_name("vitest_routes.cjs")


def project(fixture=FIXTURE):
    # Use the same pinned toolchain as the single-file comparison.
    shared, _ = trial.project()
    files = {p: v for p, v in shared.items() if "/" not in p}
    for path in fixture.rglob("*.ts"):
        if not {"node_modules", "coverage", "dist"}.intersection(path.parts):
            files[path.relative_to(fixture).as_posix()] = (path.read_bytes(), False)
    plan = trial.vitest.inspect(set(files), lambda k: files[k][0].decode(), json.loads(files["package.json"][0]))
    require(plan and plan["profile"] == trial.vitest.PROFILE, "示例须能发现原有的 Vitest 入口。")
    return files, plan


def route(runner, kind, body):
    result = subprocess.run([runner.node, PARSER, runner.dependencies/"typescript"],
                            input=json.dumps({kind:body.decode()}).encode(), env={"LANG":"en_US.UTF-8"},
                            capture_output=True, timeout=15)
    require(not result.returncode, "无法静态核对调用路径。" + result.stderr.decode(errors="replace")[:250])
    return json.loads(result.stdout)


def destination(path, link):
    spec = link["specifier"]
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), spec.removesuffix(".ts") + ".ts"))


def inventory(runner, tests, routes, inputs):
    rows, endpoints = [], {}
    for path, (body, _) in sorted(tests.items()):
        items = trial.inventory(runner, path, body)
        link = route(runner, "test", body)
        endpoint = destination(path, link)
        require(endpoint in routes and routes[endpoint]["name"] == link["imported"], "历史测试的目标无法解析。")
        endpoints[path] = endpoint
        route_info = routes[endpoint]
        for row in items:
            if "calls" in route_info:
                matching = [inputs[tag] for tag, values in route_info["calls"].items() if values == row["args"]]
                require(len(matching) == 1, "历史断言无法唯一追踪到业务输入。")
                args = matching[0]
            else:
                channel = route_info["channel"]
                args = row["args"] if channel is None else [channel, *row["args"]]
            require(args in inputs.values(), "历史断言调用超出公开参数域。")
            rows.append(dict(row, endpoint=endpoint, normalized=args))
    require(set(endpoints.values()) == set(routes), "本实验要求每个入口至少有一个测试文件。")
    return rows, endpoints


def prepare(root, runner, files):
    plan = runner.plan
    code = {p:files[p] for p in plan["production_files"]}
    tests = {p:files[p] for p in plan["test_files"]}
    roots = {r["target"] for r in plan["architecture"]["imports"]}
    require(len(roots)==1 and len(code)>1, "实验限单个共享函数和直接调用它的展示模块。")
    core, = roots
    signature = trial.signature(runner, code[core][0])
    inputs = points(signature)
    routes = {core:dict(name=signature["name"], prefix="", channel=None)}
    require(len(signature["parameters"]) == 3, "共享函数须有渠道、状态及布尔参数。")
    channels, states, flag = [p["values"] for p in signature["parameters"]]
    for path in sorted(code.keys()-roots):
        link = route(runner, "source", code[path][0])
        require(destination(path, link) == core and link["imported"] == signature["name"]
                and link["channel"] in channels and link["statuses"] == states and flag == [False, True],
                "展示模块不是受支持的直接转发。")
        routes[path] = link
    return assemble(root, runner, files, FIXTURE, code, tests, core, signature, routes)


def assemble(root, runner, files, fixture, code, tests, core, signature, routes):
    plan = runner.plan
    inputs = points(signature)
    rows, endpoints = inventory(runner, tests, routes, inputs)
    config = dict(workspace=str(root/"project"), roles={r:dict(backend="codex",model=m) for r,m in MODELS.items()})
    config["role_notes"] = role_notes.capture(config)
    doc = read_requirement("policy.md", fixture)
    common = dict(requirement=[doc], old_code=text_files(code, code))
    history = text_files(tests, tests)
    payloads = dict(
        coordinator=dict(common, role_contract=DERIVE + "\n仅判断共享函数的输出。页面前缀属于调用方。", signature=signature, inputs=inputs),
        developer=dict(common, role_contract=DEVELOP + "\n选择需要修改的一个生产文件，path 填原相对路径。"))
    binding = dict(project=snapshot_digest(files), lock=runner.lock_sha256, runner=digest(plan),
                   requirements=doc["sha256"], inventory=digest(rows), routes=digest(routes),
                   roles=digest(config["roles"]), notes=digest(config["role_notes"]["sha256"]),
                   parser=sha(PARSER.read_bytes()))
    return dict(config=config, scope=trial.SCOPE, runner=runner, payload=common | {"history":history},
                payloads=payloads, code=code, tests=tests, rows=rows, routes=routes, core=core,
                signature=signature, endpoints=endpoints, inputs=inputs, binding=binding,
                segments={s["id"]:s["text"] for s in doc["segments"]},
                settings={p:v for p,v in files.items() if p not in code and p not in tests})
