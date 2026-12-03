"""Exercise the project console over real stdio and detached worker processes."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest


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
        for f in ("server.py","manage.py","archive_job.py","managed_worktrees.py","common.py","AGENTS.md"):
            shutil.copy(HERE/f,self.package/f)
        (self.package/"providers.py").write_text("def list_providers():\n    return "+repr(MODELS))
        (self.package/"workflow.py").write_text(
            "import time\ndef run_job(config,title,files,out):\n    time.sleep(.05)\n"
            "    out.mkdir();(out/'received').write_text(title)\n"
            "    return {'status':'passed','roles':config['roles'],'files':files}")
        (self.package/"apply_change.py").write_text(
            "def apply_job(config,out):\n    return {'applied':(out/'received').is_file()}")
        (self.package/"subtask_flow.py").write_text(
            "def run_subtasks(job,config,title,files,subtasks):\n"
            "    return {'status':'subtasks_passed','received':subtasks}")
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

    def tool(self,name,args=None,error=False):
        r=self.rpc("tools/call",{"name":name,"arguments":args or {}})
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
                         {"list_models","get_roles","set_roles","inspect_project","start_job","status",
                          "apply_change","archive_job","create_worktree"})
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

    def test_dedup_and_freeze_roles_across_reconnect(self):
        req={"title":"修正倒计时","files":["doc.md"],"request_id":"one"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            runs=list(pool.map(lambda _:self.tool("start_job",req),range(2)))
        run=runs[0]["run_id"]
        self.assertEqual(run,runs[1]["run_id"])
        self.tool("set_roles",{"roles":{"developer":{"backend":"codex","model":"real-astra"}}})
        done=self.tool("status",{"run_id":run,"wait_seconds":4})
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
        for first_new_line in ("- 发布后，","- 需要临时 Git 工作树","- 用户要求按子任务提交时"):
            with self.subTest(first_new_line=first_new_line):
                old,marker,_=template.partition(first_new_line)
                self.assertTrue(marker)
                path.write_text(old)
                self.cli(*args)
                self.assertEqual(path.read_text(),template)
        custom=template+"项目自定义的工作说明\n"
        path.write_text(custom)
        result=subprocess.run([sys.executable,str(self.package/"manage.py"),*args],env=self.env,capture_output=True)
        self.assertNotEqual(result.returncode,0)
        self.assertEqual(path.read_text(),custom)


if __name__=="__main__":
    unittest.main()
