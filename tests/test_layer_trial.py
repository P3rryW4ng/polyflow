"""Caller mapping and stop-before-edit tests for finite forwarding chains."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from common import WorkflowError, read
import typescript_trace as trace

ROOT = Path(__file__).resolve().parents[1]
with patch.object(sys, "path", [str(ROOT / "examples/task-graph"), *sys.path]):
    import layer_trial as migration


def layers():
    channels = dict(name="channel", values=["desk", "web"])
    flag = dict(name="web", values=[False, True])
    live = dict(name="live", values=[False, True])
    return {
        "base.ts": dict(name="base", parameters=[channels, live]),
        "repo.ts": dict(name="bind", parameters=[flag, live], prefix="", imported="base",
                        specifier="./base", args=[dict(choose="web",yes="web",no="desk"),dict(param="live")]),
        "ui/page.ts": dict(name="render", parameters=[live], prefix="label=", imported="bind",
                           specifier="../repo",args=[dict(literal=True), {"not":"live"}])}


class TraceTests(unittest.TestCase):
    def test_trace_does_not_depend_on_module_order_or_file_names(self):
        routes, chain = trace.resolve(dict(reversed(layers().items())))
        self.assertEqual(chain,["ui/page.ts","repo.ts","base.ts"])
        self.assertEqual(routes["ui/page.ts"]["calls"], {"i4":[False],"i3":[True]})
        self.assertEqual(routes["repo.ts"]["calls"]["i2"],[False,True])
        self.assertNotIn("i1", routes["ui/page.ts"]["calls"])

    def test_unusable_imports_cycles_branches_and_type_mismatch(self):
        for edit in (dict(imported="wrong"),dict(specifier="../missing"),
                     dict(specifier="./page",imported="render"),
                     dict(args=[dict(literal="true"),dict(param="live")])):
            graph = layers()
            graph["ui/page.ts"].update(edit)
            with self.subTest(edit=edit),self.assertRaises(WorkflowError):
                trace.resolve(graph)
        graph = layers()
        graph["other.ts"] = dict(graph["repo.ts"], name="other")
        with self.assertRaises(WorkflowError):
            trace.resolve(graph)

    def test_unknown_path_blocks_migration_but_not_read_only_status(self):
        files = {"src/a.ts":(b"unknown",False)}
        runner = SimpleNamespace(plan={"production_files":list(files), "test_files":[]})
        with tempfile.TemporaryDirectory() as tmp, patch.object(trace,"parse",side_effect=WorkflowError("ambiguous")), \
                patch.object(migration,"develop") as develop:
            out = Path(tmp) / "trial"
            blocked = migration.execute(Path(tmp),runner,files,out)
            self.assertEqual(blocked["stage"],"trace")
            self.assertEqual(read(out/"status.json")["state"],"blocked")
            self.assertEqual(list(out.iterdir()),[out/"status.json"])
            develop.assert_not_called()
            self.assertEqual(trace.baseline(runner,files),dict(state="unresolved"))

    def test_missing_or_reversed_model_trace_cannot_authorize_updates(self):
        graph = layers()
        routes, _ = trace.resolve(graph)
        data = dict(routes=routes, steps=graph, endpoints={"q":"ui/page.ts"})
        row = dict(source="q",role="presentation",reason="format",chain=["render","bind","base"])
        self.assertEqual(migration.check_traces(data,dict(traces=[row]))["q"],row)
        for rows in ([],[dict(row,chain=["render","base"])],[dict(row,role="channel")],[row,row]):
            with self.assertRaises(WorkflowError):
                migration.check_traces(data,dict(traces=rows))

    def test_discovery_splits_test_files_and_keeps_answers_private(self):
        files,plan=migration.project.project(migration.FIXTURE)
        self.assertEqual(len(plan["test_files"]),5)
        self.assertEqual(len(plan["production_files"]),5)
        self.assertNotIn("ambiguous.txt",files)
        prompt=migration.proposal(dict(payload={},rows=[],routes=layers(),targets={"private":"secret"}))
        self.assertEqual(set(prompt),{"role_contract","cases"})

    @unittest.skipUnless(sys.platform == "darwin" and os.getenv("POLYFLOW_TYPESCRIPT_PATH")
                         and shutil.which("node"), "Needs the macOS Vitest sandbox and TypeScript")
    def test_compiler_sees_live_example_and_stops_dynamic_lookup(self):
        files,plan=migration.project.project(migration.FIXTURE)
        runner = SimpleNamespace(plan=plan, node=Path(shutil.which("node")).resolve(),
                                 dependencies=Path(os.environ["POLYFLOW_TYPESCRIPT_PATH"]).resolve().parent)
        self.assertEqual(trace.baseline(runner,files)["functions"],
                         ["pageText","buttonText","serviceLabel","lookupLabel","refundLabel"])
        with tempfile.TemporaryDirectory() as tmp, patch.object(migration,"develop") as develop:
            blocked=migration.negative(Path(tmp),runner,files,Path(tmp)/"dynamic")
            self.assertEqual(blocked["state"],"blocked")
            develop.assert_not_called()
