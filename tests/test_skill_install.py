"""Exercise the standalone Skill against local versioned release assets."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

import build_release
from skills.polyflow.scripts import polyflow as skill


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "skills/polyflow/scripts/polyflow.py"


class SkillInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.installation = self.root / "installed"
        self.empty = self.root / "empty"
        self.empty.mkdir()
        self.project = self.root / "ordinary-project"
        self.project.mkdir()
        (self.project / "original").write_text("keep")
        self.source = self.root / "source"
        self.source.mkdir()
        # Keep the installer, control plane and CLI real. Avoid querying model backends.
        for filename in build_release.RELEASE_FILES:
            destination = self.source / filename
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / filename, destination)
        (self.source / "providers.py").write_text(
            "def list_providers():\n"
            "    return {'codex': {'installed': True, 'catalog_status': 'ok',\n"
            "        'isolation_status': 'checked_on_call', 'isolated_auth_status': 'signed_in',\n"
            "        'models': [{'id': 'fixture', 'kind': 'model', 'default': True}]}}\n"
        )
        self.env = {**os.environ, "CODEX_THREAD_ID": str(uuid4()), "POLYFLOW_SKILL_HOME": str(self.installation)}

    def publish(self, version):
        release = self.root / version
        with patch.object(build_release, "PROJECT", self.source):
            manifest, archive = build_release.build(version, release)
        self.env["POLYFLOW_RELEASE_DIR"] = str(release)
        return json.loads(manifest.read_text())["sha256"], archive

    def test_release_contains_matching_skill_sources(self):
        _, archive = self.publish("0.2.2")
        with zipfile.ZipFile(archive) as package:
            self.assertEqual(package.read("VERSION"), b"0.2.2\n")
            for filename in build_release.SKILL_FILES:
                self.assertEqual(package.read(filename), (ROOT / filename).read_bytes())

    def call(self, *args, ok=True, env=None, cwd=None):
        process = subprocess.run([sys.executable, "-I", str(HELPER), *map(str, args)],
                                 cwd=cwd or self.empty, env=self.env if env is None else env,
                                 text=True, capture_output=True, timeout=15)
        self.assertEqual(process.returncode, 0 if ok else 1, process.stderr or process.stdout)
        return json.loads(process.stdout)

    def git_copy(self, name):
        target = self.root / name
        env = {k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
        subprocess.run(["git", "init", "--quiet", "--template=", target], env=env, check=True)
        return target

    def test_first_enable_recognizes_the_current_project_and_keeps_each_chats_binding_on_upgrade(self):
        digest, _ = self.publish("0.2.0")
        git = self.git_copy("app")
        (self.project / "package.json").write_text("{}")
        selected = self.call("check", cwd=self.project)
        self.assertEqual(selected["workspace"], str(self.project))
        self.assertEqual(self.call("check", cwd=git)["workspace"], str(git))
        self.assertFalse(self.call("status", cwd=self.project)["enabled"])
        self.assertFalse(self.installation.exists())
        opened = self.call("activate", "--sha256", digest, "--preview-only", cwd=self.project)
        self.assertEqual(opened["workspace"], selected["workspace"])
        self.assertFalse((self.installation / "sample").exists())
        config = json.loads(next(self.installation.glob("projects/*/config.json")).read_text())
        self.assertEqual(config["input_root"], str(self.project))
        self.call("off", cwd=git)
        self.assertEqual(self.call("check", cwd=git)["workspace"], str(self.project))
        self.call("check", "--workspace", git, cwd=git, ok=False)
        self.call("activate", "--sha256", digest, "--workspace", git, cwd=git, ok=False)
        updated, _ = self.publish("0.2.1")
        reopened = self.call("activate", "--sha256", updated, cwd=git)
        self.assertEqual(reopened["workspace"], str(self.project))
        self.assertTrue(reopened["preview_only"])
        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        chosen = self.call("check", "--workspace", git, cwd=self.project, env=other)
        self.assertEqual(chosen["workspace"], str(git))
        explicit = self.call("activate", "--sha256", updated, "--workspace", git, cwd=self.project, env=other)
        self.assertEqual(explicit["workspace"], str(git))
        self.assertFalse(explicit["preview_only"])
        self.assertEqual(self.call("status")["workspace"], str(self.project))
        self.assertEqual(sorted(p.name for p in self.project.iterdir()), ["original", "package.json"])

    def test_discovery_stays_local_and_empty_chat_keeps_its_sample(self):
        digest, _ = self.publish("0.2.0")
        sample = str(self.installation / "sample/project")
        project = self.git_copy("parent")
        nested = project / "docs"
        nested.mkdir()
        (nested / "notes.md").write_text("requirements")
        marker = self.project / "pyproject.toml"
        marker.write_text("")
        (nested / "pyproject.toml").symlink_to(marker)
        (nested / ".git").symlink_to(project / ".git")
        private = project / ".codex"
        private.mkdir()
        (private / "package.json").write_text("{}")
        for cwd in (self.empty, nested, private, self.root):
            self.assertEqual(self.call("check", cwd=cwd)["workspace"], sample)
        plain = self.root / "plain"
        (plain / "tests").mkdir(parents=True)
        (plain / "tests/test_app.py").write_text("import unittest")
        self.assertEqual(self.call("check", cwd=plain)["workspace"], str(plain))
        activate = ("activate", "--sha256", digest)
        self.assertEqual(self.call(*activate)["workspace"], sample)
        self.assertEqual(self.call(*activate, cwd=project)["workspace"], sample)

    def test_document_only_dispatch_and_explicit_auto_share_one_bound_request(self):
        with (self.source / "server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n    pass\n")
        shutil.copyfile(ROOT / "examples/task-graph/gallery/package.json", self.project / "package.json")
        document = self.project / "退款 需求.md"
        document.write_text("只改线上渠道。")
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", digest, cwd=self.project)
        request = ("start", "--request-id", str(uuid4()), "--file", document)
        first = self.call(*request)
        self.assertEqual(self.call(*request, "--workflow", "auto")["run_id"], first["run_id"])
        self.call(*request, "--workflow", "impact-preview", ok=False)
        self.call(*request, "--file", "other.md", ok=False)
        jobs = next(self.installation.glob("projects/*/jobs"))
        self.assertEqual([job.name for job in jobs.iterdir()], [first["run_id"]])
        saved = json.loads((jobs / first["run_id"] / "request.json").read_text())
        self.assertEqual((saved["title"], saved["files"]), ("", [str(document)]))
        self.assertTrue(saved["automatic"])
        self.assertEqual(saved["workflow"], "impact-preview")
        ordinary = self.call("start", "--request-id", str(uuid4()), "--title", "修改文案", "--file", document)
        self.assertEqual(ordinary["workflow"], "feature")
        self.assertNotIn("automatic", json.loads((jobs / ordinary["run_id"] / "request.json").read_text()))

    def test_wait_returns_only_the_bound_status_and_never_starts_or_rebinds(self):
        with (self.source / "server.py").open("a") as source:
            source.write("""
