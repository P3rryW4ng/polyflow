"""Read Vitest assertions without executing the test module."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
HISTORY = (EXAMPLE / "podcast/features/player/episode/action.test.ts").read_text()
NODE = shutil.which("node")
TYPESCRIPT = os.environ.get("POLYFLOW_TYPESCRIPT_PATH")
if not TYPESCRIPT and (tsc := shutil.which("tsc")):
    package = Path(tsc).resolve().parents[1]
    if (package / "lib/typescript.js").is_file():
        TYPESCRIPT = str(package)


@unittest.skipUnless(NODE and TYPESCRIPT, "Requires Node and TypeScript (POLYFLOW_TYPESCRIPT_PATH)")
class VitestInventoryTests(unittest.TestCase):
    def inventory(self, source):
        return subprocess.run([NODE, EXAMPLE / "vitest_inventory.cjs", TYPESCRIPT],
                              input=source, capture_output=True, timeout=10)

    def test_preserves_line_identity_across_cases(self):
        result = self.inventory(HISTORY.replace("\n", "\r\n").encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = json.loads(result.stdout)
        self.assertEqual([r["line"] for r in rows], [6, 7, 8, 9, 13, 14])
        self.assertEqual(rows[3], dict(line=9, quote=HISTORY.splitlines()[8].strip(),
                                       title="offline label", suite="episode controls",
                                       expected="联网后播放", call="episodeAction('offline', 'complete', false)",
                                       args=["offline", "complete", False]))
        self.assertEqual((rows[-1]["title"], rows[-1]["args"]), ("online label", ["online", "saving", True]))

    def test_uses_local_import_and_literal_values(self):
        source = r"""import { it, describe, expect } from "vitest";
import { label } from "../labels";
describe("delivery", () => {
  it("today", () => {
    expect(label("same\u0020day")).toBe("今天");
  });
});
"""
        result = self.inventory(source.encode())
        self.assertEqual(result.returncode, 0, result.stderr)
        row, = json.loads(result.stdout)
        self.assertEqual(row["args"], ["same day"])
        self.assertEqual(row["call"], r'label("same\u0020day")')

    def test_rejects_ambiguous_or_executable_history_without_partial_output(self):
        last = HISTORY.splitlines()[13].strip()
        for old, new in (
            ("'vitest'", "'other'"), ("'./action'", "'external'"),
            ("{ episodeAction }", "{ fn as episodeAction }"),
            ("{ episodeAction }", "{ type episodeAction }"),
            ("{ episodeAction }", "{ episodeAction, extra }"),
            ("online label", "offline label"), ("it(", "it.skip("),
            ("it(", "describe("), ("() =>", "async () =>"),
            ("() =>", "(x = run()) =>"), (last, "run();\n    " + last),
            (last, last + " " + last), (last, last.replace("true", "\ntrue")),
            (last, last.replace("episodeAction", "another")),
            (last, last.replace("'online'", "'offline'")),
            (last, last.replace("true", "read()")),
            (last, last.replace("true", "flag")),
            (last, last.replace("toBe", "toContain")),
            (last, last.replace("'继续播放'", "value")),
            (last, last.replace("expect(", "expect?.(")),
        ):
            with self.subTest(new=new):
                self.assertIn(old, HISTORY)
                result = self.inventory(HISTORY.replace(old, new).encode())
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
        for body in (b"process.exit(0)", HISTORY[:-3].encode(), HISTORY.encode() + b"//\xff"):
            with self.subTest(body=body[-15:]):
                self.assertNotEqual(self.inventory(body).returncode, 0)
