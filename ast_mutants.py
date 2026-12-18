"""Deterministic, single-site mutations of changed Python functions."""

import ast
from collections import Counter
from copy import copy
from itertools import accumulate
from reprlib import repr as short_repr
from typing import NamedTuple


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_FLIP = {
    ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Is: ast.IsNot, ast.IsNot: ast.Is,
    ast.In: ast.NotIn, ast.NotIn: ast.In,
    ast.And: ast.Or, ast.Or: ast.And,
    ast.Add: ast.Sub, ast.Sub: ast.Add, ast.Mult: ast.Div, ast.Div: ast.Mult,
    ast.FloorDiv: ast.Div, ast.BitAnd: ast.BitOr, ast.BitOr: ast.BitAnd,
}
_BUILTINS = {"min": "max", "max": "min", "any": "all", "all": "any"}


def _changed_functions(tree, lines):
    # Assign nested changes to the innermost definition, including decorators.
    remaining = set(lines)
    functions = (n for n in ast.walk(tree) if isinstance(n, _FUNCTIONS))
    for fn in sorted(functions, key=lambda f: f.lineno, reverse=True):
        start = fn.decorator_list[0].lineno if fn.decorator_list else fn.lineno
        touched = {line for line in remaining if start <= line <= fn.end_lineno}
        if touched:
            remaining -= touched
            yield fn
        if not remaining:
            break


def _body(fn):
    pending = list(fn.body)
    while pending:
        node = pending.pop()
        if isinstance(node, _FUNCTIONS + (ast.ClassDef, ast.Lambda)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _edits(node):
    if isinstance(node, ast.Compare):
        for index, op in enumerate(node.ops):
            modified = copy(node)
            modified.ops = list(node.ops)
            modified.ops[index] = _FLIP[type(op)]()
            yield "comparison", node, f"({ast.unparse(modified)})"
    elif isinstance(node, (ast.BinOp, ast.BoolOp)) and type(node.op) in _FLIP:
        modified = copy(node)
        modified.op = _FLIP[type(node.op)]()
        if isinstance(node, ast.BoolOp):
            # A chain of three or more operands shares a single AST operator.
            modified.values = node.values[:2]
            if len(node.values) > 2:
                modified = ast.BoolOp(op=node.op, values=[modified, *node.values[2:]])
            yield "boolean", node, f"({ast.unparse(modified)})"
        else:
            yield "binary", node, f"({ast.unparse(modified)})"
    elif isinstance(node, (ast.If, ast.IfExp, ast.Assert)):
        if not isinstance(node.test, (ast.UnaryOp, ast.Constant)):
            yield "condition", node.test, f"(not ({ast.unparse(node.test)}))"
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.Not, ast.USub)):
        yield "remove_unary", node, f"({ast.unparse(node.operand)})"
    elif isinstance(node, ast.Constant):
        if type(node.value) is bool:
            yield "truth_value", node, str(not node.value)
        elif type(node.value) is int:
            yield "off_by_one", node, str(node.value + 1)
    elif isinstance(node, ast.Call):
        if isinstance(node.func, ast.Name) and node.func.id in _BUILTINS:
            yield "builtin", node.func, _BUILTINS[node.func.id]
        if len(node.args) == 1 and not node.keywords and not isinstance(node.args[0], ast.Starred):
            yield "remove_call", node, f"({ast.unparse(node.args[0])})"
    elif isinstance(node, ast.Return) and node.value is not None:
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            if node.value.value:
                yield "empty_string", node.value, '""'
        elif not isinstance(node.value, ast.Constant):
            yield "missing_result", node.value, "None"


class _Edit(NamedTuple):
    path: str
    function: int
    line: int
    operator: str
    start: int
    end: int
    replacement: str

    def groups(self):
        return self.path, (self.path, self.function), self.operator, (self.path, self.line)


def generate(source: dict[str, str], changed: dict[str, set[int]], limit: int = 8) -> list[dict[str, str]]:
    """Return up to limit independently compilable mutants, one file apiece."""
    if limit <= 0:
        return []
    data, candidates = {}, []
    for path in sorted(source.keys() & changed.keys()):
        if not path.endswith(".py") or not changed[path]:
            continue
        try:
            tree = ast.parse(source[path], filename=path)
        except (SyntaxError, ValueError):
            continue
        # AST column offsets count UTF-8 bytes, even for non-ASCII identifiers.
        data[path] = source[path].encode()
        offsets = list(accumulate((len(s) + 1 for s in data[path].split(b"\n")), initial=0))
        for fn in _changed_functions(tree, changed[path]):
            for node in _body(fn):
                for operator, target, replacement in _edits(node):
                    start = offsets[target.lineno - 1] + target.col_offset
                    end = offsets[target.end_lineno - 1] + target.end_col_offset
                    candidates.append(_Edit(path, fn.lineno, target.lineno, operator, start, end, replacement))

    counts, seen, results = Counter(), set(), []

    def rank(edit):
        file_count, function_count, kind_count, line_count = map(counts.__getitem__, edit.groups())
        return (file_count, function_count, edit.operator == "missing_result", kind_count,
                line_count, edit.line not in changed[edit.path], edit.line, edit.start)

    while candidates and len(results) < limit:
        edit = min(candidates, key=rank)
        candidates.remove(edit)
        raw = data[edit.path]
        content = (raw[:edit.start] + edit.replacement.encode() + raw[edit.end:]).decode()
        key = edit.path, content
        if key in seen or content == source[edit.path]:
            continue
        try:
            compile(content, edit.path, "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            continue
        seen.add(key)
        counts.update(edit.groups())
        before = raw[edit.start:edit.end].decode()
        reason = f"Line {edit.line} changes {short_repr(before)} to {short_repr(edit.replacement)}."
        results.append(dict(path=edit.path, content=content, operator=edit.operator, reason=reason))
    return results