def _launch_worker(job, active, initial):
    pending = dict(status='needs_clarification', question_id='q1', questions=['哪个渠道？'])
    save_json(job/'status.json', dict(initial, state='finished', result=pending))
""")
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", digest, "--preview-only")
        first = self.call("start", "--request-id", str(uuid4()), "--file", "01-配送提示.md")
        run_id = first["run_id"]
        wait = ("wait", "--run-id", run_id)
        status = self.call("status")
        self.assertIn("哪个渠道", status["reply"])
        self.assertTrue(status["preview_only"])
        self.assertEqual(self.call(*wait), status)
        self.call("off")
        self.assertEqual(self.call(*wait), self.call("status"))
        self.call(*wait, "--run-id", run_id, ok=False)
        self.call("wait", "--run-id", "bad", ok=False)
        self.call("wait", "--run-id", str(uuid4()), ok=False)
        self.call(*wait, ok=False, env={**self.env, "CODEX_THREAD_ID": str(uuid4())})
        self.assertEqual(self.call("status")["run_id"], run_id)
        jobs = self.installation / "sample/state/jobs"
        self.assertEqual([job.name for job in jobs.iterdir()], [run_id])
        request = json.loads((jobs / run_id / "request.json").read_text())
        self.assertEqual((request["title"], request["files"], request["workflow"]),
                         ("", ["01-配送提示.md"], "impact-preview"))
        self.assertNotIn("automatic", request)

    def test_wait_polls_until_timeout_completion_or_a_changed_binding(self):
        identity = self.env["CODEX_THREAD_ID"]
        run_id = str(uuid4())
        running = {"run_id": run_id, "job_state": "running"}
        finished = {**running, "job_state": "finished"}
        with patch.object(skill, "bound_command") as status, patch.object(skill, "time") as clock:
            clock.monotonic.side_effect = [10, 11, 45]
            status.return_value = running
            self.assertEqual(skill.wait_for_job(self.installation, identity, [run_id]), running)
            clock.sleep.assert_called_once_with(2)
            self.assertEqual([call.args[2].command for call in status.call_args_list], ["status", "status"])
            clock.monotonic.side_effect = [10, 11, 13]
            status.side_effect = [running, finished]
            self.assertEqual(skill.wait_for_job(self.installation, identity, [run_id]), finished)
            clock.monotonic.side_effect = [10, 11]
            status.side_effect = [running, {**running, "run_id": str(uuid4())}]
            with self.assertRaisesRegex(ValueError, "不一致"):
                skill.wait_for_job(self.installation, identity, [run_id])

    def test_release_contains_the_five_layer_gallery_with_locked_vitest_and_strict_copy_check(self):
        import copy_typecheck
        import typescript_vitest

        digest, _ = self.publish("0.2.0")
        activated = self.call("activate", "--sha256", digest)
        graph = Path(activated["target"]) / "examples/task-graph"
        # Combine the two directories exactly as in the ordinary chat guide.
        layers = graph / "gallery-layers"
        files = {p.relative_to(layers).as_posix(): p.read_bytes()
                 for p in layers.rglob("*") if p.is_file()}
        for name in ("package-lock.json", "tsconfig.json", "vitest.config.ts"):
            files[name] = (graph / "gallery" / name).read_bytes()
        package = json.loads(files["package.json"])
        self.assertNotIn("polyflowCopyCase", package)
        plan = typescript_vitest.inspect(set(files), lambda path: files[path].decode(), package)
        self.assertEqual(plan["reason"], "")
        self.assertEqual(plan["architecture"]["runner"]["script"], "check:tickets")
        modules = {"page", "view-model", "service", "repository", "refund"}
        self.assertEqual(set(plan["production_files"]), {f"lib/{m}.ts" for m in modules})
        self.assertEqual(set(plan["test_files"]), {f"specs/{m}.spec.ts" for m in modules})
        self.assertTrue(copy_typecheck.enabled({name: (body, False) for name, body in files.items()}))

    def test_register_existing_git_copy_on_activation_or_reactivation_without_retargeting(self):
        digest, _ = self.publish("0.2.0")
        target = self.git_copy("separate copy")
        other = self.git_copy("other copy")
        original = ("--workspace", self.project)
        copy = ("--writeback-copy", target)
        activate = ("activate", "--sha256", digest)
        for bad in (("--writeback-copy", "relative"), ("--writeback-copy", self.project),
                    ("--writeback-copy", self.source), (*copy, "--writeback-copy", other)):
            self.call("check", *original, *bad, ok=False)
            self.call(*activate, *original, *bad, ok=False)
        self.assertFalse((self.installation / "current.json").exists())
        plan = self.call("check", *original, *copy)
        self.assertEqual(plan["writeback_copy"], str(target))
        self.assertEqual(self.call(*activate, *original, *copy)["writeback_copy"], str(target))
        config = next(self.installation.glob("projects/*/config.json"))
        saved = config.read_bytes()
        self.assertEqual(json.loads(saved)["writeback_copy"]["path"], str(target))
        self.call(*activate, *copy)
        self.call(*activate)
        self.call("check", "--writeback-copy", other, ok=False)
        self.call(*activate, "--writeback-copy", other, ok=False)
        self.assertEqual(config.read_bytes(), saved)
        second = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.call(*activate, "--preview-only", env=second)
        registered = self.call(*activate, "--writeback-copy", other, env=second)
        self.assertTrue(registered["preview_only"])
        self.assertIn(str(other), registered["reply"])
        sample = json.loads((self.installation / "sample/state/config.json").read_bytes())
        self.assertEqual(sample["writeback_copy"]["path"], str(other))

    def test_copy_review_and_confirmation_use_only_the_enabled_chats_displayed_ids(self):
        # Keep the real job and chat locks. Simulate the reviewed job and the write-back service.
        with (self.source / "server.py").open("a") as source:
            source.write("""
