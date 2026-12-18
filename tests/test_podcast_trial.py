"""Local regression for the Vitest transfer, independent of saved model answers."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from common import WorkflowError, read, save, sha

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/task-graph"
with patch.object(sys, "path", [str(EXAMPLE), *sys.path]):
    from podcast_trial import project
    from podcast_review import permissions, samples, matrix
    from history_update import audit_update
    from vitest_history import checked_report


class TransferTests(unittest.TestCase):
    def test_colocated_tests_use_discovered_script_and_config(self):
        files, plan = project()
        self.assertEqual(plan["profile"], "typescript-vitest")
        self.assertEqual(plan["architecture"]["runner"]["script"], "verify:player")
        self.assertEqual(plan["architecture"]["runner"]["config"], "tools/vitest.audio.config.ts")
        self.assertEqual(plan["test_roots"], ["features/player/episode"])
        self.assertEqual(plan["architecture"]["call_sites"][0]["import_target"],
                         "features/player/domain/playable.ts")
        source, = plan["test_files"]
        self.assertIn(source, files)
        suite, ids = matrix(source)
        self.assertEqual(len(ids), 12)
        self.assertNotIn(source, suite)

    def test_same_it_does_not_extend_authority_to_other_states(self):
        files, plan = project()
        source, = plan["test_files"]
        lines = files[source][0].decode().splitlines()
        rows = []
        for number, state, played in [(7,"complete",True), (8,"saving",True), (9,"complete",False)]:
            call = f"episodeAction('offline', '{state}', {str(played).lower()})"
            rows.append(dict(id=str(number), line=number, args=["offline",state,played], call=call,
                             source=source, quote=lines[number-1].strip(), expected="联网后播放"))
        data = dict(rows=rows, tests={source:files[source]}, decision={"ref":"p"},
                    payload=dict(requirement=[dict(segments=[dict(id="p")])]))
        for failed in ([], ["line-7"], ["line-7","line-8","line-9"]):
            with self.assertRaises(WorkflowError):
                permissions(data, failed)
        edits = permissions(data, ["line-7","line-9"])
        self.assertEqual(set(edits), {"7","9"})
        self.assertIn("继续播放", edits["7"]["after"])
        self.assertIn("开始播放", edits["9"]["after"])
        proposal = dict(decisions=[dict(case=r["id"], action="keep" if r["line"] == 8 else "update",
                        refs=["p"], reason="按下载状态", before=edits.get(r["id"],{}).get("before",""),
                        after=edits.get(r["id"],{}).get("after","")) for r in rows])
        suites, weakened = samples(data, proposal, edits)
        self.assertEqual(weakened["line"], 8)
        self.assertNotIn(b"toContain", suites["exact"][source][0])
        with self.assertRaises(WorkflowError):
            audit_update(data["tests"], suites["partial"], list(edits.values()))
        proposal["decisions"][1].update(action="update", before=weakened["before"], after=weakened["after"])
        with self.assertRaises(WorkflowError):
            samples(data, proposal, edits)


class ReportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.folder = Path(work.name)
        self.key = ("a.test.ts", "player", "label")
        self.snapshot = {"package-lock.json":(b"locked",False)}
        self.message = "AssertionError: expected 'a' to be 'b'\n    at /repo/a.test.ts:5:4"

    def report(self, message):
        item = dict(ancestorTitles=["player"],title="label",status="failed",failureMessages=[message])
        raw = self.folder/"vitest.json"
        save(raw,dict(numPendingTests=0,numTodoTests=0,numTotalTests=1,numFailedTests=1,numPassedTests=0,
                      success=False,testResults=[dict(name="/repo/a.test.ts",assertionResults=[item])]))
        case = dict(source=self.key[0],class_name=self.key[1],method_name=self.key[2],status="failed")
        save(self.folder/"checks.json",dict(cases=[case],case_artifact_sha256=sha(raw.read_bytes()),
             cwd="/repo",lock_sha256=sha(b"locked"),errors=0,skipped=0,failures=1,executed=1,
             exit_code=1,status="tests_failed"))

    def test_wrong_source_or_nonassertion_errors_cannot_score(self):
        for message in ("Error: "+self.message, self.message.replace("a.test.ts","other.ts")):
            self.report(message)
            with self.assertRaises(WorkflowError):
                checked_report(self.folder, self.snapshot, {self.key})

    def test_drift_missing_case_and_skips_block_measurement(self):
        self.report(self.message)
        self.assertEqual(checked_report(self.folder,self.snapshot,{self.key})["failed"],[list(self.key)])
        with self.assertRaises(WorkflowError):
            checked_report(self.folder,self.snapshot,{self.key,("other.test.ts","","other")})
        with self.assertRaises(WorkflowError):
            checked_report(self.folder,{"package-lock.json":(b"updated",False)},{self.key})
        path = self.folder/"checks.json"
        save(path, dict(read(path),skipped=1))
        with self.assertRaises(WorkflowError):
            checked_report(self.folder,self.snapshot,{self.key})
        self.report(self.message)
        (self.folder/"vitest.json").write_text("{}")
        with self.assertRaises(WorkflowError):
            checked_report(self.folder,self.snapshot,{self.key})
