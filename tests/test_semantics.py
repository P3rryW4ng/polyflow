import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import WorkflowError, git
from semantics import public_index, validate_bindings


class TestSemantics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        git(self.repo, "init", "--template=", "-q")

    def baseline(self, files):
        for path, source in files.items():
            dest = self.repo / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(source)
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=test", "-c", "user.email=test@localhost",
            "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
        return git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()

    def test_python_index_uses_only_baseline_public_names(self):
        prod = "src/dispatch/labels.py"
        files = {
            prod: """__all__ = ['shipping_label', 'Rules']
def internal_named_helper(): pass
def shipping_label(days='SECRET_DEFAULT'):
    # SECRET_COMMENT
    def secret_nested(): pass
    return 'SECRET_BODY'
class Rules:
    def public_method(self): pass
    def _hidden_method(self): pass
""",
            "src/unrequested.py": "def outside_plan(): pass",
            "src/private-roles/notes.py": "def role_note(): pass",
            "tests/test_x.py": "def test_private(): pass"}
        base = self.baseline(files)
        (self.repo / prod).write_text("def dirty_worktree(): pass")
        plan = {"kind":"python", "base_commit":base,
                "production_files":[prod,"src/missing.py","src/private-roles/notes.py","tests/test_x.py"],
                "test_files":["tests/test_x.py"]}
        rows = public_index(self.repo, base, plan)
        self.assertEqual([r["symbol"] for r in rows], [
            "dispatch.labels.Rules", "dispatch.labels.Rules.public_method", "dispatch.labels.shipping_label"])
        self.assertTrue(all(r["path"] == prod and set(r) == {"id", "path", "symbol"} for r in rows))
        out = json.dumps(rows)
        for marker in ("SECRET", "_hidden_method", "secret_nested", "dirty_worktree", "outside_plan", "role_note"):
            self.assertNotIn(marker, out)
        with self.assertRaises(WorkflowError):
            public_index(self.repo, base, {**plan, "base_commit":"0"*40})

    @unittest.skipUnless(shutil.which("node"), "Node adapter unavailable")
    def test_node_real_parser_only_explicit_exports(self):
        files = {
            "src/index.mjs": """const text='export function secret_string(){}';
/* export class SecretComment {} */
const local = () => 'secret';
export { local as shipment };
export class Status { privateMethod() { return text; } }
export default local;
""",
            "src/legacy.cjs": "module.exports = { publicAlias: () => 'hidden' };",
            "src/shadow.cjs": "const exports={}; exports.fake=2;",
            "src/other.mjs": "exports.unknown=1;"
        }
        base = self.baseline(files)
        rows = public_index(self.repo, base, {"kind":"node","production_files":list(files)})
        self.assertEqual({(r["path"],r["symbol"]) for r in rows},
                         {("src/index.mjs","Status"),("src/index.mjs","default"),("src/index.mjs","shipment"),
                          ("src/legacy.cjs","publicAlias")})

    def test_android_layout_and_a_verified_weak_module_scope(self):
        layout = "app/src/main/res/layout/order_badge.xml"
        base = self.baseline({"app/build.gradle":"// not copied",layout:"<View/>"})
        plan = {"kind":"android", "modules":[".", "app", "other"],
                "evidence":["app/build.gradle", "other/build.gradle"]}
        scope = public_index(self.repo, base, plan)
        self.assertEqual([(r["symbol"],r["path"]) for r in scope], [("Gradle module directory app","app/build.gradle")])
        rows = public_index(self.repo, base, {**plan, "production_files":[layout]})
        self.assertEqual([(r["symbol"],r["path"]) for r in rows], [("R.layout.order_badge",layout)])
        self.assertEqual(public_index(self.repo, base, {"kind":"rust","production_files":[layout]}), [])

    @unittest.skipUnless(shutil.which("go"), "Go toolchain unavailable")
    def test_go_ast_pinned_symbols_and_package_boundaries(self):
        files = {
            "labels/labels.go": """package labels
func init() { panic("repository init must never run") }
// SecretComment
func ShippingLabel(days int) string { return "SecretBody" }
func local() {}
type internal struct{}
type Counter[T any] struct{ Field int }
type Label = string
""",
            "labels/display.go": """package labels
func (r *Counter[T]) Display() {}
func (r internal) HiddenReceiver() {}
func (r *Counter[T]) privateMethod() {}
""",
            "labels/platform.go": "//go:build polyflow_nondefault\n\npackage labels\nfunc Inactive() {}",
            "labels/labels_test.go": "package labels\nfunc TestOnly() {}",
            "cmd/start.go": "package main\nfunc ExecutableOnly() {}",
            "bad/a.go": "package first\nfunc Ambiguous() {}",
            "bad/b.go": "package second\ntype AmbiguousType int",
            "broken/b.go": "package broken\nfunc Damaged(",
            "private-roles/note.go": "package private\nfunc RoleNote() {}",
        }
        base = self.baseline(files)
        (self.repo / "labels/labels.go").write_text("package labels\nfunc Dirty() {}")
        plan = {"kind": "go", "base_commit": base, "production_files": list(files), "test_files": []}
        rows = public_index(self.repo, base, plan)
        self.assertEqual([(r["path"], r["symbol"]) for r in rows], [
            ("labels/display.go", "labels.Counter.Display"),
            ("labels/labels.go", "labels.Counter"),
            ("labels/labels.go", "labels.Label"),
            ("labels/labels.go", "labels.ShippingLabel"),
        ])
        self.assertTrue(all(r["id"].startswith("go:") for r in rows))
        with patch("semantics.shutil.which", return_value=None):
            self.assertEqual(public_index(self.repo, base, plan), [])

    def test_target_and_requirement_namespaces_are_distinct(self):
        ids = [{"id":"python:verified", "path":"src/labels.py", "symbol":"labels.shipment"}]
        docs = [{"segments":[{"id":"chat","text":"发货倒计时"}]}]
        good = {"term":"倒计时","target_id":"python:verified","reason":"标签的调用入口","refs":["chat"]}
        self.assertEqual(validate_bindings([good], ids, docs), [good])
        self.assertEqual(validate_bindings([], ids, docs), [])
        for field, invalid in [("target_id","chat"),("target_id","forged"),("refs",["python:verified"]),
                               ("refs",["missing"]),("refs","chat"),("refs",["chat","chat"]),
                               ("refs",[{"id":"chat"}]),("reason",1),("term",False)]:
            with self.subTest(field=field, invalid=invalid), self.assertRaises(WorkflowError):
                validate_bindings([{**good, field:invalid}], ids, docs)
        with self.assertRaisesRegex(WorkflowError, "重复"):
            validate_bindings([good,good], ids, docs)


if __name__ == "__main__":
    unittest.main()
