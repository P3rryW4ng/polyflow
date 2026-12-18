"""Read-only baseline tracing for a single chain of finite TypeScript functions."""
from itertools import product
import json
from math import prod
import os
from pathlib import Path
import posixpath
import re
import subprocess
import tempfile

from common import WorkflowError, canonical
from typescript_vitest import _env

PARSERS = Path(__file__).resolve().parent / "examples/task-graph"
FORWARD = PARSERS / "vitest_forward.cjs"
LEAF = PARSERS / "vitest_domain.cjs"


def require(ok, message):
    if not ok:
        raise WorkflowError(message)


def parse_source(runner, parser, body, failure, *, options=()):
    """Run a bundled AST reader offline, passing snapshot data only on stdin."""
    from project import _run_bounded, _seatbelt
    try:
        with tempfile.TemporaryDirectory(prefix="pf-trace-") as tmp:
            folder = Path(tmp).resolve()
            scratch = folder / "scratch"
            scratch.mkdir()
            policy = folder / "trace.sb"
            policy.write_text(_seatbelt(folder, scratch, runner.node,
                                        [runner.dependencies, runner.node.parent.parent / "lib"]))
            script = folder / parser.name
            script.write_bytes(parser.read_bytes())
            with tempfile.TemporaryFile(dir=folder) as stream:
                stream.write(body)
                stream.seek(0)
                code, raw, _ = _run_bounded(
                    ["/usr/bin/sandbox-exec", "-f", str(policy), str(runner.node),
                     str(script), str(runner.dependencies / "typescript"), *options],
                    folder, dict(_env(scratch, runner.node), OPENSSL_CONF=os.devnull), stdin=stream)
            if not code:
                data = json.loads(raw)
                # Escaped lone surrogates are legal in JS strings but cannot enter UTF-8 receipts.
                canonical(data)
                return data
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise WorkflowError(failure) from exc
    raise WorkflowError(failure)


def parse(runner, sources, *, include_return=False):
    """Use the installed compiler offline. Never execute a project file."""
    require(2 <= len(sources) <= 12, "只核对 2 至 12 个文件的单一调用链。")
    steps = {}
    for path, (body, _) in sorted(sources.items()):
        require(path.endswith(".ts") and len(body) <= 64000, "超出可核对的 TypeScript 转发范围。")
        parser = LEAF if body.lstrip().startswith(b"export") else FORWARD
        options = ("--include-return",) if include_return and parser == LEAF else ()
        steps[path] = parse_source(runner, parser, body, f"{path} 无法确认唯一静态调用或参数映射，停止自动迁移。",
                                   options=options)
    return steps


def module_target(path, specifier):
    spec = specifier.removesuffix(".ts") + ".ts"
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), spec))


def mapped(arg, values):
    if "param" in arg:
        return values[arg["param"]]
    if "literal" in arg:
        return arg["literal"]
    if "not" in arg:
        return not values[arg["not"]]
    return arg["yes"] if values[arg["choose"]] else arg["no"]


def resolve(steps):
    """Resolve by module path and export. Never infer an edge from similar names."""
    routes = {}
    active = set()

    def visit(path):
        if path in routes:
            return routes[path]
        require(path not in active, "转发路径成环。")
        active.add(path)
        step = steps[path]
        params = step["parameters"]
        domains = [p["values"] for p in params]
        require(domains and 0 < prod(map(len, domains)) <= 64, "输入域不明确或大于 64 组。")
        args = list(product(*domains))
        chain, prefix = [path], step.get("prefix", "")
        if "specifier" not in step:
            calls = {f"i{i}": list(row) for i, row in enumerate(args, 1)}
        else:
            child = module_target(path, step["specifier"])
            require(child in steps and steps[child]["name"] == step["imported"],
                    f"{path} 的导入目标或导出名称无法确认。")
            downstream = visit(child)
            chain.extend(downstream["chain"])
            prefix += downstream["prefix"]
            by_args = {tuple(row):tag for tag, row in downstream["calls"].items()}
            calls = {}
            for row in args:
                values = dict(zip((p["name"] for p in params),row,strict=True))
                forwarded = tuple(mapped(arg,values) for arg in step["args"])
                tag = by_args.get(forwarded)
                require(tag and tag not in calls, f"{path} 存在越界或非唯一映射。")
                calls[tag] = list(row)
        active.remove(path)
        routes[path] = dict(name=step["name"], chain=chain, prefix=prefix, calls=calls)
        return routes[path]

    for path in steps:
        visit(path)
    longest = max((r["chain"] for r in routes.values()), key=len)
    require(len(longest) == len(steps), "未找到覆盖所有模块的唯一转发路径。")
    functions = [steps[path]["name"] for path in longest]
    require(all(re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,63}", name) for name in functions)
            and len(set(functions)) == len(functions), "函数名不明确，不显示简写调用链。")
    return routes, longest


def baseline(runner, original):
    """An optional hint for ordinary jobs. This never grants historical edit access."""
    try:
        sources = {p:original[p] for p in runner.plan["production_files"]}
        routes, chain = resolve(parse(runner, sources))
        return dict(state="resolved", functions=[routes[path]["name"] for path in chain])
    except (ValueError, KeyError, IndexError, TypeError, OSError, subprocess.SubprocessError, WorkflowError):
        return dict(state="unresolved")
