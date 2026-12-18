"""Validate a tester's cited integer comparisons before changing a sample plan."""
import ast
from pathlib import PurePosixPath

from common import STR, WorkflowError, array, obj
from property_testing import integer_cases
from providers import check_shape

OPS = {ast.Eq: "==", ast.Lt: "<", ast.LtE: "<=", ast.Gt: ">", ast.GtE: ">="}
FINDINGS = array(obj(dict(value={"type": "integer"}, op={"type": "string", "enum": list(OPS.values())},
                          source=STR, condition=STR, reason=STR,
                          references=array(obj(dict(source=STR, quote=STR))))))
GUIDE = """
请自行从 documents 的需求、生产代码和已有测试中找出改变业务行为的整数临界条件，同时写出属性测试。
findings 每项给出 source（src 下的原文件路径）、condition（逐字引用去首尾空格的完整 if 行）、
op 和 value（原比较符及其右侧常量的实际整数值，不换算成第一个命中的数）。
reason 解释含等号与否、对应的行为、相关入口及旧测试已有覆盖和空缺。
references 逐字摘录相关的需求、已有测试或常量定义，给出 documents 中的原始路径和原文片段，
每项至少引用一条需求或旧测试，区分明确要求和代码推断。没有依据就返回空数组。
只报告 render 中可核对的入参与非负整数直接比较。不要把普通测试数据、格式数字或猜测当成阈值。
程序负责生成输入，不要列出要跑的数。"""


def _literal(node):
    if isinstance(node, ast.Constant) and type(node.value) is int and node.value >= 0:
        return node.value


def _comparisons(text):
    """Limited to a single top-level unary function with direct if guards."""
    tree = ast.parse(text)
    lines = text.splitlines()
    bindings = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            bindings[node.targets[0].id] = _literal(node.value)
    stores = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    functions = [f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == "render"]
    if len(functions) != 1 or ast.unparse(functions[0].args) != "days":
        return
    fn = functions[0]
    arg = fn.args.args[0].arg
    if arg in stores:
        return
    for stmt in fn.body:
        if not isinstance(stmt, ast.If):
            continue
        test = stmt.test
        if not (isinstance(test, ast.Compare) and len(test.ops) == 1 and type(test.ops[0]) in OPS
                and isinstance(test.left, ast.Name) and test.left.id == arg and test.end_lineno == stmt.lineno):
            continue
        rhs = test.comparators[0]
        value = _literal(rhs)
        if (isinstance(rhs, ast.Name) and stores.count(rhs.id) == 1
                and not any(isinstance(alias, ast.alias) and (alias.asname or alias.name) in (rhs.id, "*")
                            for alias in ast.walk(tree))):
            value = bindings.get(rhs.id)
        if value is not None:
            yield lines[stmt.lineno-1].strip(), OPS[type(test.ops[0])], value, stmt.lineno


def validated(documents, findings):
    """Corroborate a proposed threshold, never infer one just from a numeral."""
    if not check_shape(FINDINGS, findings) or len(findings) > 32:
        raise WorkflowError("边界说明格式无效或数量过多。")
    seen, result = set(), []
    for item in findings:
        path = item["source"]
        if path not in documents or not path.startswith("src/") or not path.endswith(".py"):
            raise WorkflowError("缺少对应的生产源码。")
        key = (item["condition"].strip(), item["op"], item["value"])
        matches = [line for text, op, value, line in _comparisons(documents[path]) if (text, op, value) == key]
        if len(matches) != 1 or (path, matches[0]) in seen or not item["reason"].strip():
            raise WorkflowError("比较条件、常量或说明无法唯一核实。")
        seen.add((path, matches[0]))
        external = False
        for ref in item["references"]:
            source, quote = ref["source"], ref["quote"]
            if source not in documents or not quote.strip() or quote not in documents[source]:
                raise WorkflowError("边界佐证无法在原文中定位。")
            external |= source.startswith("tests/") or PurePosixPath(source).suffix == ".md"
        if not external:
            raise WorkflowError("缺少需求或既有测试的原文佐证。")
        result.append(dict(item, line=matches[0]))
    return result


def neighbours(rule, maximum):
    n = rule["value"]
    if type(n) is not int or not 0 <= n <= maximum or rule["op"] not in OPS.values():
        raise WorkflowError("边界超出实验范围或比较符无效。")
    # Strict comparisons change behaviour one integer beyond the literal.
    left = n - (2 if rule["op"] == "<" else 1)
    right = n + (2 if rule["op"] == ">" else 1)
    return list(range(max(0, left), min(maximum, right) + 1))


def schedule(seed, rules, *, maximum=1023, budget=96):
    """Replace only the nearest unprotected points. Never enlarge the budget."""
    base = set(integer_cases(seed, maximum=maximum, budget=budget))
    required = {0, maximum}
    for rule in rules:
        required.update(neighbours(rule, maximum))
    if len(required) > len(base):
        raise WorkflowError("边界所需输入超过预算，无法进行等量对照。")
    spare = base - required
    for n in sorted(required - base):
        spare.remove(min(spare, key=lambda v: (abs(v-n), v)))
    return tuple(sorted(required | spare))
