"""Frozen Vitest line identities and their path-specific inputs."""
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from common import WorkflowError
import typescript_history as history
import typescript_trace as trace

FIXTURE = Path(__file__).resolve().parents[1] / "examples/task-graph/gallery-layers"
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")


class InventoryTests(unittest.TestCase):
    def setUp(self):
        flag = dict(name="on", values=[False, True])
        self.routes, self.chain = trace.resolve({
            "lib/a.ts": dict(name="read", parameters=[flag]),
            "lib/b.ts": dict(name="render", parameters=[flag], prefix=">>", specifier="./a",
                             imported="read", args=[{"not": "on"}]),
        })
        self.path = "tests/first.test.ts"
        self.runner = SimpleNamespace(node=Path("/opt/tools/bin/node"), dependencies=Path("/deps"),
                                      plan={"test_files": [self.path]})
        self.files = {self.path: (b"// frozen input", False)}
        self.item = dict(line=8, quote="expect(render(true)).toBe('>>Q')", suite="display", title="one",
                         expected=">>Q", args=[True])

    def inventory(self):
        return history.inventory(self.runner, self.files, self.routes, self.chain)

    def test_both_parsers_receive_only_the_snapshot_in_the_offline_sandbox(self):
        def run(argv, folder, env, *, stdin):
            self.assertEqual(argv[:2], ["/usr/bin/sandbox-exec", "-f"])
            self.assertIn("(deny network*)", Path(argv[2]).read_text())
            self.assertEqual(argv[3], str(self.runner.node))
            self.assertEqual(argv[5], "/deps/typescript")
            self.assertNotIn("NODE_OPTIONS", env)
            self.assertFalse((folder / self.path).exists())
            parser = Path(argv[4])
            self.assertEqual(parser.parent, folder)
            if parser.name == "vitest_inventory.cjs":
                self.assertEqual(argv[6:], ["--legacy-null"])
                self.assertEqual(stdin.read(), b"// frozen input")
                return 0, json.dumps([self.item]), b""
            self.assertEqual(parser.name, "vitest_routes.cjs")
            self.assertEqual(argv[6:], [])
            self.assertEqual(json.load(stdin), {"test": "// frozen input"})
            return 0, b'{"specifier":"../lib/b.ts","imported":"render"}', b""

        with patch("project._run_bounded", side_effect=run):
            row, = self.inventory()
        self.assertEqual(row, dict(self.item, file=self.path, entry="lib/b.ts", function="render",
                                   input="i1", core_args=[False]))

    def test_parser_failure_malformed_output_and_missing_snapshot_stop_the_inventory(self):
        for result in ((1, b"[]", b"error"), (0, b"broken", b""), (0, b"[]", b""), (0, rb'["\ud800"]', b"")):
            with patch("project._run_bounded", return_value=result), self.assertRaisesRegex(WorkflowError, self.path):
                self.inventory()
        self.files.clear()
        with self.assertRaisesRegex(WorkflowError, self.path):
            self.inventory()

    def test_inputs_and_prefixes_must_match_exactly(self):
        for item in (dict(args=["true"]), dict(args=[]), dict(expected=">Q")):
            with self.subTest(item=item), patch.object(history, "_read_test",
                    return_value=("lib/b.ts", "render", [self.item | item])), self.assertRaisesRegex(WorkflowError, ":8"):
                self.inventory()
        self.routes["lib/b.ts"]["calls"]["i2"] = [True]
        with patch.object(history, "_read_test", return_value=("lib/b.ts", "render", [self.item])), \
                self.assertRaisesRegex(WorkflowError, "唯一"):
            self.inventory()

    def test_keep_repeated_coverage_across_files_but_refuse_disagreement(self):
        self.files["tests/second.test.ts"] = self.files[self.path]
        self.runner.plan["test_files"] = list(reversed(self.files))
        for value in ("Q", "R"):
            first = ("lib/b.ts", "render", [self.item])
            second = ("lib/a.ts", "read", [dict(self.item, expected=value, args=[False])])
            with patch.object(history, "_read_test", side_effect=[first, second]):
                if value == "Q":
                    rows = self.inventory()
                    self.assertEqual([r["file"] for r in rows], list(self.files))
                    self.assertEqual([r["input"] for r in rows], ["i1", "i1"])
                else:
                    with self.assertRaisesRegex(WorkflowError, "second.test.ts:8.*冲突"):
                        self.inventory()

    def test_null_is_only_one_missing_enum_on_a_direct_core_call(self):
        params = [dict(name="channel", values=["web", "desk", "null"]),
                  dict(name="flag", values=[False, True])]
        self.routes, self.chain = trace.resolve({
            "lib/a.ts": dict(name="read", parameters=params),
            "lib/b.ts": dict(name="render", parameters=params, specifier="./a",
                             imported="read", args=[{"param": "channel"}, {"param": "flag"}])})
        core = self.routes["lib/a.ts"]["calls"]
        original = core.copy()
        def read(entry, args):
            parsed = (entry, self.routes[entry]["name"], [dict(self.item, args=args)])
            with patch.object(history, "_read_test", return_value=parsed):
                return self.inventory()[0]

        self.assertEqual(read("lib/a.ts", ["null", True])["input"], "i6")
        with self.assertRaises(WorkflowError):
            history.legacy_tag(["null", True])
        tags = [read("lib/a.ts", [None, flag])["input"] for flag in (True, False)]
        self.assertEqual(tags[0], history.legacy_tag([None, True]))
        self.assertNotEqual(*tags)
        self.assertEqual(core, original)
        for args in ([None, None], ["web", None], [None, "true"], [None, 1], [None], [None, True, False]):
            with self.subTest(args=args), self.assertRaisesRegex(WorkflowError, ":8"):
                read("lib/a.ts", args)
        with self.assertRaisesRegex(WorkflowError, ":8"):
            read("lib/b.ts", [None, True])
        self.routes["lib/a.ts"]["calls"] = {"i1": ["web", True], "i2": ["web", True], "i3": ["desk", False]}
        with self.assertRaisesRegex(WorkflowError, ":8"):
            read("lib/a.ts", [None, True])


