"""Exercise the project console over real stdio and detached worker processes."""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import uuid


HERE=Path(__file__).resolve().parents[1]
MODELS={"codex":{"installed":True,"catalog_status":"ok","isolation_status":"checked_on_call",
        "isolated_auth_status":"signed_in","models":[{"id":"real-sol","kind":"model","default":True,
        "availability":"unverified"},{"id":"real-astra","kind":"model","default":False,"availability":"unverified"},
        {"id":"moving","kind":"alias"}]},"claude":{"installed":True,"catalog_status":"ok",
        "isolation_status":"checked","auth_status":"signed_in","isolated_auth_status":"signed_out",
        "models":[{"id":"other","kind":"model"}]}}


class TestConsole(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.package=self.root/"package"
        self.package.mkdir()
        self.state=self.root/"state"
        self.workspace=self.root/"workspace"
        self.workspace.mkdir()
        self.inputs=self.root/"inputs"
        self.inputs.mkdir()
        for f in ("server.py","manage.py","archive_job.py","managed_worktrees.py","common.py","writeback_target.py","lifecycle.py",
                  "coordinator_strategy.py","coordinator_resume.py","job_usage.py","job_progress.py","job_handoff.py","chat_session.py","delivery.py","decision_review.py",
                  "role_strategies.py","role_notes.py","rooms.py","model_recovery.py","provider_common.py","AGENTS.md"):
            shutil.copy(HERE/f,self.package/f)
        shutil.copytree(HERE/"private-roles",self.package/"private-roles")
        (self.package/"providers.py").write_text("def list_providers():\n    return "+repr(MODELS))
        (self.package/"workflow.py").write_text(
            "import time\ndef run_ordinary_job(job,request,running,*,meter=None):\n"
            "    config,title,files = (request[key] for key in ('config','title','files'))\n"
            "    out = job/'artifacts'\n    time.sleep(.05)\n"
            "    out.mkdir();(out/'received').write_text(title)\n"
            "    return {'status':'passed','roles':config['roles'],'files':files,'received_strategy':config['coordinator_strategy']}")
        (self.package/"apply_change.py").write_text(
            "def apply_job(config,out):\n    return {'applied':(out/'received').is_file()}")
        (self.package/"subtask_flow.py").write_text(
            "def run_subtasks(job,config,title,files,subtasks,meter=None):\n"
            "    return {'status':'subtasks_passed','received':subtasks,'received_strategy':config['coordinator_strategy']}")
        (self.package/"dual_subtasks.py").write_text(
            "def run_dual_subtasks(job,config,title,files,concurrency,meter=None,*,graph=False,retry=False,answer=None):\n"
            "    if graph:\n"
            "        with (job/'attempts').open('a') as log:\n"
            "            log.write(f'{concurrency} {retry} {answer is not None}\\n')\n"
            "        if retry:\n"
            "            assert answer is None\n"
            "        elif title=='clarify' and answer is None:\n"
            "            return {'status':'needs_clarification','question_id':'q','questions':['which one?']}\n"
            "        else:\n"
            "            return {'status':'blocked'}\n"
            "    return {'status':'dual_subtasks_passed','title':title,'concurrency':concurrency}\n")
        self.env=dict(os.environ,POLYFLOW_STATE=str(self.state))
        self.cli("init","--workspace",str(self.workspace),"--input-root",str(self.inputs),"--require-red")

    def cli(self,*argv):
        out=subprocess.check_output([sys.executable,str(self.package/"manage.py"),*argv],env=self.env,text=True)
        return json.loads(out)

    def rpc(self,method,params):
        req=dict(jsonrpc="2.0",id=1,method=method,params=params)
        r=subprocess.run([sys.executable,"-I",str(self.package/"server.py")],env=self.env,text=True,
                         input=json.dumps(req)+"\n",capture_output=True,check=True,timeout=10)
        return json.loads(r.stdout)["result"]

    def tool(self,name,args=None,error=False,meta=None):
        params={"name":name,"arguments":args or {}}
        if meta is not None:
            params["_meta"]=meta
        r=self.rpc("tools/call",params)
        self.assertEqual(bool(r.get("isError")),error,r)
        text=r["content"][0]["text"]
        return text if error else json.loads(text)

    def test_registered_project_config_roundtrip_and_real_catalogue_gate(self):
        dest=self.state/"console/.codex/config.toml"
        self.assertTrue((self.state/"console/.git").is_dir())
        self.assertTrue((self.state/"console/AGENTS.md").is_file())
        config=tomllib.loads(dest.read_text())["mcp_servers"]["polyflow"]
        self.assertEqual(config["env"]["POLYFLOW_STATE"],str(self.state))
        self.assertEqual(self.tool("list_models"),MODELS)
        self.assertEqual({tool["name"] for tool in self.rpc("tools/list",{})["tools"]},
                         {"chat_on","chat_off","chat_status","list_models","get_roles","set_roles","inspect_project","start_job","status","get_usage",
                          "get_coordinator_strategy","set_coordinator_strategy","set_role_strategy","answer_job","preview_change","apply_change","archive_job","create_worktree","resume_android_repair","resume_android_review","resume_graph"})
        self.assertFalse((self.workspace/".git").exists())
        self.assertTrue(json.loads((self.state/"config.json").read_text())["require_red"])
        before=self.tool("get_roles")["roles"]
        self.assertNotEqual(before["coordinator"],before["developer"])
        for spec in ({"backend":"codex","model":"moving"},{"backend":"claude","model":"other"},
                     {"backend":"codex","model":"not-a-model"}):
            self.tool("set_roles",{"roles":{"tester":spec}},error=True)
        self.assertEqual(self.tool("get_roles")["roles"],before)
        spec={"backend":"codex","model":"real-astra"}
        after=self.tool("set_roles",{"roles":{"developer":spec}})["roles"]
        self.assertEqual(after,{**before,"developer":spec})
        self.assertEqual(self.cli("roles")["roles"],after)

    def test_host_chat_control_and_binding_survive_new_connections(self):
        a = {"threadId": str(uuid.uuid4()), "x-codex-turn-metadata": {"turn_id": str(uuid.uuid4())}}
        b = {"threadId": str(uuid.uuid4())}
        requirement = {"title": "更新发货提示"}
        for meta in (a, b):
            empty = self.tool("chat_status", meta=meta)
            self.assertEqual(empty["reply"], "当前聊天：已关闭\n绑定工单：未绑定\n当前在岗：无")
        self.tool("chat_on", {"threadId": a["threadId"]}, error=True)
        self.tool("chat_on", meta={"threadId": "../other"}, error=True)
        self.tool("start_job", requirement, error=True, meta=a)
        for changed in (True, False):
            opened = self.tool("chat_on", meta=a)
            self.assertEqual(opened["connection"], "available")
            self.assertIs(opened["changed"], changed)
            self.assertIsNone(opened["run_id"])
        self.assertFalse((self.state / "jobs").exists())
        self.assertFalse(self.tool("chat_status", meta=b)["enabled"])

        release = self.root / "release"
        (self.package / "workflow.py").write_text(
            "import time\nfrom pathlib import Path\n"
            "def run_ordinary_job(job,request,running,*,meter=None):\n"
            "    row = meter.begin('developer', False)\n"
            f"    release = Path({str(release)!r})\n"
            "    deadline = time.monotonic() + 10\n"
            "    while not release.exists() and time.monotonic() < deadline: time.sleep(.02)\n"
            "    meter.end(row, None, 'passed')\n"
            "    row = meter.begin('reviewer', False)\n"
            "    meter.end(row, None, 'passed')\n"
            "    return {'status':'passed'}\n"
        )
        try:
            run = self.tool("start_job", requirement, meta=a)["run_id"]
            self.assertEqual(self.tool("start_job", requirement, meta=a)["run_id"], run)
            self.assertEqual([path.name for path in (self.state / "jobs").iterdir()], [run])
            snapshot = self.tool("chat_status", meta=a)
            self.assertEqual(snapshot["run_id"], run)
            self.assertIn(snapshot["handoff"]["reply"], snapshot["reply"])
            self.assertEqual(snapshot["active_roles"], ["developer"])
            self.assertIn("当前在岗：开发者", snapshot["reply"])
            off = self.tool("chat_off", meta=a)
            self.assertEqual(off["reply"], f"当前聊天：已关闭，原工单继续运行\n绑定工单：{run}")
            self.assertEqual(self.tool("chat_status", meta=a)["run_id"], run)
            self.assertFalse(self.tool("chat_status", meta=a)["enabled"])
            self.tool("status", {"run_id": run}, meta=b)
            self.assertIsNone(self.tool("chat_status", meta=b)["run_id"])
        finally:
            release.touch()
        self.assertEqual(self.tool("status", {"run_id": run, "wait_seconds": 4})["result"]["status"], "passed")
        operations = self.tool("get_usage", {"run_id": run})["usage"]["operations"]
        self.assertLess(operations[0]["started_at"], off["changed_at"])
        self.assertGreater(operations[1]["started_at"], off["changed_at"])
        self.assertGreaterEqual(operations[1]["ended_at"], operations[1]["started_at"])

    def test_device_repair_requires_pause_and_only_launches_one_worker_per_retry(self):
        (self.package/"android_maintenance.py").write_text(
            "import time\ndef validate_scope(scope): return scope\n"
            "def run_android_maintenance(job, request, attempt, checkpoint, meter):\n"
            "    time.sleep(.1)\n"
            "    with (job/'attempts.log').open('a') as stream: stream.write(str(attempt)+'\\n')\n"
            "    return {'attempt': attempt, 'checkpoint_id':'fixed', 'status': "
            "('paused_before_development' if attempt==1 else 'blocked' if attempt==2 else 'passed')}\n")
        scope = {"source_paths":["app/src/main/java/Card.kt"]}
        run=self.tool("start_job", {"title":"修复卡片","request_id":"repair","android_maintenance":scope})["run_id"]
        self.tool("start_job", {"title":"修复卡片","request_id":"repair"},error=True)
        def wait():
            return self.tool("status", {"run_id":run,"wait_seconds":4})["result"]["status"]
        self.assertEqual(wait(), "paused_before_development")
        self.assertEqual(self.cli("usage",run)["outcome"],"paused_before_development")
        with concurrent.futures.ThreadPoolExecutor(2) as workers:
            list(workers.map(lambda _:self.tool("resume_android_repair",{"run_id":run}),range(2)))
        self.assertEqual(wait(), "blocked")
        self.tool("resume_android_repair",{"run_id":run},error=True)
        self.cli("resume-android",run,"--retry-of","2")
        self.assertEqual(wait(), "passed")
        self.tool("resume_android_repair",{"run_id":run,"retry_of":2})
        self.assertEqual((self.state/"jobs"/run/"attempts.log").read_text().splitlines(), ["1","2","3"])

    def test_dedup_and_freeze_roles_across_reconnect(self):
        req={"title":"修正倒计时","files":["doc.md"],"request_id":"one"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            runs=list(pool.map(lambda _:self.tool("start_job",req),range(2)))
        run=runs[0]["run_id"]
        self.assertEqual(run,runs[1]["run_id"])
        self.tool("set_roles",{"roles":{"developer":{"backend":"codex","model":"real-astra"}}})
        done=self.tool("status",{"run_id":run,"wait_seconds":4})
        usage=self.tool("get_usage",{"run_id":run})
        self.assertEqual(usage,self.cli("usage",run))
        self.assertEqual(usage["usage"]["total"],done["usage"]["total"])
        self.assertEqual(usage["usage"]["operations"],[])
        self.assertEqual(done["result"]["roles"]["developer"]["model"],"real-sol")
        self.assertEqual(Path(done["artifacts_dir"],"received").read_text(),req["title"])
        self.assertEqual(self.tool("start_job",req)["run_id"],run)
        self.tool("start_job",dict(req,title="another"),error=True)
        self.tool("apply_change",{"run_id":run,"confirmed":False},error=True)
        self.assertTrue(self.tool("apply_change",{"run_id":run,"confirmed":True})["applied"])
        conf=self.state/"config.json"
        d=json.loads(conf.read_text())
        d["workspace"]="/other/workspace"
        conf.write_text(json.dumps(d))
        self.tool("apply_change",{"run_id":run,"confirmed":True},error=True)

    def test_refuses_invalid_tool_params_and_state_rebinding(self):
        self.tool("start_job",{},error=True)
        self.tool("start_job",{"title":"x","workspace":"/elsewhere"},error=True)
        self.tool("status",{"run_id":"../other"},error=True)
        other=self.root/"other"
        other.mkdir()
        r=subprocess.run([sys.executable,str(self.package/"manage.py"),"init","--workspace",str(other),
                          "--input-root",str(self.inputs)],env=self.env,capture_output=True)
        self.assertNotEqual(r.returncode,0)
        self.assertEqual(json.loads((self.state/"config.json").read_text())["workspace"],str(self.workspace))

    def test_workflow_is_frozen_on_cli_and_mcp_retries(self):
        original = {"title":"配送提示", "request_id":"default"}
        feature = self.tool("start_job", original)
        self.assertEqual(feature["workflow"], "feature")
        path = self.state / "jobs" / feature["run_id"] / "request.json"
        self.assertNotIn("workflow", json.loads(path.read_text()))
        self.assertEqual(self.tool("start_job", {**original, "workflow":"feature"})["run_id"], feature["run_id"])
        self.tool("start_job", {**original, "workflow":"bugfix"}, error=True)
        request = {"title":"配送提示", "request_id":"fix", "workflow":"bugfix"}
        for extra in ({"workflow":None}, {"workflow":"foo"}, {"subtasks":["one"]}, {"subtask_concurrency":1},
                      {"android_maintenance":{"source_paths":["app/A.kt"]}}, {"workflow":"feature","subtasks":["A"]}):
            self.tool("start_job", {**request, **extra}, error=True)
        repair = self.cli("run","--workflow","bugfix","--title",request["title"],"--request-id","fix")
        run_id = repair["run_id"]
        self.assertEqual(repair["workflow"], "bugfix")
        self.assertEqual(self.tool("status", {"run_id":run_id,"wait_seconds":5})["workflow"], "bugfix")
        self.assertEqual(self.tool("start_job", request)["run_id"], run_id)
        self.tool("start_job", {**original,"request_id":"fix"}, error=True)
        self.assertEqual(json.loads((path.parents[1]/run_id/"request.json").read_text())["workflow"], "bugfix")

    def test_workflow_is_part_of_the_archived_request_fingerprint(self):
        from archive_job import request_fingerprint
        from common import canonical, project_binding, sha
        config = json.loads((self.state/"config.json").read_text())
        title = "配送提示"
        old = sha(canonical([title, [], project_binding(config)]))
        self.assertEqual(request_fingerprint(title, [], config, workflow="feature"), old)
        digest = request_fingerprint(title, [], config, workflow="bugfix")
        self.assertNotEqual(digest, old)
        request = {"title":title, "request_id":"fix", "workflow":"bugfix"}
        run_id = self.tool("start_job", request)["run_id"]
        self.tool("status", {"run_id":run_id, "wait_seconds":5})
        # The miniature console uses a stub worker, so use a real-format synthetic index.
        index = {"run_id":run_id, "phase":"archived", "release_commit":"f"*40, "workflow":"bugfix",
                 "binding_sha256":sha(canonical(project_binding(config))), "workspace_id":sha(str(self.workspace).encode()),
                 "file_count":1, "byte_count":1, "request_sha256":digest}
        (self.state/"jobs"/run_id/"archive.json").write_text(json.dumps(index))
        self.assertEqual(self.tool("start_job", request)["state"], "archived")
        self.assertEqual(self.tool("status", {"run_id":run_id})["workflow"], "bugfix")
        self.tool("start_job", {**request, "workflow":"feature"}, error=True)

    def test_graph_concurrency_is_bound_to_request_and_clarified_retry(self):
        request = {"title":"clarify","request_id":"graph","graph_concurrency":2}
        for extra in ({"graph_concurrency":False},{"graph_concurrency":3},{"graph_concurrency":"1"},
                      {"subtasks":["A"]},{"subtask_concurrency":2},{"workflow":"feature"},{"workflow":"bugfix"},
                      {"android_maintenance":{"source_paths":["app/A.kt"]}}):
            self.tool("start_job",{**request,**extra},error=True)
        first=self.cli("run","--title","clarify","--request-id","graph","--graph-concurrency","2")
        run=first["run_id"]
        status=lambda: self.tool("status",{"run_id":run,"wait_seconds":5})
        self.assertEqual(self.tool("start_job",request)["run_id"],run)
        self.tool("start_job",{**request,"graph_concurrency":1},error=True)
        job=self.state/"jobs"/run
        self.assertEqual(json.loads((job/"request.json").read_text())["graph_concurrency"],2)
        pending=status()
        self.assertNotIn("workflow",pending)
        self.assertEqual(pending["result"]["status"],"needs_clarification")
        retry={"run_id":run,"expected_attempt":1}
        self.tool("resume_graph",retry,error=True)
        answer={"run_id":run,"question_id":"q","answer":"today first"}
        self.tool("answer_job",answer)
        blocked=status()
        self.assertTrue(blocked["can_resume_graph"])
        self.assertEqual(blocked["graph_attempt"],1)
        for invalid in (0, True, 2):
            self.tool("resume_graph",dict(retry,expected_attempt=invalid),error=True)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            attempts=list(pool.map(lambda _:self.tool("resume_graph",retry),range(2)))
        self.assertEqual([x["graph_attempt"] for x in attempts],[2,2])
        final=status()
        self.assertFalse(final["can_resume_graph"])
        self.assertEqual(final["result"]["status"],"dual_subtasks_passed")
        self.assertEqual(final["usage"]["rounds"][-1]["reason"],"technical_retry")
        self.assertEqual(self.cli("resume-graph",run,"--expected-attempt","1")["graph_attempt"],2)
        self.tool("resume_graph",dict(retry,expected_attempt=2),error=True)
        self.assertEqual(self.tool("answer_job",answer)["graph_attempt"],2)
        self.tool("answer_job",dict(answer,answer="pack first"),error=True)
        self.assertEqual((job/"attempts").read_text().splitlines(),["2 False False","2 False True","2 True False"])
        self.tool("apply_change",{"run_id":run,"confirmed":True},error=True)
        self.tool("archive_job",{"run_id":run,"revision":"a"*40},error=True)

    def test_dual_subtasks_dispatches_original_request_and_freezes_concurrency(self):
        request = {"title":"实现两个公开接口", "request_id":"two", "subtask_concurrency":2}
        for extra in ({"subtask_concurrency":True}, {"subtask_concurrency":3}, {"subtasks":["自填子任务"]}):
            self.tool("start_job", {**request, **extra}, error=True)
        job = self.tool("start_job", request)
        run_id = job["run_id"]
        result = self.tool("status", {"run_id":run_id, "wait_seconds":5})["result"]
        self.assertEqual(result, {"status":"dual_subtasks_passed", "title":request["title"], "concurrency":2})
        self.assertEqual(self.tool("start_job", request)["run_id"], run_id)
        self.tool("start_job", {**request,"subtask_concurrency":1}, error=True)
        self.tool("resume_graph",{"run_id":run_id,"expected_attempt":1},error=True)
        self.tool("apply_change", {"run_id":run_id,"confirmed":True}, error=True)

    def test_strategy_is_a_project_setting_independent_of_models_and_frozen_at_dispatch(self):
        config=self.state/"config.json"
        stored=json.loads(config.read_text())
        stored.pop("coordinator_strategy")
        config.write_text(json.dumps(stored))
        options=self.tool("get_coordinator_strategy")
        self.assertEqual(options["coordinator_strategy"],"classic-v1")
        self.assertEqual({row["strategy"] for row in options["available"]},
                         {"classic-v1","extract-check-v1","markdown-sections-v1"})
        original=self.tool("start_job",{"title":"旧版正常派单","request_id":"classic"})
        self.assertEqual(original["coordinator_strategy"],"classic-v1")
        self.tool("set_coordinator_strategy",{"strategy":"future"},error=True)
        self.assertEqual(json.loads(config.read_text()),stored)

        self.tool("set_coordinator_strategy",{"strategy":"extract-check-v1"})
        self.assertEqual(json.loads(config.read_text()),{**stored,"coordinator_strategy":"extract-check-v1"})
        self.assertEqual(self.cli("strategy")["coordinator_strategy"],"extract-check-v1")
        self.cli("init","--workspace",str(self.workspace),"--input-root",str(self.inputs),"--require-red")
        batch={"title":"分两步实现","subtasks":["第一项","第二项"],"request_id":"new-batch"}
        queued=self.tool("start_job",batch)
        self.cli("set-strategy","classic-v1")
        run_id=queued["run_id"]
        done=self.tool("status",{"run_id":run_id,"wait_seconds":5})
        self.assertEqual((done["coordinator_strategy"],done["result"]["received_strategy"]),
                         ("extract-check-v1","extract-check-v1"))
        self.assertEqual(self.tool("start_job",batch)["run_id"],run_id)
        self.assertEqual(self.tool("start_job",batch)["coordinator_strategy"],"extract-check-v1")
        request=json.loads((self.state/"jobs"/run_id/"request.json").read_text())
        self.assertIn("role_notes", request["config"])
        self.assertEqual({k:v for k,v in request["config"].items() if k!="role_notes"},
                         {**stored,"coordinator_strategy":"extract-check-v1"})
        classic=self.tool("status",{"run_id":original["run_id"],"wait_seconds":5})
        self.assertEqual(classic["result"]["received_strategy"],"classic-v1")
        self.assertEqual(self.cli("set-strategy", "markdown-sections-v1")["coordinator_strategy"], "markdown-sections-v1")
        self.assertEqual(self.tool("get_roles")["roles"], stored["roles"])

    def test_only_developer_strategy_changes_and_existing_jobs_keep_their_choice(self):
        roles = self.tool("get_roles")
        self.assertIn("impact-v1", roles["strategies"]["developer"]["available"])
        before = self.tool("start_job", {"title":"before"})
        self.tool("set_role_strategy", {"role":"tester", "strategy":"impact-v1"}, error=True)
        self.tool("set_role_strategy", {"role":"developer", "strategy":"impact-v1"})
        selected = self.cli("roles")
        expected = {**roles["roles"], "developer":{**roles["roles"]["developer"],"strategy":"impact-v1"}}
        self.assertEqual(selected["roles"], expected)
        after = self.tool("start_job", {"title":"after"})
        self.tool("set_roles", {"roles":{"developer":{"backend":"codex","model":"real-astra"}}})
        self.assertEqual(self.cli("roles")["roles"]["developer"]["strategy"],"impact-v1")
        self.cli("set-role-strategy","developer","default-v1")
        for job, strategy in ((before,"default-v1"), (after,"impact-v1")):
            snapshot=self.tool("status",{"run_id":job["run_id"],"wait_seconds":5})
            self.assertEqual(snapshot["role_strategies"]["developer"], strategy)
            self.assertTrue(snapshot["private_notes_pinned"])
            self.assertNotIn("private-roles",json.dumps(snapshot))

    def test_generalize_is_opt_in_and_pinned_to_new_tester_jobs(self):
        initial = self.tool("get_roles")
        for role, options in initial["strategies"].items():
            self.assertEqual(options["selected"], "default-v1")
            self.assertEqual("generalize-v1" in options["available"], role == "tester")
        self.tool("set_role_strategy", {"role":"developer", "strategy":"generalize-v1"}, error=True)
        self.assertEqual(self.tool("get_roles"), initial)
        before = self.tool("start_job", {"title":"before"})
        self.cli("set-role-strategy", "tester", "generalize-v1")
        selected = self.tool("get_roles")
        self.assertEqual(selected["strategies"]["tester"]["selected"], "generalize-v1")
        roles = initial["roles"]
        expected = {**roles, "tester":{**roles["tester"], "strategy":"generalize-v1"}}
        self.assertEqual(selected["roles"], expected)
        after = self.tool("start_job", {"title":"after"})
        self.tool("set_role_strategy", {"role":"tester", "strategy":"default-v1"})
        self.assertEqual(self.cli("roles")["strategies"], initial["strategies"])
        for job, assigned in ((before, roles), (after, expected)):
            snapshot = self.tool("status", {"run_id":job["run_id"], "wait_seconds":5})
            self.assertEqual(snapshot["result"]["roles"], assigned)
            self.assertEqual(snapshot["role_strategies"],
                             {role:spec.get("strategy", "default-v1") for role, spec in assigned.items()})

    def test_worker_replays_pre_upgrade_request_using_original_default(self):
        import uuid
        run_id=str(uuid.uuid4())
        job=self.state/"jobs"/run_id
        job.mkdir(parents=True)
        config=json.loads((self.state/"config.json").read_text())
        config.pop("coordinator_strategy")
        request={"title":"旧作业","files":[],"config":config}
        (job/"request.json").write_text(json.dumps(request))
        self.cli("set-strategy","extract-check-v1")
        subprocess.run([sys.executable,"-I",str(self.package/"server.py"),"--worker",run_id],
                       check=True,env=self.env,timeout=10)
        done=self.tool("status",{"run_id":run_id})
        self.assertEqual(done["coordinator_strategy"],"classic-v1")
        self.assertEqual(done["result"]["received_strategy"],"classic-v1")

    def test_batch_order_is_frozen_across_cli_and_mcp_retries(self):
        steps=["收藏列表", "首页收藏入口"]
        request={"title":"新增收藏 Tab","request_id":"favorites","subtasks":steps}
        first=self.cli("run","--title",request["title"],"--request-id","favorites",
                       "--subtask",steps[0],"--subtask",steps[1])
        self.assertEqual(self.tool("start_job",request)["run_id"],first["run_id"])
        done=self.tool("status",{"run_id":first["run_id"],"wait_seconds":5})
        self.assertEqual(done["result"]["received"],steps)
        for wrong in (True,0,13):
            self.tool("status",{"run_id":first["run_id"],"step":wrong},error=True)
        self.tool("apply_change",{"run_id":first["run_id"],"confirmed":True},error=True)
        for wrong in (list(reversed(steps)), [], [" "], [0], ["a","a"]):
            self.tool("start_job",dict(request,subtasks=wrong),error=True)
        self.tool("start_job",{"title":request["title"],"request_id":"favorites"},error=True)

    def test_reinit_updates_factory_console_instructions_and_protects_custom_edits(self):
        template=(HERE/"AGENTS.md").read_text()
        path=self.state/"console/AGENTS.md"
        args=("init","--workspace",str(self.workspace),"--input-root",str(self.inputs),"--require-red")
        historical=(HERE/"tests/fixtures/console-before-strategy.md").read_bytes()
        self.assertEqual(hashlib.sha256(historical).hexdigest(),
                         "a424e2c0e4ac60ec92ebadd255edd676ecb5ac902a247929747c16de1c1d491e")
        for marker in ("- 发布后，","- 需要临时 Git 工作树","- 用户要求按子任务提交时",None):
            with self.subTest(marker=marker):
                old=historical if marker is None else historical[:historical.index(marker.encode())]
                path.write_bytes(old)
                self.cli(*args)
                self.assertEqual(path.read_text(),template)
        custom=template+"项目自定义的工作说明\n"
        path.write_text(custom)
        result=subprocess.run([sys.executable,str(self.package/"manage.py"),*args],env=self.env,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(path.read_text(),custom)


if __name__=="__main__":
    unittest.main()
