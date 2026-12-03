"""Register a local Go adapter and verify both source binding and real isolated checks."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import extensions
import project


class TestExtensions(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        self.repo=self.root/"repo"
        self.repo.mkdir()
        self.inputs=self.root/"inputs"
        self.inputs.mkdir()
        self.config={"workspace":str(self.repo),"input_root":str(self.inputs)}
        self.adapter=self.root/"trusted.py"
        shutil.copy(Path(project.__file__).parent/"adapters/go_standard.py",self.adapter)
        files={"go.mod":"module example.com/labels\n\ngo 1.21\n",
               "label.go":'package labels\nfunc Label(n int) string { if n < 0 { return "expired" }; return "later" }\n',
               "label_test.go":'package labels\nimport "testing"\nfunc TestExpired(t *testing.T) { if Label(-1)!="expired" { t.Fatal("expired") } }\n'}
        self.files=files
        for p,text in files.items():
            (self.repo/p).write_text(text)
        for args in (["init","-q","--template="],["add","-A"],["-c","user.name=Demo","-c","user.email=none@invalid",
                    "commit","-qm","base"]):
            subprocess.run(["git","-C",str(self.repo),*args],check=True)
        self.detected=project.inspect_project(self.repo)
        self.base=self.detected["base_commit"]
        self.config["adapters"]=extensions.register([self.adapter],self.config)

    def route(self):
        return extensions.route(self.repo,self.base,self.detected,self.config)

    def test_registered_adapter_identity_and_exact_commit(self):
        plan,runner=self.route()
        self.assertEqual(plan["profile"],"go-standard")
        self.assertEqual(plan["test_naming"],["*_test.go"])
        self.assertEqual(plan["production_roots"],["."])
        self.assertEqual(set(plan["snapshot_files"]),set(self.files))
        self.adapter.write_text(self.adapter.read_text()+"\n# edited by owner\n")
        with self.assertRaisesRegex(ValueError,"身份或内容"):
            self.route()
        with self.assertRaisesRegex(ValueError,"身份或内容"):
            runner.run_checks(self.repo,plan,self.root/"unused")

    def test_refuse_project_intake_paths_aliases_and_ambiguous_adapters(self):
        for directory in (self.repo,self.inputs):
            p=directory/"adapter.py"
            shutil.copy(self.adapter,p)
            with self.assertRaises(ValueError):
                extensions.register([p],self.config)
        alias=self.root/"alias.py"
        alias.symlink_to(self.adapter)
        with self.assertRaises(ValueError):
            extensions.register([alias],self.config)
        other=self.root/"second.py"
        shutil.copy(self.adapter,other)
        self.config["adapters"]=extensions.register([self.adapter,other],self.config)
        with self.assertRaisesRegex(ValueError,"多个"):
            self.route()
        self.config["adapters"]=[]
        self.assertEqual(self.route(),(self.detected,None))

    def test_true_go_tests_bind_source_and_failure(self):
        plan,runner=self.route()
        work=self.root/"snapshot"
        work.mkdir()
        for p,text in self.files.items():
            (work/p).write_text(text)
        check=runner.run_checks(work,plan,self.root/"baseline")
        diagnostic=lambda r,folder:(r,(self.root/folder/"check.log").read_text()[-1000:],
                (self.root/folder/"go-test.jsonl").read_text()[-1300:] if (self.root/folder/"go-test.jsonl").exists() else "")
        self.assertEqual(check["status"],"passed",diagnostic(check,"baseline"))
        self.assertEqual(check["cases"],[dict(source="label_test.go",class_name="example.com/labels",
                                             method_name="TestExpired",status="passed")])
        (work/"label_test.go").write_text(self.files["label_test.go"]+
            'func TestToday(t *testing.T) { if Label(0)!="today" { t.Fatal("today") } }\n')
        check=runner.run_checks(work,plan,self.root/"red")
        self.assertEqual(check["status"],"tests_failed",diagnostic(check,"red"))
        self.assertEqual(check["failures"],1)
        self.assertTrue((self.root/"red/go-test.jsonl").is_file())

    def test_extensions_must_bind_checked_files_and_raw_evidence(self):
        good,_=self.route()
        malformed={**good,"snapshot_files":good["snapshot_files"]+["untracked.go"]}
        with self.assertRaisesRegex(ValueError,"未提交"):
            extensions._plan(self.repo,self.base,malformed)
        fake={"status":"passed","exit_code":0,"cases":[dict(source="label_test.go",method_name="TestExpired",
              class_name="sample",status="passed")],"failures":0,"skipped":0,"executed":1}
        self.adapter.write_text("def inspect(repo,base,detected):\n    return "+repr(good)+
                                "\ndef run_checks(snapshot,plan,out):\n    return "+repr(fake)+"\n")
        self.config["adapters"]=extensions.register([self.adapter],self.config)
        plan,executor=self.route()
        with self.assertRaisesRegex(ValueError,"原始测试"):
            executor.run_checks(self.repo,plan,self.root/"unused")


if __name__=="__main__":
    unittest.main()
