"""A synthetic caller from discovery through patch, evidence and approval."""
import os
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

import android_entry as engine
from common import WorkflowError, materialize, git, sha, save
if __package__:
    from . import test_android_entry_discovery as panel
else:
    import test_android_entry_discovery as panel

RULE = """package shared
fun choose(key: String, results: Map<String, String>): String? {
    return results[key]
}
"""
DEV = dict(decision="keeps the existing guard", expression="panel.display()",
           source="""package sample.ui
import shared.choose
internal fun Panel.display(): String? = choose(city, mapOf(selected to summary))
""")
TEST = dict(rationale="same visible label", methods=["same"], probe_methods=["key"],
            source="""package sample.ui
class PanelDisplayTest {
 @org.junit.Test fun same() { org.junit.Assert.assertEquals("ok",Panel(summary="ok").display()) }
}
""",probe="""package sample.ui
class PanelDisplayProbe {
 @org.junit.Test fun key() {
    val p = Panel(summary="ok")
    org.junit.Assert.assertEquals("ok",captureArgument(p))
    org.junit.Assert.assertEquals("ok",captureText(p))
    org.junit.Assert.assertEquals("",captureRowText("city",""))
    org.junit.Assert.assertEquals(listOf("w"),captureUpdate(p,listOf("w")).changes)
 }
}
""")


