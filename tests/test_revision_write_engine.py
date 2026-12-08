"""Verify the same approved patch through preview, write-back, and retry."""
from pathlib import Path
import tempfile
import unittest

from apply_change import apply_job
from common import HERE, WorkflowError, canonical, git, read, save, sha
from policy import load_policy


class RevisionWriteEngineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        original = root / "original"
        original.mkdir()
        git(original, "init", "--template=", "-q")
        self.file = "quantity.py"
        self.before = b"count = 0\n"
        self.after = b"count = 1\n"
        (original / self.file).write_bytes(self.before)
        git(original, "add", self.file)
        self.commit(original)
        base = git(original, "rev-parse", "HEAD").stdout.decode().strip()
        self.copy = root / "copy"
        git(root, "clone", "--no-local", "-q", str(original), str(self.copy))
        self.config = {"workspace": str(original)}
        self.receipts = root / "copy-receipts"
        self.out = root / "job/revision-v3/artifacts"

        # Produce evidence in a third repository and leave both write destinations at base.
        builder = root / "builder"
        git(root, "clone", "--no-local", "-q", str(original), str(builder))
        (builder / self.file).write_bytes(self.after)
        (builder / self.file).chmod(0o755)
        git(builder, "add", self.file)
        self.commit(builder)
        candidate = git(builder, "rev-parse", "HEAD").stdout.decode().strip()
        tree = git(builder, "rev-parse", "HEAD^{tree}").stdout.decode().strip()
        patch = git(builder, "diff", "--binary", "--full-index", base, candidate).stdout
        self.out.mkdir(parents=True)
        (self.out / "change.patch").write_bytes(patch)
        checks = {"status": "passed", "failures": 0, "errors": 0, "tested_tree": tree,
                  "tested_commit": candidate, "case_artifact": "cases.json", "case_artifact_sha256": sha(b"[]")}
        self.evidence = {"base_commit": base, "candidate_commit": candidate, "gate": True, "tree": tree,
                         "change_id": "change", "patch_sha256": sha(patch), "baseline": {}, "candidate": checks,
                         "targeted": checks}
        for phase in ("targeted", "candidate"):
            (self.out / phase).mkdir()
            (self.out / phase / "cases.json").write_bytes(b"[]")
        review = {"approved": True, "standards_met": True, "commit": candidate, "change_id": "change",
                  "evidence_id": sha(canonical(self.evidence))}
        for name, body in {"contract": {}, "project": {}, "sources": [], "standards": {
                "user": (HERE / "standards.md").read_text(), "machine_rules": load_policy(self.config)},
                "evidence": self.evidence, "review": review}.items():
            save(self.out / (name + ".json"), body)
        self.report = {"status": "passed", "workspace_id": sha(str(original).encode()), "profile": "polyflow-native-unittest",
                       "workspace_type": "git", "base_commit": base, "version": 3, "candidate_commit": candidate,
                       "change_id": "change", "patch_sha256": sha(patch), "evidence_id": review["evidence_id"],
                       "review_passed": True, "evidence_passed": True, "changed_sources": [self.file], "changed_tests": [],
                       "postimages": {self.file: sha(self.after)}, "artifact_sha256": {
                           p.name: sha(p.read_bytes()) for p in self.out.iterdir() if p.is_file()}}
        save(self.out / "report.json", self.report)

    @staticmethod
    def commit(repo):
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "fixture")

    def run_change(self, preview=False):
        return apply_job(self.config, self.out, target_workspace=self.copy, receipts=self.receipts, preview=preview)

    def test_preview_apply_retry_and_mode_drift(self):
        initial = (self.copy/".git/index").read_bytes()
        self.assertEqual(self.run_change(preview=True)["files"], [self.file])
        self.assertFalse(self.receipts.exists())
        self.assertEqual((self.copy / self.file).read_bytes(), self.before)
        self.assertEqual(self.run_change()["status"], "applied")
        self.assertEqual(self.run_change()["status"], "already_applied")
        self.assertFalse((self.out / "applied.json").exists())
        self.assertEqual((self.copy / self.file).read_bytes(), self.after)
        self.assertEqual((Path(self.config["workspace"]) / self.file).read_bytes(), self.before)
        self.assertEqual((self.copy/".git/index").read_bytes(), initial)
        (self.copy / self.file).chmod(0o644)
        with self.assertRaises(WorkflowError):
            self.run_change()

    def test_lying_postimage_fails_before_any_write(self):
        self.report["postimages"][self.file] = sha(b"other")
        save(self.out / "report.json", self.report)
        with self.assertRaisesRegex(WorkflowError, "文件内容"):
            self.run_change()
        self.assertFalse(self.receipts.exists())
        self.assertEqual((self.copy / self.file).read_bytes(), self.before)

    def test_default_target_preserves_workspace_receipts(self):
        self.assertEqual(apply_job(self.config, self.out, preview=True)["status"], "preview")
        self.assertFalse((self.out / "applying.json").exists())
        self.assertEqual(apply_job(self.config, self.out)["status"], "applied")
        self.assertEqual(read(self.out / "applied.json")["candidate_commit"], self.report["candidate_commit"])
        self.assertEqual((self.copy / self.file).read_bytes(), self.before)

    def test_targeted_raw_case_and_hidden_worktree_edits_are_checked(self):
        payload = self.out / "targeted/cases.json"
        payload.write_bytes(b"[1]")
        with self.assertRaisesRegex(WorkflowError, "原始证据"):
            self.run_change(preview=True)
        payload.write_bytes(b"[]")
        git(self.copy, "update-index", "--assume-unchanged", self.file)
        (self.copy / self.file).write_bytes(self.before + b"extra = 2\n")
        self.assertFalse(git(self.copy, "status", "--porcelain").stdout)
        with self.assertRaisesRegex(WorkflowError, "验收基线"):
            self.run_change()
        self.assertFalse(self.receipts.exists())

    def test_missing_stamp_is_not_an_idempotent_write(self):
        self.run_change()
        marker = self.receipts / "applied.json"
        data = read(marker)
        del data["evidence_id"]
        save(marker, data)
        with self.assertRaisesRegex(WorkflowError, "写回回执"):
            self.run_change()
