"""Read finite input domains from a single pure TypeScript function."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")
if not TYPESCRIPT and (tsc := shutil.which("tsc")):
    package = Path(tsc).resolve().parents[1]
    if (package / "lib/typescript.js").is_file():
        TYPESCRIPT = str(package)

SOURCE = """export function pick(axis: 'Z-1' | 'A_2', mark: "c" | "a" | "b", flip: boolean): string {
  if (!flip && (axis === 'Z-1' || mark !== "a")) {
    return "左";
  } else {
    return flip ? mark : axis;
  }
}
"""


@unittest.skipUnless(NODE and TYPESCRIPT, "Requires Node and TypeScript (POLYFLOW_TYPESCRIPT_PATH)")
class VitestDomainTests(unittest.TestCase):
    def domain(self, source):
        return subprocess.run([NODE, EXAMPLE / "vitest_domain.cjs", TYPESCRIPT],
                              input=source, capture_output=True, timeout=10)

    def rejected(self, source):
        result = self.domain(source)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)

    def test_preserves_declaration_order_and_boolean_values(self):
        result = self.domain(SOURCE.encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {
            "name": "pick",
            "parameters": [
                {"name": "axis", "values": ["Z-1", "A_2"]},
                {"name": "mark", "values": ["c", "a", "b"]},
                {"name": "flip", "values": [False, True]},
            ],
        })

    def test_reads_a_different_signature_without_an_output_table(self):
        result = self.domain(b"export function f(x: boolean) { if (x) return '1'; return '0'; }")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout),
                         {"name": "f", "parameters": [{"name": "x", "values": [False, True]}]})

    def test_rejects_ambiguous_or_invalid_source(self):
        for src in ("import './x';\n" + SOURCE, SOURCE + "const x = 1;", SOURCE + SOURCE,
                    SOURCE.replace("export ", ""), SOURCE.replace("export ", "export default "),
                    SOURCE.replace("function", "async function"), SOURCE.replace("pick(", "pick<T>("),
                    SOURCE.replace("function", "function*"), SOURCE[:-3],
                    "export function f() { return 'x'; }"):
            with self.subTest(src=src):
                self.rejected(src.encode())
        self.rejected(SOURCE.encode() + b"//\xff")

    def test_rejects_unknown_and_ambiguous_inputs(self):
        for param in ("x", "x: string", "x: Item", "x: true | false", "x: 'a' | 1",
                      "x: '' | 'a'", "x: 'a b' | 'z'", "x: '字' | 'z'", r"x: 'z' | '\u007a'",
                      "x?: boolean", "x: boolean = true", "...x: boolean", "{x}: boolean",
                      "x: boolean, x: boolean", "this: boolean"):
            with self.subTest(param=param):
                self.rejected(f"export function f({param}) {{ return 'x'; }}".encode())

    def test_checks_every_branch_without_evaluating_it(self):
        for body in ("return other;", "return x.value;", "return x == true;", "return x = false;",
                     "return x ? 'a' : run();", "if (x && read()) return 'b'; return 'a';",
                     "if (x) return 'a'; else { x = true; return 'b'; }",
                     "return 'a'; process.exit(0);", "const y = x; return 'a';",
                     "while (x) return 'a';", "return;", ""):
            with self.subTest(body=body):
                self.rejected(f"export function f(x: boolean) {{ {body} }}".encode())