def _launch_worker(job, active, initial):
    pass

def _current_status(job, config, **options):
    record = dict(run_id=job.name, state='finished', workflow='impact-preview', result=dict(status='passed'),
                  impact_confirmation=dict(preview_id='a'*64), delivery={}, handoff=dict(reply='终审通过'))
    if (job/'written').exists():
        record.update(copy_regression=dict(status='failed'), handoff=dict(reply='副本回归未通过'))
    return record
""")
        (self.source / "impact_writeback.py").write_text("""
def process(job, config, record, approval_id):
    with (job/'calls').open('a') as calls:
        calls.write((approval_id or 'preview') + '\\n')
    if approval_id is not None and approval_id != 'b'*64:
        raise ValueError('原确认已失效')
    path = config['writeback_copy']['path']
    status, reply = 'preview', '副本 ' + path + '\\n-旧\\n+新'
    if approval_id:
        (job/'written').touch()
        status, reply = 'regression_failed', '副本回归未通过'
    return dict(run_id=job.name, workflow='impact-preview', approval_id='b'*64, reply=reply, status=status,
                writeback_target=dict(kind='copy', path=path), files=['offer.ts'], tests=dict(executed=5))
""")
        digest, _ = self.publish("0.2.0")
        target = self.git_copy("writeback")
        activate = ("activate", "--sha256", digest)
        self.call(*activate, "--preview-only")
        start = ("start", "--title", "退票文案", "--request-id")
        run_id = self.call(*start, str(uuid4()))["run_id"]
        self.call(*activate, "--writeback-copy", target)
        self.assertEqual(self.call("status")["run_id"], run_id)
        view = ("preview-copy", "--run-id", run_id)
        shown = self.call(*view)
        self.assertEqual(shown["reply"], f"副本 {target}\n-旧\n+新")
        self.assertEqual((shown["run_id"], shown["status"], shown["tests"]["executed"]), (run_id, "preview", 5))
        self.assertEqual(shown["chat_id"], self.env["CODEX_THREAD_ID"])
        approval = shown["approval_id"]
        command = ("confirm-copy", "--run-id", run_id, "--approval-id", approval)
        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.call(*activate, env=other)
        self.call("off")
        for operation in (view, command):
            self.assertIn("已关闭", self.call(*operation, ok=False)["error"])
            self.assertIn("没有绑定工单", self.call(*operation, env=other, ok=False)["error"])
        self.call(*activate)
        for invalid in ((*view, *view[1:]), (*command, *view[1:]), (*command, *command[-2:]),
                        (*command[:-1], approval[:-1]), (*command[:-1], "z"*64)):
            self.call(*invalid, ok=False)
        self.assertIn("原确认已失效", self.call(*command[:-1], "a"*64, ok=False)["error"])
        for _ in range(2):
            result = self.call(*command)
            self.assertEqual((result["run_id"], result["approval_id"], result["status"]),
                             (run_id, approval, "regression_failed"))
        status = self.call("status")
        self.assertEqual(status["copy_regression"], {"status":"failed"})
        self.assertIn("副本回归未通过", status["reply"])
        self.assertTrue(status["preview_only"])
        self.assertEqual(self.call(*start, str(uuid4()))["workflow"], "impact-preview")
        for operation in (view, command):
            self.assertIn("不一致", self.call(*operation, ok=False)["error"])
        calls = self.installation / "sample/state/jobs" / run_id / "calls"
        self.assertEqual(calls.read_text().splitlines(), ["preview", "a"*64, approval, approval])

    def test_retry_copy_passes_only_the_displayed_failure_under_the_same_chat(self):
        # Exercise packaged Skill and CLI routing, with a stub at the retry service boundary.
        with (self.source / "server.py").open("a") as source:
            source.write("""