class EntryEvidenceTests(unittest.TestCase):
    def setUp(self):
        base = panel.EntryDiscoveryTests()
        base.setUp()
        self.addCleanup(base.doCleanups)
        self.repo = base.repo
        self.pin = dict(base.pin, pin_id="a"*64)
        self.catalog = base.run_discovery()
        self.frozen = base.frozen
        self.frozen.update(sources={"shared/Choice.kt":RULE}, standards=dict(machine_rules=dict(
            protected_paths=[],max_changed_files=9)), tests={},prior_cases=[])
        self.frozen["prior_plan"]["tasks"] = [dict(id="F",filename="Choice.kt",api=RULE)]
        self.plan = dict(focus_id="P1",rule_id="F",entry="PanelScreen",quote=self.catalog["criteria"]["P1"],
                         decision="reuse",goal=engine._goal(self.catalog["candidates"][0]),excludes="loading",function="choose",method="display",blocked="")
        self.resolve = lambda **kw: engine._resolve(self.repo,self.frozen,self.pin,self.catalog,dict(self.plan,**kw))
        self.task = self.resolve()
        self.projection = dict(screen=panel.FILES[panel.SCREEN],state={panel.MODEL:"package sample.ui\n"},
                               library={"shared/City.kt":"package shared\nclass City"},originals={})

    def test_reject_wrong_criterion_or_api_or_protected_target(self):
        for update in [dict(goal="Add an unrequested behavior"),dict(focus_id="P2"),dict(quote="PanelViewModel"),dict(function="other"),dict(entry="Other")]:
            with self.assertRaises(WorkflowError):
                self.resolve(**update)
        self.frozen["standards"]["machine_rules"]["protected_paths"] = [panel.SCREEN]
        with self.assertRaises(WorkflowError):
            self.resolve()

    def test_shadowing_state_is_not_a_supported_entry(self):
        screen = panel.FILES[panel.SCREEN].replace(panel.CALL, "    val panel = panel.copy(city = other)\n"+panel.CALL)
        self.pin["base_commit"] = self._override_screen(screen)
        with self.assertRaises(WorkflowError):
            engine.discover(self.repo,self.frozen,self.pin)

    def _override_screen(self, screen):
        (self.repo/panel.SCREEN).write_text(screen)
        git(self.repo,"add","--",panel.SCREEN)
        return git(self.repo,"write-tree").stdout.decode().strip()

    @unittest.skipUnless(os.getenv("POLYFLOW_RUN_KOTLIN_TESTS") == "1", "Requires sandboxed Kotlin/JVM")
    def test_real_nullable_selector_from_call_to_mutation_and_replay(self):
        self.frozen["sources"]["shared/Choice.kt"] = RULE.replace("String>):","String>?):").replace(
            "    return results", "    if (results == null) return null\n    return results")
        self.projection["state"][panel.MODEL] = panel.FILES[panel.MODEL].split("class PanelViewModel")[0]
        with TemporaryDirectory() as d:
            args = Path(d).resolve(),self.pin,self.frozen,self.plan,self.task,self.projection,DEV,TEST
            raw,evidence = engine._measure(*args)
            self.assertEqual(evidence["baseline"]["passed"],1)
            self.assertEqual(evidence["control"]["failed"],1)
            self.assertEqual(evidence["direct_run"]["passed"],1)
            self.assertEqual(evidence["regression"]["passed"],2)
            self.assertEqual((raw,evidence),engine._measure(*args,replay=True))

    def test_argument_capture_uses_exact_call_and_sink(self):
        site = self.task["site"]
        source = engine.bridge(site,self.projection["screen"])
        self.assertIn(panel.CALL.strip(),source)
        self.assertIn(panel.UPDATE,source)
        self.assertIn(panel.LABEL,source)
        with self.assertRaises(WorkflowError):
            engine.bridge(site,self.projection["screen"].replace(panel.EXPR,"null"))
        self.assertIn("return null\n",engine.break_lookup(RULE.replace("{\n","{ "), "choose"))
        with self.assertRaises(WorkflowError):
            engine.break_lookup(RULE+RULE,"choose")

    def test_null_control_keeps_multiline_generic_selector_signature(self):
        header = "fun <Value : Any> choose(\n    known: Boolean,\n    value: Value?,\n): Value? ="
        following = "\n\nfun another(): String = \"unchanged\"\n"
        source = header + " if (known) value else null" + following
        self.assertEqual(engine.break_lookup(source, "choose"), header + " null" + following)
        braced = header + " if (known) {\n    val result = value\n    result\n} else {\n    null\n}" + following
        self.assertEqual(engine.break_lookup(braced, "choose"), header + " null" + following)
        with self.assertRaises(WorkflowError):
            engine.break_lookup(header + " value; val another = true", "choose")

    def test_evidence_only_functions_do_not_enter_shipped_files(self):
        engine._testing(self.task,TEST)
        engine._development(self.task,self.plan,DEV)
        for update in [dict(probe=TEST["probe"].replace("captureText(p)","null")+"// captureText("),
                       dict(source=TEST["source"]+"\nval s = captureText (Panel())"),
                       dict(source=TEST["source"]+"\nval s = PanelDisplayProbe()")]:
            with self.assertRaises(WorkflowError):
                engine._testing(self.task,dict(TEST,**update))
        with self.assertRaises(WorkflowError):
            engine._development(self.task,self.plan,dict(DEV,source=DEV["source"]+"\nval q = captureArgument(Panel())"))

    def test_full_patch_uses_only_caller_extension_and_delivery_test_plus_prior(self):
        def fake(folder,lib,app,libtest,apptest,names,control=False):
            if folder.name == "baseline":
                self.assertNotIn("shared/Choice.kt",lib)
                self.assertIn(panel.EXPR,app[panel.SCREEN])
            else:
                if folder.name == "direct":
                    self.assertNotIn(panel.SCREEN,app)
                else:
                    self.assertIn("panel.display()",app[panel.SCREEN])
                self.assertEqual("return null" in lib["shared/Choice.kt"],control)
            self.assertEqual(len(names),2 if folder.name=="regression" else 1)
            return dict(toolchain={"jbr":"21"},executed=len(names),failed=int(control),skipped=0,
                        passed=len(names)-int(control))
        with TemporaryDirectory() as d,patch.object(engine,"run_suite",fake),patch.object(engine,"verify_suite",fake):
            folder = Path(d).resolve()
            args = folder,self.pin,self.frozen,self.plan,self.task,self.projection,DEV,TEST
            raw,evidence = engine._measure(*args)
            self.assertEqual((raw,evidence),engine._measure(*args,replay=True))
            root = folder/"check"
            materialize(root,{panel.SCREEN:(self.projection["screen"].encode(),False)})
            git(root,"apply","-",data=raw)
            self.assertEqual((root/panel.SCREEN).read_text(),panel.FILES[panel.SCREEN].replace(panel.EXPR,"panel.display()"))
            self.assertEqual((root/self.task["test_path"]).read_text(),TEST["source"])
            self.assertEqual((root/self.task["production_path"]).read_text(),DEV["source"])
            self.assertNotIn(b"captureText",raw)
            self.assertEqual((root/"shared/Choice.kt").read_text(),RULE)
            self.assertEqual(engine._json(folder/"binding.json")["patch"],sha(raw))
            decision = dict(approved=True,standards_met=True,checks=[dict(id="P1",reason="ok",passed=True)],
                            reason="ok",test_brief="",change_id=evidence["change_id"],evidence_id=engine._digest(evidence))
            data = self.pin,self.plan,self.task,1,evidence
            self.assertEqual(engine._report(*data,decision)["status"],"entry_passed")
            with self.assertRaises(WorkflowError):
                engine._report(*data,dict(decision,evidence_id="old"))
            (folder/"entry.patch").write_bytes(raw+b"\n")
            with self.assertRaises(WorkflowError):
                engine._measure(*args,replay=True)
            (folder/"entry.patch").write_bytes(raw)
            save(folder/"bridges.json",{})
            with self.assertRaises(WorkflowError):
                engine._measure(*args,replay=True)
