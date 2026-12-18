"""Inspect one TypeScript forwarding function without loading its dependencies."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

PARSER = Path(__file__).resolve().parents[1] / "examples/task-graph/vitest_forward.cjs"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")
SOURCE = """import { caption } from '../policy/refund';

export function action(state: 'Z-1' | 'A_2', active: boolean, online: boolean): string {
  return '订单｜' + caption(online ? 'web' : 'desk', state, !active);
}
"""
DIRECT = """import { label } from "./missing";
export function title(mark: boolean): string { return label(mark); }
"""


@unittest.skipUnless(NODE and TYPESCRIPT, "Requires Node and TypeScript (POLYFLOW_TYPESCRIPT_PATH)")
class VitestForwardTests(unittest.TestCase):
    def parse(self, source):
        return subprocess.run([NODE, PARSER, TYPESCRIPT],
                              input=source if isinstance(source, bytes) else source.encode(),
                              capture_output=True, timeout=10)

    def forward(self, source):
        result = self.parse(source)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rejected(self, source):
        result = self.parse(source)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)

    def test_preserves_domains_and_maps_arguments_in_call_order(self):
        self.assertEqual(self.forward(SOURCE), dict(
            name="action", specifier="../policy/refund", imported="caption", prefix="订单｜",
            parameters=[dict(name="state", values=["Z-1", "A_2"]),
                        dict(name="active", values=[False, True]),
                        dict(name="online", values=[False, True])],
            args=[dict(choose="online", yes="web", no="desk"), {"param": "state"}, {"not": "active"}]))

    def test_accepts_plain_forward_and_typed_constants_without_resolving_import(self):
        source = DIRECT.replace("label(mark)", r'label(false, mark, "\u0077eb", true)')
        self.assertEqual(self.forward(source), dict(
            name="title", specifier="./missing", imported="label", prefix="",
            parameters=[dict(name="mark", values=[False, True])],
            args=[dict(literal=False), dict(param="mark"), dict(literal="web"), dict(literal=True)]))

    def test_rejects_nonlocal_ambiguous_or_type_only_imports(self):
        for clause in ("label", "* as label", "{ alias as label }", "{ label, extra }",
                       "type { label }", "{ type label }", "other, { label }"):
            with self.subTest(clause=clause):
                self.rejected(DIRECT.replace("{ label }", clause))
        for specifier in ("external", "/absolute", "./module?raw", "./"):
            with self.subTest(specifier=specifier):
                self.rejected(DIRECT.replace("./missing", specifier))

    def test_rejects_invalid_or_extra_source_and_nonstandard_declarations(self):
        self.rejected(SOURCE.encode() + b"//\xff")
        for source in (SOURCE[:-3], "import './other';\n" + SOURCE, SOURCE + "process.exit(0);",
                       SOURCE.replace("export ", "export default "), SOURCE.replace("export ", ""),
                       SOURCE.replace("function", "async function"), SOURCE.replace("function", "function*"),
                       SOURCE.replace("action(", "action<T>("), SOURCE.replace(": string", ""),
                       SOURCE.replace("return", "const x = 0; return"),
                       SOURCE.replace("return", "if (online) return 'x'; return")):
            with self.subTest(source=source):
                self.rejected(source)

    def test_rejects_shadowing_optional_bindings_and_invalid_domains(self):
        for name in ("this", "label", "title", "arguments", "await"):
            with self.subTest(name=name):
                self.rejected(DIRECT.replace("mark", name))
        self.rejected(DIRECT.replace("title", "label"))
        self.rejected(DIRECT.replace("mark: boolean", "").replace("label(mark)", "label(true)"))
        for parameter in ("mark: boolean, mark: boolean", "...mark: boolean", "mark?: boolean",
                          "mark: boolean = true", "{ mark }: boolean", "mark", "mark: string",
                          "mark: true | false", "mark: 'a' | 1", "mark: 'a' | ''", r"mark: 'a' | '\u0061'"):
            with self.subTest(parameter=parameter):
                self.rejected(DIRECT.replace("mark: boolean", parameter))

    def test_rejects_indirect_calls_and_dynamic_prefixes(self):
        for expr in ("other(mark)", "label?.(mark)", "label<string>(mark)", "label.call(null, mark)",
                     "(mark ? label : other)(mark)", "import('./missing')", "label(mark) + 'suffix'",
                     "'' + label(mark)", "prefix + label(mark)", "'x' || label(mark)", "label(mark)!"):
            with self.subTest(expr=expr):
                self.rejected(DIRECT.replace("label(mark)", expr))

    def test_requires_one_use_of_each_parameter_and_known_argument_semantics(self):
        for args in ("", "true", "mark, mark", "mark, !mark", "mark, mark ? 'a' : 'b'",
                     "mark, external", "mark, read()", "mark, 0", "...mark", "!!mark",
                     "mark ? 'a' : 'a'", "mark ? 'a' : read()", "mark ? true : false",
                     "!mark ? 'a' : 'b'", "mark && true", "mark as boolean"):
            with self.subTest(args=args):
                self.rejected(DIRECT.replace("label(mark)", f"label({args})"))
        for expr in ("!state", "state ? 'web' : 'desk'"):
            with self.subTest(expr=expr):
                self.rejected(SOURCE.replace(", state,", f", {expr},"))