def _launch_worker(job, active, initial):
    pass

def _current_status(job, config, **options):
    return dict(run_id=job.name, state='finished', workflow='impact-preview',
                copy_regression=dict(status='failed', attempt=2, approval_id='d'*64),
                handoff=dict(reply='副本回归失败，保留现场'))

def retry_copy(run_id, approval_id, expected_attempt):
    with (job_dir(run_id)/'calls').open('a') as calls:
        print(approval_id, expected_attempt, file=calls)
    if approval_id != 'd'*64 or expected_attempt != 2:
        raise ValueError('回执或轮号不一致')
    return dict(run_id=run_id, status='regression_passed', approval_id=approval_id, reply='重新回归通过',
                writeback_target=dict(kind='copy', path=load_config()['writeback_copy']['path']),
                regression=dict(approval_id=approval_id, attempt=3, status='passed'))
""")
        digest, _ = self.publish("0.2.0")
        activate = ("activate", "--sha256", digest, "--preview-only")
        target = self.git_copy("retry-target")
        self.call(*activate, "--writeback-copy", target)
        start = ("start", "--title", "退票文案", "--request-id")
        run_id = self.call(*start, str(uuid4()))["run_id"]
        shown = self.call("status")
        self.assertIn("副本回归失败", shown["reply"])
        attempt, approval = shown["copy_regression"]["attempt"], shown["copy_regression"]["approval_id"]
        retry = ("retry-copy", "--run-id", run_id, "--approval-id", approval, "--expected-attempt", attempt)
        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.call(*activate, env=other)
        self.assertIn("没有绑定工单", self.call(*retry, env=other, ok=False)["error"])
        self.call("off")
        self.assertIn("已关闭", self.call(*retry, ok=False)["error"])
        self.call(*activate)
        for invalid in ((*retry, *retry[1:3]), (*retry, *retry[3:5]), (*retry, *retry[-2:]),
                        (*retry[:-1], 0), (*retry[:-1], -1), (*retry[:4], "z"*64, *retry[-2:])):
            self.call(*invalid, ok=False)
        calls = self.installation / "sample/state/jobs" / run_id / "calls"
        self.assertFalse(calls.exists())
        self.assertIn("不一致", self.call(*retry[:-1], 3, ok=False)["error"])
        self.assertIn("不一致", self.call(*retry[:4], "a"*64, *retry[-2:], ok=False)["error"])
        for _ in range(2):
            result = self.call(*retry)
            self.assertEqual((result["run_id"], result["approval_id"], result["regression"]["attempt"]),
                             (run_id, approval, 3))
            self.assertEqual(result["writeback_target"], dict(kind="copy", path=str(target)))
        self.assertTrue(self.call("status")["preview_only"])
        self.assertEqual(self.call(*start, str(uuid4()))["workflow"], "impact-preview")
        self.assertIn("不一致", self.call(*retry, ok=False)["error"])
        self.assertEqual(calls.read_text().splitlines(), [approval+" 3", "a"*64+" 2", approval+" 2", approval+" 2"])

    def test_select_role_strategy_from_installed_skill(self):
        digest, _ = self.publish("0.1.4")
        self.call("activate","--sha256",digest,"--workspace",self.project)
        before = self.call("roles")
        self.call("set-role-strategy","developer","impact-v1")
        after = self.call("roles")
        self.assertEqual(after["roles"]["developer"], {**before["roles"]["developer"], "strategy":"impact-v1"})
        for role in ("coordinator","tester","reviewer"):
            self.assertEqual(after["roles"][role], before["roles"][role])
        self.call("off")
        self.call("set-role-strategy","developer","default-v1",ok=False)
        self.assertEqual(self.call("roles")["roles"], after["roles"])

    def test_install_same_version_update_and_corrupt_update_keep_project_and_chat(self):
        original_digest, first = self.publish("0.1.0")
        preview = self.call("check", "--workspace", self.project)
        self.assertEqual((preview["action"], preview["current_version"], preview["source"]), ("install", None, str(first)))
        self.assertFalse(self.call("status")["enabled"])
        self.assertFalse(self.installation.exists())
        self.call("start", "--request-id", str(uuid4()), "--title", "rejected", ok=False)
        rejected = self.call("activate", "--sha256", "0"*64, "--workspace", self.project, ok=False)
        self.assertIn("清单已变化", rejected["error"])
        self.assertFalse((self.installation / "current.json").exists())
        opened = self.call("activate", "--sha256", original_digest, "--workspace", self.project)
        self.assertEqual((opened["version"], opened["chat_id"], opened["workspace"]),
                         ("0.1.0", self.env["CODEX_THREAD_ID"], str(self.project)))
        self.assertTrue(opened["enabled"])
        self.assertFalse(any(self.installation.glob("**/console")))
        self.assertFalse(any(self.installation.glob("**/jobs")))
        other = self.call("status", env={**self.env, "CODEX_THREAD_ID": str(uuid4())})
        self.assertFalse(other["enabled"])
        inode = Path(opened["target"], "manage.py").stat().st_ino
        first.unlink()
        same = self.call("activate", "--sha256", original_digest)
        self.assertEqual(same["action"], "same")
        self.assertEqual(Path(opened["target"], "manage.py").stat().st_ino, inode)

        new_digest, archive = self.publish("0.1.1")
        self.assertEqual(self.call("check")["action"], "update")
        package = archive.read_bytes()
        archive.write_bytes(b"bad download")
        failed = self.call("activate", "--sha256", new_digest, ok=False)
        self.assertIn("保留先前版本 0.1.0", failed["error"])
        self.assertIn("SHA-256", failed["error"])
        previous = self.call("status")
        self.assertTrue(previous["enabled"])
        self.assertEqual(previous["version"], "0.1.0")
        self.assertEqual(len(list((self.installation / "runtimes").iterdir())), 1)

        archive.write_bytes(package)
        updated = self.call("activate", "--sha256", new_digest)
        self.assertEqual((updated["action"], updated["version"]), ("update", "0.1.1"))
        self.assertEqual(updated["chat_id"], opened["chat_id"])
        self.assertFalse(self.call("off")["enabled"])
        self.assertEqual(list(self.project.iterdir()), [self.project / "original"])
        self.assertEqual((self.project / "original").read_text(), "keep")


    def test_android_repair_command_is_bound_to_the_round_seen_in_chat(self):
        # Simulate a worker that exits immediately. Keep the real chat, locks and round checks.
        with (self.source / "server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n    pass\n")
        checksum, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", checksum)
        state = self.installation / "sample/state"
        run_id = str(uuid4())
        self.call("repair-android", "--expected-attempt", "2", ok=False)
        chat = state / "chats" / (self.env["CODEX_THREAD_ID"] + ".json")
        chat.write_text(json.dumps({**json.loads(chat.read_text()), "run_id": run_id}))
        job = state / "jobs" / run_id
        job.mkdir(parents=True)
        (job / "active.lock").touch()
        config = json.loads((state / "config.json").read_text())
        (job / "request.json").write_text(json.dumps({"config": config, "title": "Example", "files": []}))
        rejection = {"profile": "android", "status": "needs_changes",
                     "failure_kind": "review_changes_requested", "reason": "Check the boundary"}
        record = {"state": "finished", "run_id": run_id, "result": rejection}
        status = job / "status.json"
        status.write_text(json.dumps(record))
        self.assertEqual(self.call("status")["next_review_attempt"], 1)

        repair = {"attempt": 2, "started_at": "2026-01-02T00:00:00Z", "reason": rejection["reason"],
                  "change_id": "a"*64, "evidence_id": "b"*64}
        status.write_text(json.dumps({**record, "_review_repair": repair}))
        second = self.call("status")
        self.assertTrue(second["can_repair_android_review"])
        self.assertEqual(second["next_review_attempt"], 2)
        self.assertIn("按终审意见继续修复", second["reply"])
        self.assertEqual(self.call("repair-android")["android_review_repair"]["attempt"], 2)
        for invalid in ("0", "-1", "3"):
            self.call("repair-android", "--expected-attempt", invalid, ok=False)

        status.write_text(json.dumps({"run_id": run_id, "state": "failed", "_review_repair": repair}))
        self.assertIn("返工中断", self.call("status")["reply"])
        command = ("repair-android", "--expected-attempt", "2")
        third = self.call(*command)
        self.assertEqual(third["run_id"], run_id)
        self.assertEqual(third["android_review_repair"]["attempt"], 3)
        self.assertEqual(self.call(*command)["android_review_repair"], third["android_review_repair"])
        self.assertEqual(self.call("status")["next_review_attempt"], 3)

    def test_installed_skill_graph_retry_is_bound_to_chat_and_attempt(self):
        # Simulate an interrupted worker and use real status, lock and dispatch paths.
        with (self.source/"server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n    pass\n")
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256",digest)
        command = ("resume-graph","--expected-attempt","1")
        self.call(*command,ok=False)
        request = ("start","--request-id",str(uuid4()),"--title","配送规则","--graph-concurrency","1")
        first = self.call(*request)
        self.assertEqual(first["graph_concurrency"],1)
        self.assertEqual(self.call(*request)["run_id"], first["run_id"])
        self.assertEqual(self.call("status")["graph_attempt"],1)
        self.assertTrue(self.call("status")["can_resume_graph"])
        second = self.call(*command)
        self.assertEqual(second["run_id"], first["run_id"])
        self.assertEqual(second["graph_attempt"],2)
        self.assertEqual(self.call(*command)["graph_attempt"],2)
        self.call(*command,env={**self.env,"CODEX_THREAD_ID":str(uuid4())},ok=False)
        self.assertEqual(self.call("status")["graph_attempt"],2)

    def test_installed_skill_passes_workflow_to_the_bound_ordinary_job(self):
        (self.source/"workflow.py").write_text(
            "def run_ordinary_job(job, request, running, *, meter=None):\n"
            "    return {'status':'passed', 'workflow_seen':request['workflow']}\n")
        checksum, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", checksum)
        request = ("start", "--request-id", str(uuid4()), "--title", "修复配送提示错误")
        first = self.call(*request, "--workflow", "bugfix")
        self.assertEqual(first["workflow"], "bugfix")
        self.assertEqual(self.call("status")["workflow"], "bugfix")
        self.assertIn("已绑定其他输入", self.call(*request, ok=False)["error"])
        self.assertEqual(self.call(*request, "--workflow", "bugfix")["run_id"], first["run_id"])

    def test_preview_only_is_per_chat_and_survives_reactivation_and_update(self):
        # Inspect the actual submitted requests without starting a model or installing npm packages.
        with (self.source / "server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n    pass\n")
        digest, _ = self.publish("0.2.0")
        opened = self.call("activate", "--sha256", digest, "--preview-only")
        self.assertTrue(opened["preview_only"])
        self.assertIn("只读影响预览", opened["reply"])
        title = "取消场次的过期未核销票，线上改为「线上复核」，窗口改为「窗口复核」。"
        request = ("start", "--request-id", str(uuid4()), "--title", title)
        first = self.call(*request)
        self.assertEqual(first["workflow"], "impact-preview")
        saved = self.installation / "sample/state/jobs" / first["run_id"] / "request.json"
        self.assertEqual(json.loads(saved.read_text())["title"], title)
        self.call("off")
        self.assertIn("已关闭", self.call(*request, ok=False)["error"])
        self.assertTrue(self.call("activate", "--sha256", digest)["preview_only"])
        updated, _ = self.publish("0.2.1")
        self.assertTrue(self.call("activate", "--sha256", updated)["preview_only"])
        status = self.call("status")
        self.assertIn("只读影响预览", status["reply"])
        self.assertEqual(status["run_id"], first["run_id"])
        self.assertEqual(self.call(*request)["run_id"], first["run_id"])

        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.assertFalse(self.call("activate", "--sha256", updated, env=other)["preview_only"])
        self.assertEqual(self.call(*request, env=other)["workflow"], "feature")
        self.assertTrue(self.call("status")["preview_only"])
        restored = self.call("activate", "--sha256", updated, "--no-preview-only")
        self.assertFalse(restored["preview_only"])
        self.assertIn("恢复默认派单", restored["reply"])
        self.assertEqual(self.call("status")["workflow"], "impact-preview")
        self.assertIn("已绑定其他输入", self.call(*request, ok=False)["error"])
        self.assertEqual(self.call(*request, "--workflow", "impact-preview")["run_id"], first["run_id"])
        self.assertEqual(self.call("start", "--request-id", str(uuid4()), "--title", title)["workflow"], "feature")

    def test_one_time_preview_leaves_legacy_chat_default_intact(self):
        with (self.source / "server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n    pass\n")
        digest, _ = self.publish("0.2.0")
        opened = self.call("activate", "--sha256", digest)
        ref = self.installation / "chats" / (self.env["CODEX_THREAD_ID"] + ".json")
        legacy = json.dumps({"workspace": opened["workspace"]})
        ref.write_text(legacy)
        result = self.call("start", "--request-id", str(uuid4()), "--title", "只预览退票影响",
                           "--workflow", "impact-preview", "--file", "policy.md")
        self.assertEqual(result["workflow"], "impact-preview")
        req = self.installation / "sample/state/jobs" / result["run_id"] / "request.json"
        self.assertEqual(json.loads(req.read_text())["files"], ["policy.md"])
        self.assertFalse(self.call("status")["preview_only"])
        self.assertEqual(ref.read_text(), legacy)
        self.assertEqual(self.call("start", "--request-id", str(uuid4()), "--title", "开发")["workflow"], "feature")

    def test_preview_mode_rejects_conflicts_before_dispatch(self):
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", digest, "--preview-only")
        start = ("start", "--request-id", str(uuid4()), "--title", "退票规则")
        for args in ((*start, "--workflow", "feature"), (*start, "--workflow", "bugfix"),
                     (*start, "--workflow", "auto"),
                     (*start, "--graph-concurrency", "1"), ("resume-graph", "--expected-attempt", "1"),
                     ("repair-android",)):
            self.assertIn("只读", self.call(*args, ok=False)["error"])
        self.call("activate", "--sha256", digest, "--no-preview-only")
        self.call(*start, "--workflow", "auto", "--graph-concurrency", "1", ok=False)
        for args in (("--workflow", "feature"), ("--graph-concurrency", "1")):
            self.call(*start, "--workflow", "impact-preview", *args, ok=False)
        ref = self.installation / "chats" / (self.env["CODEX_THREAD_ID"] + ".json")
        ref.write_text(json.dumps({**json.loads(ref.read_text()), "preview_only": "false"}))
        self.assertIn("设置无效", self.call(*start, ok=False)["error"])
        self.assertFalse((self.installation / "sample/state/jobs").exists())

    def test_preview_only_answers_only_the_bound_preview_question(self):
        # Stub just the worker pause. The CLI and server still check the question and job identity.
        with (self.source / "server.py").open("a") as source:
            source.write("\ndef _launch_worker(job, active, initial):\n"
                         "    if '_answer' in initial:\n"
                         "        return\n"
                         "    pending = dict(status='needs_clarification', question_id='q1',\n"
                         "                   questions=['哪个渠道？'], clarification_checkpoint={'files':{}})\n"
                         "    save_json(job/'status.json', dict(initial, state='finished', result=pending))\n")
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", digest)
        self.call("start", "--request-id", str(uuid4()), "--title", "退票规则")
        self.call("activate", "--sha256", digest, "--preview-only")
        answer = ("answer", "--question-id", "q1", "--answer", "只改线上")
        self.assertIn("只读模式", self.call(*answer, ok=False)["error"])
        preview = self.call("start", "--request-id", str(uuid4()), "--title", "退票规则")
        self.call("answer", "--question-id", "other", "--answer", "只改线上", ok=False)
        resumed = self.call(*answer)
        self.assertEqual(resumed["run_id"], preview["run_id"])
        self.assertEqual(resumed["workflow"], "impact-preview")

    def test_preview_confirmation_uses_displayed_ids_without_changing_dispatch_mode(self):
        # Exercise the real installer, CLI and chat binding. Simulate only the job responses.
        with (self.source / "server.py").open("a") as source:
            source.write("""
