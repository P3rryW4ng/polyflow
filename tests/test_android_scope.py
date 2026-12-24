"""End-to-end scope checks against a tiny Git tree, without a Gradle install."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from common import WorkflowError, canonical, git, read, save, sha
from android_scope import discover, _draft, _paths, _links, reuse_scope, select
import job_handoff
from provider_codex import _limit_error

ADAPTER = Path(__file__).resolve().parents[1]/"adapters/android"
SRC = "lib/src/main/kotlin/Reserve.kt"
OTHER = "lib/src/main/kotlin/Other.kt"
LINK = "view/src/main/kotlin/Badge.kt"


def project(name):
    return dict(path=":"+name,directory=name,android=True,dependencies=[],tests=["testDebugUnitTest"],
                sources=dict(main=[name+"/src/main/kotlin"],debug=[],test=[],testDebug=[]))


class AndroidScopeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys,"path",[str(ADAPTER),*sys.path]))
        from gradle_model import build_catalog
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.out = root/"repo",root/"out"
        self.repo.mkdir()
        git(self.repo,"init","-q","--template=")
        for file,source in [(SRC,"class ReserveOrder\n"),(OTHER,"class Other\n"),
                            (LINK,"fun String?.badge() = this\n")]:
            (self.repo/file).parent.mkdir(parents=True,exist_ok=True)
            (self.repo/file).write_text(source)
        git(self.repo,"add","--",".")
        tree = git(self.repo,"write-tree").stdout.decode().strip()
        (self.repo/SRC).write_text("local-only")
        model = dict(projects=[project("lib"),project("view")],included_builds=[])
        self.catalog = build_catalog(self.repo,tree,model,"ReserveOrder",["Use String?.badge()"])
        self.contract = {"acceptance":[dict(id="C1",check="ReserveOrder"),dict(id="C2",check="Use String?.badge()")]}
        self.frozen = dict(contract=self.contract,standards={"machine_rules":{"protected_paths":[],"max_changed_files":3}})
        self.rooms = Mock()
        self.query = dict(requests=[dict(module=":lib",paths=[],file_stems=["Reserve"])])
        self.answer = dict(affected=[dict(ref=1,line=1,quote="class ReserveOrder",kind="change",reason="owner",acceptance_ids=["C1"])],
            first_step=dict(module=":lib",goal="Change reservation",reason="owner",source_refs=[1],acceptance_ids=["C1"]))

    def discover(self):
        return discover(self.repo,self.rooms,self.contract,self.catalog,self.out)

    def multi_scope(self):
        from android_discovery import DiscoveryError
        folder = self.out/"artifacts/android/scope"
        self.answer["affected"].append(dict(ref=2, line=1, quote="fun String?.badge()", kind="change",
                                            reason="caller", acceptance_ids=["C2"]))
        self.rooms.call.side_effect = [self.query, self.answer]
        marker = {}
        with self.assertRaisesRegex(DiscoveryError, "多个直接变更模块"):
            select(self.repo, self.rooms, self.contract, self.catalog, folder, multiple=marker)
        return folder, marker

    def test_verified_multi_module_selection_binds_plan_and_reads_for_reuse(self):
        folder, marker = self.multi_scope()
        plan, reads = read(folder/"plan.json"), read(folder/"reads.json")
        self.assertEqual(marker, {"scope_plan_sha256":sha(canonical([plan, reads]))})
        target = self.out/"next"
        reused = reuse_scope(self.out, dict(report=marker), target)
        self.assertEqual(reused["first_step"]["source_paths"], [SRC])
        self.assertEqual(reused["deferred_ids"], ["C2"])
        for name in ("plan.json", "reads.json", "declarations.json"):
            self.assertEqual(read(target/name), read(folder/name))
        self.assertEqual(self.rooms.call.call_count, 2)

    def test_changed_plan_or_read_manifest_rejected_before_reuse(self):
        folder, marker = self.multi_scope()
        for name in ("plan.json", "reads.json"):
            path = folder/name
            original = path.read_bytes()
            edited = read(path)
            if name == "plan.json":
                edited["first_step"]["source_paths"] = [OTHER]
            else:
                edited[0]["path"] = OTHER
            save(path, edited)
            target = self.out/"next"
            with self.subTest(name=name), self.assertRaisesRegex(WorkflowError, "已变化"):
                reuse_scope(self.out, dict(report=marker), target)
            self.assertFalse(target.exists())
            path.write_bytes(original)

    def test_context_only_second_module_and_invalid_evidence_do_not_mark_a_handoff(self):
        from android_discovery import DiscoveryError
        second = dict(ref=2, line=1, quote="fun String?.badge()", kind="context",
                      reason="caller", acceptance_ids=["C2"])
        self.answer["affected"].append(second)
        self.rooms.call.side_effect = [self.query, self.answer]
        marker = {}
        selected = select(self.repo, self.rooms, self.contract, self.catalog, self.out, multiple=marker)
        self.assertEqual(selected["module"], ":lib")
        self.assertEqual(marker, {})
        second.update(kind="change", quote="invented text")
        self.rooms.call.side_effect = [self.query, self.answer, self.answer]
        with self.assertRaisesRegex(DiscoveryError, "引用"):
            select(self.repo, self.rooms, self.contract, self.catalog, self.out/"invalid", multiple=marker)
        self.assertEqual(marker, {})

    def test_original_tree_bounded_proofs_and_one_developer_read(self):
        self.rooms.call.side_effect=[self.query,self.answer,
            dict(decision="need context",files=[],read_more=[OTHER]),
            dict(decision="draft",files=[dict(path=SRC,content="class Updated\n")],read_more=[])]
        plan=self.discover()
        self.assertEqual(plan["deferred_ids"],["C2"])
        self.assertEqual(plan["qualified_declarations"],[dict(symbol="String?.badge",path=LINK,line=1,module=":view")])
        result=_draft(self.repo,self.rooms,self.frozen,self.catalog,plan,self.out)
        self.assertEqual(result["status"],"development_draft")
        calls=[c.args for c in self.rooms.call.call_args_list]
        self.assertNotIn("class ReserveOrder",str(calls[0]))
        self.assertEqual(calls[1][1]["gradle_module_proofs"][2]["path"],LINK)
        self.assertEqual(calls[2][1]["production_sources"],{SRC:"class ReserveOrder\n"})
        self.assertEqual(set(calls[3][1]["production_sources"]),{SRC,OTHER})
        self.assertNotIn("local-only",str(calls))
        self.assertEqual((self.repo/SRC).read_text(),"local-only")
        self.assertIn("+class Updated",(self.out/"draft.patch").read_text())
        self.assertFalse((self.out/"change.patch").exists())

    def test_bad_quote_stops_before_developer(self):
        self.answer["affected"][0]["quote"]="class NotThere"
        self.rooms.call.side_effect=[self.query,self.answer,self.answer]
        with self.assertRaisesRegex(WorkflowError,"引用"):
            self.discover()
        self.assertEqual([a.args[0] for a in self.rooms.call.call_args_list],["coordinator"]*3)
        self.assertFalse((self.out/"plan.json").exists())

    def test_unsubstantiated_first_step_id_must_not_be_claimed(self):
        self.answer["first_step"]["acceptance_ids"].append("C2")
        self.rooms.call.side_effect=[self.query,self.answer,self.answer]
        with self.assertRaisesRegex(WorkflowError,"验收 ID"):
            self.discover()

    def test_ambiguous_declaration_never_becomes_a_unique_binding(self):
        self.catalog["declarations"].append(dict(module=":lib",symbol="String?.badge",line=2,path=OTHER))
        self.assertFalse(_links(self.catalog))

    def test_bound_includes_shared_declarations(self):
        self.rooms.call.side_effect=[self.query]
        with patch("android_scope.MAX_PROOFS",1), patch("android_scope.blobs") as reader:
            with self.assertRaisesRegex(WorkflowError,"合计超过"):
                self.discover()
            reader.assert_not_called()

    def test_wrong_module_and_path_escape_cannot_read(self):
        rows={r["module"]:r for r in self.catalog["modules"]}
        for name in ("../Private.kt",LINK):
            with self.assertRaisesRegex(WorkflowError,"路径"):
                _paths(rows,[dict(module=":lib",paths=[name],file_stems=[])])

    def test_unread_file_cannot_be_replaced(self):
        self.rooms.call.side_effect=[self.query,self.answer,dict(files=[dict(path=OTHER,content="replace")],read_more=[])]
        plan=self.discover()
        with self.assertRaisesRegex(WorkflowError,"覆盖"):
            _draft(self.repo,self.rooms,self.frozen,self.catalog,plan,self.out)
        self.assertFalse((self.out/"draft.patch").exists())

    def test_stale_project_cannot_redirect_developer_reads(self):
        self.rooms.call.side_effect=[self.query,self.answer,dict(files=[],read_more=[LINK])]
        plan=self.discover()
        with self.assertRaisesRegex(WorkflowError,"补读"):
            _draft(self.repo,self.rooms,self.frozen,self.catalog,plan,self.out)

    def test_oversize_visible_in_original_nonautomatic_chat(self):
        error=_limit_error("协调者（Android 模块发现）",1048577,1048576,local=True)
        for status in (dict(state="failed",error=error.public_message),
                       dict(state="finished",result=dict(status="blocked",reason=error.public_message))):
            status.update(android_discovery=dict(base_commit="a"*40,acceptance_count=2,clarification_count=1))
            reply=job_handoff.summarize(self.out,{},status)["reply"]
            self.assertIn("输入超限",reply)
            self.assertIn("1048577",reply)
            self.assertIn("1048576",reply)
            self.assertNotIn("终审通过",reply)
