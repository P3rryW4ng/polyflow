"""Synthetic jobs only. No Gradle, role backend, or user state is required."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from android_discovery_checkpoint import freeze, load_frozen
from common import HERE, WorkflowError, canonical, git, read, save, sha
from coordinator_strategy import _checked_contract
from policy import load_policy
from project import inspect_project
from semantics import public_index


class DiscoveryCheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.job = root/"jobs"/"synthetic"
        self.out = self.job/"artifacts"
        self.repo = root/"sample"
        self.repo.mkdir()
        git(self.repo, "init", "--template=", "-q")
        (self.repo/"build.gradle").write_text('plugins { id "com.android.application" }')
        self.base = self.new_head("initial")
        config = {"workspace":str(self.repo)}
        title = "Show the item count."
        self.request = {"title":title, "files":[], "config":config}
        save(self.job/"request.json", self.request)
        project = inspect_project(self.repo, self.base)
        symbols = public_index(self.repo, self.base, project)
        save(self.out/"project.json", project)
        save(self.out/"public-symbols.json", symbols)
        save(self.out/"standards.json", {"user":(HERE/"standards.md").read_text(), "project":{},
                                        "machine_rules":load_policy(config)})
        questions = ["Which page?"]
        text = "The list page."
        answer = dict(question_id=sha(canonical([self.job.name, 0, questions])), questions=questions,
                      source_ref="answer-1", answer=text, answered_at="2026-01-02T03:04:05Z")
        save(self.out/"clarifications.json", [dict(answer=answer, contract_before_answer=dict(questions=questions))])
        docs = [dict(name=name, sha256=sha(body.encode()), segments=[dict(id=ref, text=body)], warnings=[])
                for name,ref,body in [("主窗口","chat",title),("用户答复 1","answer-1",text)]]
        save(self.out/"sources.json", docs)
        criterion = dict(id="A1", verification="test", verification_hint="Inspect list.",
                         evidence=[dict(ref="chat", quote=title), dict(ref="answer-1", quote=text)])
        decision = dict(source_ref="answer-1", reason="Scope", acceptance_ids=["A1"], status="behavior",
                        superseded_by="", replacement_quote="")
        self.contract = _checked_contract(dict(summary=title, acceptance=[criterion], terms=[], questions=[],
                                               bindings=[], decisions=[decision]), docs, symbols)
        save(self.out/"contract.json", self.contract)
        save(self.out/"android/task.json", dict(id="inner", base_commit=self.base, requirement=title,
                                               acceptance=[self.contract["acceptance"][0]["check"]]))
        model = self.out/"android/gradle-model.json"
        save(model, dict(base_commit=self.base, offline=True, model=dict(included_builds=[], projects=[
            dict(path=":sample", directory="sample", android=True, dependencies=[], sources={}, tests=["testDebugUnitTest"])])))
        trace = dict(method="offline-gradle", status="queried", artifact=model.name, sha256=sha(model.read_bytes()))
        shared = dict(status="blocked", failed_stage="discovery", base_commit=self.base, model_discovery=trace)
        workspace = sha(str(self.repo).encode())
        save(self.out/"android/report.json", dict(**shared, repository_id=workspace, run_id="inner"))
        self.report = dict(**shared, workspace_type="git", profile="android", workflow="feature", workspace_id=workspace,
                           android_report="android/report.json", clarifications=[answer],
                           coordinator_run=dict(contract_sha256=sha(canonical(self.contract))))
        save(self.out/"report.json", self.report)
        self.previous = dict(state="finished", result=self.report, run_id=self.job.name, _answer=answer,
                             _request_sha256=sha(canonical(self.request)), _meter={"example":"private metadata"})
        save(self.job/"status.json", self.previous)

    def new_head(self, text):
        (self.repo/"version").write_text(text)
        git(self.repo, "add", ".")
        git(self.repo, "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", text)
        return git(self.repo, "rev-parse", "HEAD").stdout.decode().strip()

    def start(self):
        checkpoint = freeze(self.job, self.request, self.previous)
        self.prior = self.job/"android-discovery"/checkpoint["checkpoint_id"]/"prior-status.json"
        save(self.prior, self.previous)
        save(self.job/"status.json", {"state":"running"})
        return checkpoint

    def test_preview_is_public_and_worker_reads_frozen_base_not_new_head_or_running_status(self):
        first = freeze(self.job, self.request, self.previous)
        self.assertFalse((self.job/"android-discovery").exists())
        new = self.new_head("other work")
        (self.repo/"version").write_text("local edits")
        checkpoint = self.start()
        self.assertEqual(first, checkpoint)
        self.assertEqual(set(first), {"base_commit","hashes","checkpoint_id","acceptance_count","clarification_count"})
        self.assertEqual((first["base_commit"],first["acceptance_count"],first["clarification_count"]), (self.base,1,1))
        for text in ("The list page.", "private metadata", str(self.repo)):
            self.assertNotIn(text.encode(), canonical(first))
        for name, digest in first["hashes"].items():
            self.assertEqual(digest, sha((self.out/name).read_bytes()))
        loaded = load_frozen(self.job, self.request, checkpoint)
        self.assertEqual(loaded["contract"], self.contract)
        self.assertEqual(loaded["clarifications"], [self.previous["_answer"]])
        self.assertEqual(loaded["model"]["projects"][0]["path"], ":sample")
        self.assertEqual(git(self.repo,"rev-parse","HEAD").stdout.decode().strip(), new)
        self.assertEqual((self.repo/"version").read_text(), "local edits")

    def test_reject_active_or_other_job_and_reconfigured_request(self):
        for changes in ({"state":"running"}, {"run_id":"unrelated"}, {"_request_sha256":"0"*64},
                        {"result":{**self.report,"failed_stage":"review"}}, {"_answer":{}}):
            with self.subTest(keys=list(changes)), self.assertRaises(WorkflowError):
                freeze(self.job, self.request, {**self.previous, **changes})
        changed = {**self.request,"config":{**self.request["config"],"roles":{}}}
        save(self.job/"request.json", changed)
        with self.assertRaises(WorkflowError):
            freeze(self.job, changed, self.previous)

    def test_reject_unbound_inputs_even_before_preview(self):
        changes = {"android/gradle-model.json":{"base_commit":"a"*40},
                   "android/report.json":{"failed_stage":"developer"},
                   "android/task.json":{"id":"different"},
                   "contract.json":{"questions":["Still waiting"]},
                   "standards.json":{"machine_rules":{}},
                   "public-symbols.json":[],
                   "sources.json":[],
                   "clarifications.json":[dict(answer=self.previous["_answer"], contract_before_answer=dict(questions=[]))]}
        for name, delta in changes.items():
            path = self.out/name
            original = read(path)
            save(path, {**original, **delta} if isinstance(delta,dict) else delta)
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                freeze(self.job, self.request, self.previous)
            save(path, original)

    def test_decisions_must_cover_actual_executable_acceptance_ids(self):
        self.contract["decisions"][0]["acceptance_ids"] = ["not-a-rule"]
        self.report["coordinator_run"]["contract_sha256"] = sha(canonical(self.contract))
        save(self.out/"contract.json", self.contract)
        save(self.out/"report.json", self.report)
        with self.assertRaises(WorkflowError):
            freeze(self.job, self.request, self.previous)

    def test_scope_must_be_ordinary_and_legacy_artifact_bindings_still_apply(self):
        self.report["artifact_sha256"] = {"standards.json":"a"*64}
        save(self.out/"report.json", self.report)
        with self.assertRaises(WorkflowError):
            freeze(self.job, self.request, self.previous)
        self.report.pop("artifact_sha256")
        save(self.out/"report.json", self.report)
        for name in ("android_maintenance", "graph_concurrency", "subtask_concurrency"):
            request = {**self.request, name:1}
            save(self.job/"request.json", request)
            previous = {**self.previous,"_request_sha256":sha(canonical(request))}
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                freeze(self.job, request, previous)

    def test_unanswered_history_cannot_be_inferred_from_extra_files(self):
        self.report.pop("clarifications")
        self.previous.pop("_answer")
        self.contract.pop("decisions")
        docs = read(self.out/"sources.json")[:1]
        self.contract["acceptance"][0]["evidence"] = self.contract["acceptance"][0]["evidence"][:1]
        contract = _checked_contract(self.contract, docs, read(self.out/"public-symbols.json"))
        self.report["coordinator_run"]["contract_sha256"] = sha(canonical(contract))
        task = read(self.out/"android/task.json")
        task["acceptance"] = [self.request["title"]]
        save(self.out/"android/task.json", task)
        save(self.out/"sources.json", docs)
        save(self.out/"contract.json", contract)
        save(self.out/"report.json", self.report)
        with self.assertRaises(WorkflowError):
            freeze(self.job, self.request, self.previous)
        (self.out/"clarifications.json").rename(self.job/"unused-history.json")
        checkpoint = self.start()
        self.assertEqual(checkpoint["clarification_count"], 0)
        self.assertEqual(load_frozen(self.job, self.request, checkpoint)["clarifications"], [])

    def test_worker_checks_all_digests_request_and_original_status(self):
        checkpoint = self.start()
        for name in checkpoint["hashes"]:
            path = self.out/name
            data = path.read_bytes()
            path.write_bytes(data + b" ")
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                load_frozen(self.job, self.request, checkpoint)
            path.write_bytes(data)
        changed = {**self.request, "extra":"different"}
        save(self.job/"request.json", changed)
        with self.assertRaises(WorkflowError):
            load_frozen(self.job, changed, checkpoint)
        save(self.job/"request.json", self.request)
        save(self.prior, {**self.previous, "_meter":{}})
        with self.assertRaises(WorkflowError):
            load_frozen(self.job, self.request, checkpoint)
        with self.assertRaises(WorkflowError):
            load_frozen(self.job, self.request, {**checkpoint,"checkpoint_id":"../outside"})

    def test_no_follow_on_artifacts_even_if_identical(self):
        original = self.out/"contract.json"
        other = self.job/"other.json"
        original.rename(other)
        original.symlink_to(other)
        with self.assertRaises(WorkflowError):
            freeze(self.job, self.request, self.previous)
