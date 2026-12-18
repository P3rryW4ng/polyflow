"""Map frozen Vitest assertions to a previously resolved TypeScript chain."""
import re

from common import WorkflowError, canonical, sha
from typescript_trace import PARSERS, module_target, parse_source, require

ASSERTIONS = PARSERS / "vitest_inventory.cjs"
IMPORTS = PARSERS / "vitest_routes.cjs"


def _read_test(runner, path, body):
    """Read both the assertion and the subject import from the very same bytes."""
    require(path.endswith((".test.ts", ".spec.ts")) and len(body) <= 64000,
            f"{path} 超出历史测试的解析范围。")
    rows = parse_source(runner, ASSERTIONS, body, f"{path} 无法逐行确认独立的 Vitest 精确断言。",
                        options=("--legacy-null",))
    require(rows, f"{path} 没有可核对的断言。")
    link = parse_source(runner, IMPORTS, canonical({"test": body.decode("utf-8-sig")}),
                        f"{path} 无法确定直接导入的被测函数。")
    specifier = link["specifier"]
    require(re.fullmatch(r"\.\.?/[^\\?#\x00-\x1f]+", specifier), f"{path} 的导入路径无法确认。")
    return module_target(path, specifier), link["imported"], rows


def legacy_tag(args):
    """Stable identity outside the finite TypeScript domain, shared by plan and inventory."""
    require(args.count(None) == 1, "兼容调用须恰有一个 null。")
    return "legacy-" + sha(canonical(args))


def _resolve_input(args, route, core, direct, where):
    if None not in args:
        matches = [tag for tag, values in route["calls"].items() if values == args]
        require(len(matches) == 1 and matches[0] in core, f"{where} 无法唯一对应核心函数的输入。")
        tag = matches[0]
        return tag, list(core[tag])
    require(direct and args.count(None) == 1, f"{where} 仅支持直接调用核心函数且恰有一个 null。")
    index = args.index(None)
    variants = set()
    for values in core.values():
        if len(values) != len(args):
            continue
        row = list(values)
        value, row[index] = row[index], None
        if canonical(row) == canonical(args) and isinstance(value, str):
            variants.add(value)
    require(len(variants) >= 2, f"{where} null 须对应至少两个可核实的字符串枚举值。")
    return legacy_tag(args), list(args)


def inventory(runner, original, routes, chain):
    """Return all historical assertions or stop without publishing a partial list."""
    rows, outcomes = [], {}
    try:
        tests = runner.plan["test_files"]
        require(1 <= len(tests) <= 12 and len(set(tests)) == len(tests), "只核对 1 至 12 个历史测试文件。")
        core = routes[chain[-1]]["calls"]
        for path in sorted(tests):
            require(path in original, f"{path} 缺少基线测试文件。")
            entry, name, assertions = _read_test(runner, path, original[path][0])
            require(entry in routes and routes[entry]["name"] == name,
                    f"{path} 的导入路径和函数名与基线调用链不符。")
            route = routes[entry]
            prefix = route["prefix"]
            for item in assertions:
                where = f"{path}:{item['line']}"
                tag, core_args = _resolve_input(item["args"], route, core, entry == chain[-1], where)
                expected = item["expected"]
                require(expected.startswith(prefix), f"{where} 历史预期缺少调用链的完整前缀。")
                value = expected.removeprefix(prefix)
                require(outcomes.setdefault(tag, value) == value, f"{where} 同一核心输入的历史预期冲突。")
                rows.append(dict(file=path, line=item["line"], quote=item["quote"], suite=item["suite"],
                                 title=item["title"], entry=entry, function=name, args=item["args"],
                                 expected=expected, input=tag, core_args=core_args))
        return rows
    except WorkflowError:
        raise
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise WorkflowError("无法核对历史断言和基线调用链。") from exc
