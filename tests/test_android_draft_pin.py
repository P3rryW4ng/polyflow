"""Pin a synthetic development draft against real Git blobs, with no project build."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from android_draft_pin import freeze_draft, load_draft
from common import WorkflowError, git, make_patch, read, save, sha
from lifecycle import artifacts, request_digest


SRC = "library/src/main/kotlin"
TEST = "library/src/test/kotlin"
ORIGINAL = SRC+"/Count.kt"
NEW = SRC+"/Display.kt"
KOTLIN = "package example\nclass Display(val count: Int)\n"


class DraftPinTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.job = root/"state"/"jobs"/"sample"
        self.repo = root/"repo"
        self.repo.mkdir()
        git(self.repo,"init","--template=","-q")
        (self.repo/SRC).mkdir(parents=True)
        old = b"class Count\n"
        (self.repo/ORIGINAL).write_bytes(old)
        git(self.repo,"add",ORIGINAL)
        base = git(self.repo,"write-tree").stdout.decode().strip()
        (self.repo/ORIGINAL).write_text("user edits\n")
        self.request = dict(title="Counts",config=dict(workspace=str(self.repo)))
        model = dict(path=":lib",directory="library",sources={"main":[SRC],"test":[TEST]})
        contract = dict(acceptance=[dict(id=k,verification=v) for k,v in
                                    (("P","policy"),("A","test"),("B","test"))])
        answer = dict(answer="Use separate counts")
        self.frozen = dict(model=dict(projects=[model]),contract=contract,clarifications=[answer],
                           standards=dict(machine_rules=dict(max_changed_files=1,protected_paths=[])))
        # Rechecking the original blocked job is separately exercised by
        # test_discovery_checkpoint. This fixture starts at its verified outputs.
        self.enterContext(patch("android_draft_pin.load_frozen",return_value=self.frozen))
        checkpoint = dict(checkpoint_id="1"*64,attempt=1,base_commit=base,acceptance_count=3,clarification_count=1)
        result = dict(status="development_draft",profile="android",base_commit=base,reason="public entry",
                      module=":lib",acceptance_ids=["P","A"],deferred_ids=["B"])
        meter = dict(calls=[dict(status="succeeded",role="developer",usage={"total_tokens":12})])
        self.previous = dict(state="finished",run_id=self.job.name,_discovery=checkpoint,result=result,
                             _request_sha256=request_digest(self.request),_answer=deepcopy(answer),_meter=meter)
        self.folder = artifacts(self.job,self.previous)
        save(self.folder/"checkpoint.json",checkpoint)
        receipt = dict(role="developer",usage={"total_tokens":12})
        save(self.folder/"calls.json",[dict(role="developer",receipt=receipt)])
        first = dict(acceptance_ids=["P","A"],module=":lib",goal="Display a count",reason="public entry",
                     source_paths=[ORIGINAL],source_refs=[1])
        proof = dict(module=":lib",path=ORIGINAL,kind="change",quote="class Count",ref=1,line=1,
                     acceptance_ids=["A"],reason="entry")
        save(self.folder/"plan.json",dict(affected=[proof],deferred_ids=["B"],first_step=first))
        info = dict(bytes=len(old),sha256=sha(old))
        save(self.folder/"reads.json",[dict(ref=1,module=":lib",path=ORIGINAL,lines=[1],**info)])
        save(self.folder/"developer-reads-1.json",{ORIGINAL:info})
        self.set_source()

    def set_source(self, path=NEW, contents=KOTLIN, *, extra=None, executable=False):
        changes = {path:(contents.encode(),executable),**(extra or {})}
        with tempfile.TemporaryDirectory() as temp:
            diff = make_patch(Path(temp)/"store",{},changes)
        (self.folder/"draft.patch").write_bytes(diff)
        record = self.previous["result"]
        record.update(changed_sources=[path],draft_sha256=sha(diff))
        save(self.folder/"report.json",record)
        save(self.folder/"developer.json",dict(decision="keep behavior",changed_sources=[path],
                                               base_commit=record["base_commit"],draft_sha256=sha(diff)))

    def pin(self,focus="B"):
        return freeze_draft(self.job,self.request,self.previous,focus)

    def test_load_uses_original_blobs_and_preserves_pending_work(self):
        save(self.job/"status.json",dict(state="running"))
        before = {p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()}
        pin = self.pin()
        self.assertEqual(pin["focus_id"],"B")
        self.assertEqual(pin["acceptance_ids"],["P","A"])
        self.assertEqual(pin["production_root"],SRC)
        self.assertEqual(pin["test_roots"],[TEST])
        self.assertEqual(len(pin["pin_id"]),64)
        values = load_draft(self.job,self.request,dict(pin,attempt=1,started_at="now"),self.previous)
        self.assertEqual(values["sources"],{NEW:KOTLIN})
        self.assertEqual(values["contract"],self.frozen["contract"])
        self.assertEqual((self.repo/ORIGINAL).read_text(),"user edits\n")
        self.assertFalse((self.repo/NEW).exists())
        self.assertEqual(before,{p:p.read_bytes() for p in self.job.rglob("*") if p.is_file()})

    def test_pin_binds_focus_and_previous(self):
        pin = self.pin()
        for key in (None,"A"):
            self.assertNotEqual(pin["pin_id"],self.pin(key)["pin_id"])
            with self.assertRaises(WorkflowError):
                load_draft(self.job,self.request,dict(pin,focus_id=key),self.previous)
        for key in ("absent","P"):
            with self.assertRaises(WorkflowError):
                self.pin(key)
        with self.assertRaises(WorkflowError):
            load_draft(self.job,self.request,pin,dict(self.previous,extra="changed"))

    def test_checkpoint_covers_every_consumed_receipt(self):
        pin = self.pin()
        for name in pin["hashes"]:
            p = self.folder/name
            data = p.read_bytes()
            p.write_bytes(data+b"\n")
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                load_draft(self.job,self.request,pin,self.previous)
            p.write_bytes(data)

    def test_reject_forged_quotes_roles_reads_answers_and_paths(self):
        for name,change in [
            ("plan.json",lambda p:p["affected"][0].update(quote="user edits")),
            ("plan.json",lambda p:p["affected"][0].update(acceptance_ids=["B"])),
            ("plan.json",lambda p:p["first_step"].update(source_paths=["dummy"])),
            ("developer.json",lambda p:p.update(draft_sha256="1"*64)),
            ("reads.json",lambda p:p[0].update(lines=[2])),
            ("developer-reads-1.json",lambda p:p[ORIGINAL].update(bytes=0)),
            ("calls.json",lambda p:p[-1].update(role="tester"))]:
            path = self.folder/name
            original = read(path)
            altered = deepcopy(original)
            change(altered)
            save(path,altered)
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                self.pin()
            save(path,original)
        self.previous["_answer"]["answer"]="another decision"
        with self.assertRaises(WorkflowError):
            self.pin()

    def test_only_new_non_executable_kotlin_source_in_owned_root(self):
        for path in (ORIGINAL,ORIGINAL.lower(),TEST+"/Test.kt","wrong/src/main/kotlin/Example.kt",SRC+"/New.java"):
            self.set_source(path=path)
            with self.subTest(path=path), self.assertRaises(WorkflowError):
                self.pin()
        self.set_source(executable=True)
        with self.assertRaises(WorkflowError):
            self.pin()
        self.set_source(extra={SRC+"/Secret.kt":(b"class Extra\n",False)})
        with self.assertRaises(WorkflowError):
            self.pin()

    def test_reject_dependencies_and_protected_paths(self):
        for symbol in ("android.view.View","androidx.activity.ComponentActivity","com.google.protobuf.Any","io.grpc.Status"):
            self.set_source(contents=f"import {symbol}\n")
            with self.subTest(symbol=symbol), self.assertRaises(WorkflowError):
                self.pin()
        self.set_source()
        self.frozen["standards"]["machine_rules"]["protected_paths"].append(NEW)
        with self.assertRaises(WorkflowError):
            self.pin()

    def test_symlinked_identical_patch_cannot_be_used(self):
        path = self.folder/"draft.patch"
        moved = self.folder/"copy"
        path.rename(moved)
        path.symlink_to(moved)
        with self.assertRaises(WorkflowError):
            self.pin()
