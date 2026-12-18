"""Identify direct TypeScript presentation calls and Vitest subject imports."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")
SOURCE = """import { refundLabel } from '../policy/refund';

export function orderAction(status: 'active' | 'used' | 'expired', cancelled: boolean): string {
  return '订单｜' + refundLabel('web', status, cancelled);
}
"""
TEST = """import { it, expect, describe } from 'vitest';
import { refundLabel } from '../../lib/policy/refund';

describe('退票', () => {
  it('线上', () => {
    expect(refundLabel('web', 'expired', true)).toBe('已过期');
  });
});
"""


@unittest.skipUnless(NODE and TYPESCRIPT, "Requires Node and TypeScript (POLYFLOW_TYPESCRIPT_PATH)")
class VitestRoutesTests(unittest.TestCase):
    def parse(self, data):
        return subprocess.run([NODE, EXAMPLE / "vitest_routes.cjs", TYPESCRIPT],
                              input=data if isinstance(data, bytes) else json.dumps(data).encode(),
                              capture_output=True, timeout=10)

    def route(self, **data):
        result = self.parse(data)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rejected(self, data):
        result = self.parse(data)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertTrue(result.stderr)

    def test_reads_the_forwarded_arguments_and_prefix(self):
        self.assertEqual(self.route(source=SOURCE), dict(
            name="orderAction", specifier="../policy/refund", imported="refundLabel",
            prefix="订单｜", channel="web", statuses=["active", "used", "expired"]))

    def test_preserves_literal_values_and_domain_order_without_loading_imports(self):
        source = r"""import { caption } from "./missing";
export function banner(state: "Z-1" | "A_2", flag: boolean): string {
  return "提示\u0020" + caption("mobile", state, flag);
}
"""
        self.assertEqual(self.route(source=source), dict(
            name="banner", specifier="./missing", imported="caption",
            prefix="提示 ", channel="mobile", statuses=["Z-1", "A_2"]))

    def test_reads_the_test_subject_import(self):
        self.assertEqual(self.route(test=TEST),
                         dict(specifier="../../lib/policy/refund", imported="refundLabel"))

    def test_rejects_ambiguous_and_indirect_imports(self):
        for new in ("{ label as refundLabel }", "type { refundLabel }", "{ type refundLabel }",
                    "{ refundLabel, other }", "* as refundLabel", "refundLabel"):
            for key, text in (("source", SOURCE), ("test", TEST)):
                with self.subTest(key=key, new=new):
                    self.rejected({key: text.replace("{ refundLabel }", new)})
        self.rejected(dict(test=TEST.replace("../../lib/policy/refund", "external")))

    def test_rejects_side_effects_and_changed_call_semantics(self):
        for old, new in (
            ("export ", "process.exit(0); export "), ("export ", "export default "),
            ("function", "async function"), ("orderAction", "refundLabel"),
            ("return ", "if (cancelled) return 'x'; return "),
            ("'订单｜'", "prefix"), (" + ", " || "), ("refundLabel(", "other("),
            ("refundLabel(", "refundLabel?.("), ("refundLabel(", "refundLabel<string>("),
            ("'web'", "read()"), ("status, cancelled", "cancelled, status"),
            ("status, cancelled", "status, !cancelled"), ("status, cancelled", "status, false"),
            ("status, cancelled", "status, cancelled, true"), (";\n}", "; process.exit(0);\n}"),
        ):
            with self.subTest(new=new):
                self.assertIn(old, SOURCE)
                self.rejected(dict(source=SOURCE.replace(old, new)))

    def test_rejects_invalid_domains_and_shadowed_bindings(self):
        for old, new in (
            ("'active' | 'used' | 'expired'", "string"), ("'used'", "1"),
            ("'used'", r"'\u0061ctive'"), ("cancelled: boolean", "cancelled?: boolean"),
            ("boolean", "boolean = true"), ("boolean", "string"),
            ("cancelled", "status"), ("cancelled", "refundLabel"),
        ):
            with self.subTest(new=new):
                self.rejected(dict(source=SOURCE.replace(old, new)))

    def test_rejects_invalid_requests_without_partial_output(self):
        for data in (None, {}, dict(source=SOURCE, test=TEST), dict(source=1), dict(other=SOURCE),
                     dict(source=SOURCE[:-3]), dict(test=TEST[:-3]), b'{', b'{"source":"\xff"}'):
            with self.subTest(data=data):
                self.rejected(data)
