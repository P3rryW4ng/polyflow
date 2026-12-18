"""Opt-in integer properties for isolated Python unittest supplements."""
import ast
from copy import deepcopy
from hashlib import sha256

from common import WorkflowError


def _integer(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise WorkflowError("属性输入必须为范围内的整数。")
    return value


def integer_cases(seed, *, maximum=1023, budget=96, examples=()):
    """Keep witnesses and boundaries, then stratify the remaining domain.

    The seed is independent of test outcomes. Hashing each stratum makes a
    recorded plan reproducible without relying on a Python random version.
    """
    _integer(seed, 0, 2**63-1)
    _integer(maximum, 1, 1_000_000)
    limit = min(_integer(budget, 2, 4096), maximum + 1)
    chosen = {0, maximum}
    try:
        for n in examples:
            chosen.add(_integer(n, 0, maximum))
            if len(chosen) > limit:
                raise WorkflowError("预算不足以保留已知例子和两端。")
    except TypeError as exc:
        raise WorkflowError("已知例子必须可迭代。") from exc
    if limit == maximum + 1:
        return tuple(range(limit))

    # Dense small values and neighbours of binary/decimal transitions.
    edges = set(range(16))
    for base in (2, 10):
        power = base
        while power <= maximum:
            edges.update((power-1, power, power+1))
            power *= base
    anchors = sorted(n for n in edges - chosen if n <= maximum)
    chosen.update(anchors[:max(0, (limit-len(chosen)) * 2 // 3)])
    # Draw once from each band of the remaining ranks. Map the ranks back
    # to integers, skipping anchors without constructing the entire domain.
    slots = limit - len(chosen)
    remaining = maximum + 1 - len(chosen)
    fixed = sorted(chosen)
    offset = 0
    for i in range(slots):
        start = i * remaining // slots
        stop = (i+1) * remaining // slots
        bits = sha256(f"v1/{seed}/{i}".encode()).digest()
        rank = start + int.from_bytes(bits, "big") % (stop-start)
        while offset < len(fixed) and fixed[offset] <= rank + offset:
            offset += 1
        chosen.add(rank + offset)
    return tuple(sorted(chosen))


def property_request(request):
    """Give the tester an iteration protocol only. No inputs or oracle."""
    if request["runner"] != "python-unittest":
        raise WorkflowError("属性补测仅接入 Python unittest。")
    return {**request, "role_contract": request["role_contract"] + """
本轮由程序提供非负整数输入，样本范围不定义业务上限。请自行归纳属性、适用的公开入口和可验证的断言。
在普通 test_* 方法中直接写 for days in POLYFLOW_CASES:，循环内用 with self.subTest(days=days): 定位输入。
所有适用入口都要使用整批输入，不筛选、不提前退出。不要自行枚举输入、定义或导入 POLYFLOW_CASES。
程序会将该常量填入测试文件。只交付可发现的测试，无需 main。"""}


def _check_loops(tree):
    """Validate the template interface. Runtime probes check actual coverage."""
    name = "POLYFLOW_CASES"
    uses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == name]
    loops = []
    for method in ast.walk(tree):
        if not isinstance(method, ast.FunctionDef) or not method.name.startswith("test_"):
            continue
        for loop in ast.walk(method):
            if not isinstance(loop, ast.For) or loop.iter not in uses:
                continue
            if not isinstance(loop.target, ast.Name) or not any(
                isinstance(call, ast.Call) and ast.unparse(call.func) == "self.subTest"
                and any(isinstance(v, ast.Name) and v.id == loop.target.id for v in ast.walk(call))
                for block in ast.walk(loop) if isinstance(block, ast.With)
                for call in (item.context_expr for item in block.items)
            ):
                raise WorkflowError("每个属性循环须用 subTest 标明输入。")
            if any(isinstance(n, (ast.Break, ast.Continue, ast.Return)) for n in ast.walk(loop)):
                raise WorkflowError("属性循环不得提前退出或跳过输入。")
            loops.append(loop.iter)
    if not loops or set(uses) != set(loops) or any(
        isinstance(n, ast.alias) and (n.asname or n.name.split(".")[0]) == name
        or isinstance(n, ast.arg) and n.arg == name
        or isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name
        for n in ast.walk(tree)
    ):
        raise WorkflowError("须直接遍历 POLYFLOW_CASES，不得重定义或截取。")


def bind_cases(response, values):
    """Bind plain data to one test file. No model code runs in the controller."""
    if not isinstance(values, (list, tuple)):
        raise WorkflowError("需要已封存的属性输入序列。")
    values = tuple(_integer(n, 0, 1_000_000) for n in values)
    if not 1 <= len(values) <= 4096 or tuple(sorted(set(values))) != values:
        raise WorkflowError("属性输入须非空、严格递增且不超预算。")
    files = response.get("files")
    if (not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
            or not all(isinstance(files[0].get(k), str) for k in ("path", "content"))):
        raise WorkflowError("属性补测须只交付一个独立测试文件。")
    result = deepcopy(response)
    file = result["files"][0]
    try:
        code = file["content"]
        _check_loops(ast.parse(code))
        file["content"] = code.rstrip() + "\n\n\nPOLYFLOW_CASES = " + repr(values) + "\n"
        compile(file["content"], file["path"], "exec")
    except SyntaxError as exc:
        raise WorkflowError("属性测试模板无法编译。") from exc
    return result