def _launch_worker(job, active, initial):
    pass

def status(run_id):
    job = job_dir(run_id)
    if (job / 'confirmed').exists():
        return dict(run_id=run_id, state='finished', workflow='impact-preview',
                    impact_confirmation=dict(preview_id='a'*64), handoff=dict(reply='本单开发已完成'))
    handoff = dict(reply='建议更新一条断言', can_confirm_preview=True, preview_id='a'*64)
    return dict(run_id=run_id, state='finished', workflow=read_json(job / 'request.json').get('workflow', 'feature'),
                handoff=handoff)

def confirm_preview(run_id, preview_id):
    with (state_dir() / 'confirmations').open('a') as stream:
        stream.write(run_id + ' ' + preview_id + '\\n')
    if preview_id != 'a'*64:
        raise ValueError('预览已变化')
    marker = job_dir(run_id) / 'confirmed'
    if marker.exists():
        return status(run_id)
    marker.touch()
    return dict(run_id=run_id, state='running', workflow='impact-preview')
""")
        digest, _ = self.publish("0.2.0")
        self.call("activate", "--sha256", digest, "--preview-only")
        state = self.installation / "sample/state"
        calls = state / "confirmations"
        start = ("start", "--title", "退票规则", "--request-id")
        first = self.call(*start, str(uuid4()))
        shown = self.call("status")
        run_id, preview_id = shown["run_id"], shown["handoff"]["preview_id"]
        self.assertEqual(run_id, first["run_id"])
        for field in (run_id, preview_id, "确认按这份预览继续开发"):
            self.assertIn(field, shown["reply"])
        command = ("confirm-preview", "--run-id", run_id, "--preview-id", preview_id)
        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.call("activate", "--sha256", digest, env=other)
        self.assertIn("没有绑定工单", self.call(*command, env=other, ok=False)["error"])
        self.call("off")
        self.assertNotIn("确认按这份预览继续开发", self.call("status")["reply"])
        self.assertIn("已关闭", self.call(*command, ok=False)["error"])
        self.call("activate", "--sha256", digest)
        for bad in ((*command[:-1], preview_id[:-1]), (*command[:-1], "z"*64),
                    (*command, "--run-id", run_id), (*command, "--preview-id", preview_id)):
            self.call(*bad, ok=False)
        self.assertFalse(calls.exists())
        # A stale identifier must reach the verifier unchanged, even when status has a newer one.
        self.assertIn("预览已变化", self.call(*command[:-1], "b"*64, ok=False)["error"])
        accepted = self.call(*command)
        self.assertEqual((accepted["run_id"], accepted["state"]), (run_id, "running"))
        self.assertTrue(accepted["preview_only"])
        self.assertIn("本聊天新工单：只读影响预览", accepted["reply"])
        replay = self.call(*command)
        for response in (replay, self.call("status")):
            self.assertEqual(response["impact_confirmation"]["preview_id"], preview_id)
            self.assertIn("本单开发已完成", response["reply"])
            self.assertIn("本聊天新工单：只读影响预览", response["reply"])
            self.assertNotIn("确认按这份预览继续开发", response["reply"])
        self.assertEqual(self.call(*start, str(uuid4()))["workflow"], "impact-preview")
        self.assertIn("不一致", self.call(*command, ok=False)["error"])
        tokens = ("b"*64, preview_id, preview_id)
        self.assertEqual(calls.read_text().splitlines(), [run_id + " " + token for token in tokens])
        single = self.call(*start, str(uuid4()), "--workflow", "impact-preview", env=other)
        accepted = self.call("confirm-preview", "--run-id", single["run_id"], "--preview-id", preview_id, env=other)
        self.assertFalse(accepted["preview_only"])
        self.assertIn("本聊天新工单：默认派单", accepted["reply"])
        self.assertEqual(self.call(*start, str(uuid4()), env=other)["workflow"], "feature")

    def test_skill_retries_same_request_uuid_in_either_case(self):
        (self.source / "workflow.py").write_text(
            "import os\nfrom pathlib import Path\n"
            "def run_ordinary_job(job, request, running, *, meter=None):\n"
            "    with (Path(os.environ['POLYFLOW_STATE']) / 'worker-starts').open('a') as stream:\n"
            "        stream.write(str(os.getpid()) + '\\n')\n"
            "    return {'status': 'passed'}\n"
        )
        checksum, _ = self.publish("0.1.2")
        self.call("activate", "--sha256", checksum)
        state = self.installation / "sample/state"
        jobs = state / "jobs"
        title = "请把发货天数为整数 0 时的提示改成「今天发货」，其他输入沿用现有行为。"
        upper = "85671634-C2C1-479E-B580-E221D700EFA1"
        lower = "85671634-c2c1-479e-b580-e221d700efa1"

        self.assertFalse(jobs.exists())
        first = self.call("start", "--request-id", upper, "--title", title)
        runtime = next((self.installation / "runtimes").iterdir())
        subprocess.run([sys.executable, "-I", str(runtime / "manage.py"), "--state", str(state),
                        "status", first["run_id"], "--wait", "10"],
                       capture_output=True, check=True, timeout=15)
        request = jobs / first["run_id"] / "request.json"
        original = request.read_bytes()
        self.assertEqual(json.loads(original)["title"], title)
        self.assertEqual(len((state / "worker-starts").read_text().splitlines()), 1)

        retry = self.call("start", "--request-id", lower, "--title", title)
        self.assertEqual(retry["run_id"], first["run_id"])
        self.assertEqual(retry["state"], "finished")
        invalid = self.call("start", "--request-id", "not-a-uuid", "--title", title, ok=False)
        self.assertIn("请求 UUID 无效", invalid["error"])
        mismatch = self.call("start", "--request-id", lower, "--title", "另一条需求", ok=False)
        self.assertIn("已绑定其他输入", mismatch["error"])

        other = {**self.env, "CODEX_THREAD_ID": str(uuid4())}
        self.assertIsNone(self.call("status", env=other)["run_id"])
        self.call("start", "--request-id", lower, "--title", title, ok=False, env=other)
        self.assertEqual(self.call("status")["run_id"], first["run_id"])
        self.assertEqual([item.name for item in jobs.iterdir()], [first["run_id"]])
        self.assertEqual(request.read_bytes(), original)
        self.assertEqual(len((state / "worker-starts").read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