@unittest.skipUnless(sys.platform == "darwin" and NODE and TYPESCRIPT, "Needs macOS sandbox-exec and TypeScript")
class CompilerInventoryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = {p.relative_to(FIXTURE).as_posix(): (p.read_bytes(), False)
                     for folder in ("lib", "specs") for p in (FIXTURE / folder).glob("*.ts")}
        sources = {p: v for p, v in cls.files.items() if p.startswith("lib/")}
        cls.runner = SimpleNamespace(node=Path(NODE).resolve(), dependencies=Path(TYPESCRIPT).resolve().parent,
                                     plan={"test_files": sorted(cls.files.keys() - sources.keys())})
        cls.routes, cls.chain = trace.resolve(trace.parse(cls.runner, sources))

    def test_preserves_all_thirteen_lines_and_real_arguments_of_five_layers(self):
        frozen = self.files.copy()
        rows = history.inventory(self.runner, self.files, self.routes, self.chain)
        self.assertEqual(frozen, self.files)
        self.assertEqual(len(rows), 13)
        self.assertEqual(len({(r["file"], r["title"]) for r in rows}), 6)
        self.assertEqual({r["entry"] for r in rows}, set(self.chain))
        for row in rows:
            self.assertEqual(row["quote"], self.files[row["file"]][0].decode().splitlines()[row["line"]-1].strip())
        self.assertEqual(rows[0], dict(file="specs/page.spec.ts", line=6,
            quote="expect(pageText('expired', false)).toBe('退票｜申请复核');", suite="线上退票页面",
            title="取消场次", entry="lib/page.ts", function="pageText", args=["expired", False],
            expected="退票｜申请复核", input="i6", core_args=["web", "expired", True]))
        self.assertEqual([(r["function"], r["line"]) for r in rows if r["input"] == "i6"],
                         [("pageText", 6), ("refundLabel", 8)])
        self.assertEqual([r["core_args"] for r in rows[-4:]], [
            ["desk", "expired", True], ["desk", "active", False],
            ["web", "expired", False], ["web", "active", False]])

    def test_bad_imports_dynamic_expressions_and_non_exact_assertions_stop_preview(self):
        path = "specs/page.spec.ts"
        runner = SimpleNamespace(**vars(self.runner))
        runner.plan = {"test_files": [path]}
        body = self.files[path][0]
        for old, new in ((b"../lib/page", b"../lib/service"), (b"pageText", b"other"),
                         (b"'expired'", b"'unknown'"), (b"false", b"lookup()"),
                         (b"toBe(", b"toContain("), (b"describe(", b"process.exit(0);\ndescribe(")):
            with self.subTest(new=new), self.assertRaisesRegex(WorkflowError, path):
                history.inventory(runner, {path: (body.replace(old, new), False)}, self.routes, self.chain)

    def test_null_literal_and_test_only_non_null_assertion_share_coverage(self):
        paths = ["specs/first.spec.ts", "specs/second.spec.ts"]
        runner = SimpleNamespace(**vars(self.runner))
        runner.plan = {"test_files": paths}
        body = self.files["specs/refund.spec.ts"][0]
        files = {path: (body.replace(b"'web', 'expired', true", value + b", 'expired', true"), False)
                 for path, value in zip(paths, (b"null", b"null!"), strict=True)}
        rows = history.inventory(runner, files, self.routes, self.chain)
        args = [None, "expired", True]
        legacy = [row for row in rows if row["input"] == history.legacy_tag(args)]
        self.assertEqual([r["file"] for r in legacy], paths)
        for row in legacy:
            self.assertEqual(row["args"], args)
            self.assertEqual(row["core_args"], args)
            self.assertEqual(row["expected"], "申请复核")
            self.assertEqual(row["quote"], files[row["file"]][0].decode().splitlines()[row["line"]-1].strip())
        files[paths[1]] = (files[paths[1]][0].replace("申请复核".encode(), "窗口复核".encode()), False)
        with self.assertRaisesRegex(WorkflowError, "second.spec.ts:8.*冲突"):
            history.inventory(runner, files, self.routes, self.chain)

    def test_rejects_indirect_null_expressions_and_duplicate_runtime_inputs(self):
        path = "specs/refund.spec.ts"
        runner = SimpleNamespace(**vars(self.runner))
        runner.plan = {"test_files": [path]}
        body = self.files[path][0]
        for new in (b"'null'", b"null!!", b"null as never", b"channel!", b"undefined"):
            source = body.replace(b"'web', 'expired', true", new + b", 'expired', true")
            with self.subTest(new=new), self.assertRaisesRegex(WorkflowError, path):
                history.inventory(runner, {path: (source, False)}, self.routes, self.chain)
        duplicate = body.replace(b"'desk', 'active', true", b"null, 'active', true").replace(
            b"'web', 'active', true", b"null!, 'active', true")
        with self.assertRaisesRegex(WorkflowError, path):
            history.inventory(runner, {path: (duplicate, False)}, self.routes, self.chain)
