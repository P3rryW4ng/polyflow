from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from android_native_draft import PASSED, _production, details, identity, resume, test_gate, verify
from android_test_route import draft_route, preflight
from adapters.android import android_engine
from adapters.android.gradle_runner import _profile
from common import WorkflowError, git, save, sha
import server


MODULE = dict(path=":renamed", directory="code", sources={"main":["code/src/main/kotlin"],
              "test":["code/src/test/kotlin"]}, tests=["testDebugUnitTest","testReleaseUnitTest"],
              dependencies=[":protocol",":renamed"])
PATH = "code/src/main/kotlin/Rule.kt"
KEY = ("dev.RuleTest","matches")
OLD = ("dev.RuleTest","compatibility")
ASSERTION = "org.junit.ComparisonFailure"


def phase(status, executed, passed=(), failed=(), finding=ASSERTION):
    def rows(keys, **fields):
        return [dict(class_name=clazz,method_name=method,**fields) for clazz,method in keys]
    return dict(status=status,executed=executed,cases=rows(passed,status="passed")+rows(failed,status="failed"),
                failure_details=rows(failed,type=finding))


class NativeDraftTests(unittest.TestCase):
    def test_selects_route_from_actual_diff_and_model(self):
        new = [{"operation":"add"}]
        self.assertEqual(draft_route(MODULE,{PATH:"package example\nimport java.util.Locale"},new)["kind"],"offline-jvm")
        actual = draft_route(MODULE,{PATH:"import com.example.protocol.State"},new)
        self.assertEqual(actual["task"],":renamed:testDebugUnitTest")
        self.assertEqual(actual["dependencies"],[":protocol"])
        self.assertEqual(actual["imports"],["com.example.protocol.State"])
        self.assertEqual(draft_route(MODULE,{PATH:"class Rule"},[{"operation":"modify"}])["kind"],"gradle")
        ambiguous = {**MODULE,"tests":["testOneDebugUnitTest","testTwoDebugUnitTest"]}
        self.assertEqual(draft_route(ambiguous,{PATH:"import foo.Bar"},new)["kind"],"blocked")

    def test_preflight_rejects_missing_toolchain_before_development(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            git(root,"init","--template=","-q")
            base=git(root,"write-tree").stdout.decode().strip()
            with patch("adapters.android.gradle_runner._paths",side_effect=ValueError("缺少 Gradle")):
                result=preflight(root,base,MODULE,{PATH:"import foo.Bar"},[PATH],{})
        self.assertEqual(result["kind"],"blocked")
        self.assertEqual(result["reason"],"缺少 Gradle")

    def test_generated_permission_names_one_file(self):
        policy=_profile([Path("/work")],[Path("/work/build")],generated=[Path("/work/assets/version.txt")])
        self.assertIn('(allow file-write-data (literal "/work/assets/version.txt"))',policy)
        self.assertNotIn('(subpath "/work/assets")',policy)

    def test_requires_real_assertions_on_original_and_compiling_fault(self):
        history=phase("passed",1,passed=[OLD])
        baseline=phase("tests_failed",2,passed=[OLD],failed=[KEY])
        candidate=phase("passed",2,passed=[OLD,KEY])
        control=phase("tests_failed",2,passed=[OLD],failed=[KEY])
        test_gate(history,baseline,candidate,control,{KEY})
        for bad in (phase("error",0),phase("tests_failed",2,passed=[OLD],failed=[KEY],finding="java.lang.Error"),
                    phase("passed",2,passed=[OLD,KEY])):
            with self.subTest(bad=bad), self.assertRaises(WorkflowError):
                test_gate(history,baseline,candidate,bad,{KEY})
        skipped_control = {**control,"cases":control["cases"]+[dict(class_name=KEY[0],method_name=KEY[1],status="skipped")]}
        with self.assertRaises(WorkflowError):
            test_gate(history,baseline,candidate,skipped_control,{KEY})
        with self.assertRaises(WorkflowError):
            test_gate(history,baseline,phase("passed",1,passed=[KEY]),control,{KEY})
        with self.assertRaises(WorkflowError):
            test_gate(phase("tests_failed",1,failed=[KEY]),baseline,candidate,control,{KEY})

    def test_approval_rejects_mutated_patch_and_junit(self):
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp).resolve()
            pin=dict(base_commit="a"*40,pin_id="b"*64)
            (out/"change.patch").write_bytes(b"verified content")
            change=identity(dict(**pin,patch_sha256=sha(b"verified content")))
            save(out/"tester.json",{})
            scope={"acceptance":[dict(id="A",verification="test")]}
            save(out/"scope.json",scope)
            results={}
            for name in ("history","baseline","candidate","control"):
                phase_dir=out/"gradle"/name
                phase_dir.mkdir(parents=True)
                raw=b'<testsuite><testcase classname="Example" name="check"/></testsuite>'
                (phase_dir/"junit-1.xml").write_bytes(raw)
                result=dict(artifact_dir=f"gradle/{name}",xml_sha256={"junit-1.xml":sha(raw)},
                            status="passed",executed=1,failures=0,skipped=0)
                result["failure_details"]=details(out,result)
                save(phase_dir/"gradle.json",result)
                results[name]=result
            evidence=dict(change_id=change,test_plan_sha256=sha((out/"tester.json").read_bytes()),
                          scope_sha256=sha((out/"scope.json").read_bytes()),phases=results)
            eid=identity(evidence)
            save(out/"evidence.json",evidence)
            save(out/"review.json",dict(change_id=change,evidence_id=eid,approved=True,standards_met=True,
                                        reason="covered",checks=[dict(id="A",passed=True,reason="ok")]))
            report=dict(status=PASSED,change_id=change,evidence_id=eid,review_passed=True,
                        review_sha256=sha((out/"review.json").read_bytes()),tests=dict(executed=1,failures=0,skipped=0))
            save(out/"report.json",report)
            self.assertTrue(verify(out,report,pin))
            for relative in ("change.patch","gradle/candidate/junit-1.xml","tester.json","review.json"):
                artifact=out/relative
                before=artifact.read_bytes()
                artifact.write_bytes(before+b" ")
                with self.subTest(relative=relative):
                    self.assertFalse(verify(out,report,pin))
                artifact.write_bytes(before)

    def test_reviewer_requested_rework_reuses_scope_and_limits_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            job=Path(tmp).resolve()
            out=job/"first"
            scope={"acceptance":[dict(id="A",verification="test")]}
            review=dict(change_id="a"*64,evidence_id="c"*64,approved=False,standards_met=True,
                        reason="missed a branch",checks=[dict(id="A",passed=False,reason="wrong")])
            save(out/"review.json",review)
            previous={**review,"status":"needs_changes","review_sha256":sha((out/"review.json").read_bytes())}
            pin={"pin_id":"d"*64,"attempt":2}
            frozen=dict(sources={PATH:"class Rule"},originals={PATH:(b"class Rule(val x: Int)",False)},
                        production_roots=["code/src/main/kotlin"],clarifications=[],
                        plan={"first_step":{"goal":"behavior"}},standards={"machine_rules":{"max_changed_files":2,"protected_paths":[]}})
            rooms=Mock()
            rooms.call.return_value=dict(decision="fixed branch",read_more=[],files=[dict(path=PATH,content="class Rule(val x: Long)")])
            with patch.dict(sys.modules,android_engine=android_engine):
                modified=_production(job,pin,frozen,scope,rooms,out,previous)
                self.assertEqual(modified[PATH],(b"class Rule(val x: Long)",False))
                rooms.call.return_value["files"][0]["path"]="code/src/main/kotlin/Extra.kt"
                with self.assertRaisesRegex(WorkflowError,"已批准"):
                    _production(job,pin,frozen,scope,rooms,out,previous)
            self.assertFalse(rooms.review_rework)

    def test_technical_review_retry_reuses_exact_evidence_without_running_tests(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            pin={"pin_id":"d"*64,"attempt":3,"base_commit":"a"*40,"test_route":{"task":":lib:testDebugUnitTest"},
                 "module":":lib","draft_sha256":"e"*64,"acceptance_ids":["A"],"build_config_sha256":identity({})}
            scope={"acceptance":[dict(id="A",verification="test",check="original behavior")]}
            frozen={"contract":scope,"plan":{"first_step":{"goal":"local behavior"}},"sources":{PATH:"class Rule"}}
            first=root/"android-slices"/pin["pin_id"]
            save(first/"prior-status.json",{})
            previous=dict(status="blocked",failed_stage="reviewer",failure_kind="model_call_failed",
                          production_sha256="1"*64,phase_results={})
            room=Mock(calls=[])
            gradle_project=SimpleNamespace(resolve=Mock())
            gradle_model=SimpleNamespace(local_dependency_roots=Mock())
            change,evidence="2"*64,"3"*64
            decision={"status":PASSED,"change_id":change,"evidence_id":evidence}
            with patch.dict(sys.modules, android_engine=android_engine,gradle_project=gradle_project,
                            gradle_model=gradle_model,android_discovery=SimpleNamespace(DiscoveryError=ValueError)),                  patch("android_native_draft.rooms_for_job",return_value=room),                  patch("android_native_draft.load_draft",return_value=frozen),                  patch("android_native_draft._prior_attempt",return_value=(first,previous)),                  patch("android_native_draft._phase") as phase,                  patch("android_native_draft._review_input",return_value=({}, {}, b"tested patch",change,evidence)) as checked,                  patch("android_native_draft._review",return_value=decision) as review:
                value=resume(root,{"config":{"workspace":str(root)}},pin,None,{})
            self.assertEqual(value,decision)
            phase.assert_not_called()
            gradle_model.local_dependency_roots.assert_not_called()
            checked.assert_called_once()
            self.assertEqual(review.call_args.args[8:10],(change,evidence))
            self.assertEqual(review.call_args.args[10]["reviewed_test_attempt"],2)

    def test_native_draft_resumes_same_job_once(self):
        from lifecycle import request_digest
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp).resolve()/"sample"
            job.mkdir()
            config = {"workspace":tmp,"requirements_dir":tmp}
            req = {"config":config}
            base = "a"*40
            pin = dict(pin_id="b"*64,base_commit=base,module=":renamed",draft_sha256="c"*64,
                       acceptance_ids=["A"],acceptance_count=1,clarification_count=0,focus_id=None,
                       changes=[dict(path=PATH,operation="modify")],
                       test_route=draft_route(MODULE,{PATH:"class Rule"},[{"operation":"modify"}]))
            status = dict(state="finished", run_id=job.name, result=dict(status="development_draft"),
                          _discovery=dict(base_commit=base,attempt=1,started_at="now",head_at_start=base,
                                          acceptance_count=1,clarification_count=0), _request_sha256=request_digest(req),
                          _coordinator_attempt=2, _coordinator_history=[{"attempt":1}])
            save(job/"request.json", req)
            save(job/"status.json", status)
            (job/"active.lock").touch()
            held = []
            def launch(folder, active, initial):
                held.append(os.dup(active.fileno()))
            try:
                with patch.multiple(server,job_dir=Mock(return_value=job),load_config=Mock(return_value=config),
                                    binding=Mock(return_value=("same",)),_launch_worker=Mock(side_effect=launch)), \
                     patch("archive_job.archive_index",return_value=None), \
                     patch("android_draft_pin.freeze_draft",return_value=pin):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        list(pool.map(lambda _:server._resume_android_offline(job.name,None,None,None,sequence=True),range(2)))
                    server._launch_worker.assert_called_once()
                self.assertEqual(server.read_json(job/"status.json")["_coordinator_history"],[{"attempt":1}])
            finally:
                for fd in held:
                    os.close(fd)
