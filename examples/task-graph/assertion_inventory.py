"""Read the synthetic shipping history without importing it."""
import ast
from io import BytesIO
from tokenize import detect_encoding

from common import WorkflowError

IMPORTS = "import unittest\nfrom dispatch import label\n"


def _method(tree):
    match tree.body:
        case [first, second, ast.ClassDef(body=[ast.FunctionDef() as method]) as cls]:
            if (first.lineno < second.lineno and cls.name not in {"unittest", "label"}
                    and method.name.startswith("test_")):
                # Compare the whole envelope, including decorators, bases and defaults.
                template = ast.parse(IMPORTS + "\nclass History(unittest.TestCase):\n"
                                     "    def test_history(self):\n        pass\n")
                template.body[-1].name = cls.name
                template.body[-1].body[0].name = method.name
                statements, method.body = method.body, [ast.Pass()]
                if ast.dump(tree) == ast.dump(template):
                    return method.name, statements
    raise WorkflowError("历史测试只能包含指定导入和一个 TestCase 的一个 test_ 方法。")


def _literals(statement):
    match statement:
        case ast.Expr(value=ast.Call(
            func=ast.Attribute(value=ast.Name(id="self"), attr="assertEqual"), keywords=[],
            args=[ast.Call(func=ast.Attribute(value=ast.Name(id="label"), attr="render"),
                           args=[ast.Constant(value=day)], keywords=[]),
                  ast.Constant(value=expected)])):
            if type(day) is int and day >= 0 and isinstance(expected, str):
                return day, expected
    raise WorkflowError(f"第 {statement.lineno} 行必须直接比较发货天数和完整字符串。")


def extract(source: str, body: bytes) -> list[dict]:
    try:
        # A coding cookie must not change what Python sees when it reads the original.
        if detect_encoding(BytesIO(body).readline)[0] != "utf-8":
            raise WorkflowError("历史测试必须使用 UTF-8。")
        text = body.decode()
        method, statements = _method(ast.parse(text))
    except (UnicodeError, SyntaxError, RecursionError) as exc:
        raise WorkflowError("无法解析历史测试。") from exc
    lines = text.splitlines()
    rows, seen = [], set()
    for statement in statements:
        line = statement.lineno
        day, expected = _literals(statement)
        quote = lines[line - 1].strip()
        if (day in seen or statement.end_lineno != line
                or ast.get_source_segment(text, statement) != quote):
            raise WorkflowError(f"第 {line} 行的断言必须独占一行且天数不能重复。")
        seen.add(day)
        rows.append(dict(id=f"{source}:{line}", source=source, line=line, method=method,
                         day=day, expected=expected, quote=quote, probe=f"test_line_{line}"))
    return rows


def isolate(rows) -> bytes:
    """Give each verified assertion its own unittest failure boundary."""
    methods = "".join(f"\n    def {row['probe']}(self):\n        {row['quote']}\n" for row in rows)
    return (IMPORTS + "\n\nclass AssertionProbes(unittest.TestCase):\n" + methods).encode()
