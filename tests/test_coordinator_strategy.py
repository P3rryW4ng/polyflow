"""Coordinator implementations share one downstream contract but run different role turns."""
from copy import deepcopy
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from common import HERE, ROLES, WorkflowError, canonical, read, sha
from coordinator_strategy import configured_strategy, contract_schema, describe_strategy, prepare_contract
from rooms import Rooms
from workflow import run_job, sources_for


class CoordinatorStrategyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "project"
        shutil.copytree(HERE / "sample-project", self.repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        self.roles = {r: {"backend": "codex", "model": "unit-model"} for r in ROLES}
        self.rooms = Rooms(self.repo, self.roles)
        self.docs = [{"name": "主窗口", "segments": [{"id": "chat", "text": "新增收藏入口，放在末尾。"}]},
                     {"name": "design.md", "segments": [{"id": "design#1", "text": "收藏入口放在第二位。"}]}]
        self.standards = {"user": "保留现有行为。", "project": {}}
        self.plan = {"kind": "python", "profile": "python-unittest", "modules": ["dispatch"], "evidence": ["pyproject.toml"]}
        self.extraction = {"requirements": [
            {"statement": "增加入口，在末尾。", "evidence": [{"ref": "chat", "quote": "放在末尾"}]},
            {"statement": "设计稿写第二位。", "evidence": [{"ref": "design#1", "quote": "放在第二位"}]}]}
        self.final = {"summary": "增加收藏入口。", "terms": [], "bindings": [],
                      "acceptance": [{"id": "A1", "verification_hint": "首页可打开收藏入口。", "verification": "test",
                                      "evidence": [{"ref": "chat", "quote": "新增收藏入口"}]}],
                      "questions": ["收藏放在末尾 [chat] 还是放在第二位 [design#1]？"]}

    def expected_contract(self):
        contract = deepcopy(self.final)
        row = contract["acceptance"][0]
        row.update(refs=["chat"], check="新增收藏入口")
        row["evidence"][0]["document"] = "主窗口"
        return contract

    def prepare(self, answers, **options):
        sent = []
        trace = {}
        def model(backend, selected, role, docs, schema):
            sent.append((deepcopy(docs), deepcopy(schema)))
            self.assertEqual((backend, selected, role), ("codex", self.roles["coordinator"]["model"], "coordinator"))
            self.assertEqual(docs["private_note"], self.rooms.read_note("coordinator", "coordinator"))
            self.rooms.check(docs, allow="coordinator")
            return deepcopy(answers[len(sent)-1]), {"role": role, "model": selected, "thread_id": str(len(sent))}
        with patch("providers.call_role", side_effect=model):
            result = prepare_contract(self.rooms, self.docs, self.standards, self.plan, [], trace=trace, **options)
        return result, trace, sent

    def test_default_and_explicit_classic_have_the_same_payload_schema_and_one_turn(self):
        default, log, sent = self.prepare([self.final])
        explicit, log2, sent2 = self.prepare([self.final], strategy="classic-v1")
        self.assertEqual(default, explicit)
        self.assertEqual(sent, sent2)
        self.assertEqual(set(sent[0][0]), {"role_contract", "requirement_sources", "standards", "project", "private_note"})
        self.assertEqual(sent[0][1], contract_schema(self.docs, []))
        self.assertEqual(configured_strategy({}), log["strategy"])
        self.assertEqual((log["version"], [r["name"] for r in log["stages"]]), (1, ["contract"]))
        self.assertEqual(log["contract_sha256"], log2["contract_sha256"])

    def test_extract_and_check_use_original_sources_and_only_the_coordinator_room(self):
        result, trace, sent = self.prepare([self.extraction, self.final], strategy="extract-check-v1")
        self.assertEqual([r["name"] for r in trace["stages"]], ["extract", "check_conflicts"])
        self.assertEqual([r["model_call_index"] for r in trace["stages"]], [0, 1])
        self.assertEqual([self.rooms.calls[r["model_call_index"]]["receipt"]["thread_id"] for r in trace["stages"]], ["1", "2"])
        self.assertEqual([r["output_sha256"] for r in trace["stages"]], [sha(canonical(self.extraction)), sha(canonical(self.final))])
        self.assertEqual([p["requirement_sources"] for p, _ in sent], [self.docs, self.docs])
        self.assertNotIn("extracted_requirements", sent[0][0])
        self.assertEqual(sent[1][0]["extracted_requirements"], self.extraction)
        self.assertNotIn("private_note", sent[1][0]["extracted_requirements"])
        self.assertEqual(sent[1][1], contract_schema(self.docs, []))
        self.assertEqual(result, self.expected_contract())
        self.assertEqual(trace["contract_sha256"], sha(canonical(result)))

    def test_bad_extraction_and_lost_final_reference_retry_only_the_affected_stage(self):
        invented = deepcopy(self.extraction)
        invented["requirements"][0]["evidence"][0]["quote"] = "需按日期排序"
        incomplete = {**self.final, "questions": ["位置需要确认。"]}
        _, trace, calls = self.prepare([invented, self.extraction, incomplete, self.final], strategy="extract-check-v1")
        self.assertEqual([(r["name"], r["attempt"], r["status"]) for r in trace["stages"]], [
            ("extract", 1, "invalid"), ("extract", 2, "accepted"), ("check_conflicts", 1, "invalid"), ("check_conflicts", 2, "accepted")])
        self.assertIn("连续原文", calls[1][0]["format_feedback"])
        self.assertIn("design#1", calls[3][0]["format_feedback"])
        self.assertNotIn("format_feedback", calls[2][0])

    def test_project_rule_cannot_be_cited_as_a_request_or_added_to_the_authorized_check(self):
        self.docs = [{"name": "主窗口", "segments": [{"id": "chat", "text": "首页只展示收藏数量。"}]}]
        project_rule = "收藏 Tab 负责展示收藏列表。"
        self.standards["project"]["QUALITY.md"] = project_rule
        draft = deepcopy(self.final)
        draft["questions"] = []
        row = draft["acceptance"][0]
        row["evidence"] = [{"ref": "chat", "quote": "首页只展示收藏数量。"}]
        row["verification_hint"] = "打开首页核对收藏数量。"
        forged = deepcopy(draft)
        forged["acceptance"][0]["evidence"][0]["quote"] = project_rule
        result, audit, calls = self.prepare([forged, draft])
        self.assertEqual([stage["status"] for stage in audit["stages"]], ["invalid", "accepted"])
        self.assertEqual(audit["stages"][0]["issue"], "invalid_source_ref")
        self.assertIn("连续原文", calls[1][0]["format_feedback"])
        self.assertNotIn(project_rule, calls[1][0]["format_feedback"])
        self.assertEqual(result["acceptance"][0]["check"], "首页只展示收藏数量。")
        properties = calls[0][1]["properties"]["acceptance"]["items"]["properties"]
        self.assertNotIn("check", properties)
        self.assertNotIn("refs", properties)

    def test_explicit_delegation_and_multiple_source_clauses_preserve_scope_and_provenance(self):
        self.docs = [{"name": "主窗口", "segments": [{"id": "chat", "text": "请实现规范中的 FAV-01，但不要加 Tab。"}]},
                     {"name": "验收表.xlsx", "segments": [{"id": "xlsx#C1", "text": "FAV-01：显示收藏数量。"}]}]
        draft = deepcopy(self.final)
        draft["questions"] = []
        row = draft["acceptance"][0]
        evidence = [{"ref": "chat", "quote": "请实现规范中的 FAV-01，但不要加 Tab。"},
                    {"ref": "xlsx#C1", "quote": "FAV-01：显示收藏数量。"}]
        row["evidence"] = evidence
        row["verification_hint"] = "检查现有页面显示数量，Tab 数量保持原值。"
        contract, _, _ = self.prepare([draft])
        accepted = contract["acceptance"][0]
        self.assertEqual(accepted["check"], "请实现规范中的 FAV-01，但不要加 Tab。\nFAV-01：显示收藏数量。")
        self.assertEqual(accepted["refs"], ["chat", "xlsx#C1"])
        self.assertEqual(accepted["evidence"], [dict(evidence[0], document="主窗口"), dict(evidence[1], document="验收表.xlsx")])
        self.assertEqual(accepted["verification_hint"], row["verification_hint"])

    def test_both_strategies_check_partial_acceptance_sources_before_clarification(self):
        partial = deepcopy(self.final)
        partial["acceptance"][0]["evidence"][0]["ref"] = "unknown"
        with self.assertRaisesRegex(WorkflowError, "原文片段"):
            self.prepare([partial, partial])
        with self.assertRaisesRegex(WorkflowError, "原文片段"):
            self.prepare([self.extraction, partial, partial], strategy="extract-check-v1")
        with self.assertRaisesRegex(WorkflowError, "未知协调者实现"):
            self.prepare([], strategy="unknown")
        self.assertEqual(describe_strategy("extract-check-v1")["stages"], ["extract", "check_conflicts"])

    def test_single_source_contract_requires_a_nonempty_ref_on_every_returned_row(self):
        self.docs = self.docs[:1]
        final = deepcopy(self.final)
        final["questions"] = []
        invalid = deepcopy(final)
        invalid["acceptance"][0]["evidence"] = []
        result, trace, sent = self.prepare([{"requirements": self.extraction["requirements"][:1]}, invalid, final],
                                           strategy="extract-check-v1")
        self.assertEqual(result, {**self.expected_contract(), "questions": []})
        evidence = sent[1][1]["properties"]["acceptance"]["items"]["properties"]["evidence"]
        self.assertEqual((evidence["minItems"], evidence["items"]["properties"]["ref"]["enum"]), (1, ["chat"]))
        for field in ("terms", "bindings"):
            refs = sent[1][1]["properties"][field]["items"]["properties"]["refs"]
            self.assertEqual((refs["minItems"], refs["items"]["enum"]), (1, ["chat"]))
        self.assertEqual(trace["stages"][1]["issue"], "invalid_source_ref")
        feedback = sent[2][0]["format_feedback"]
        self.assertIn("acceptance[0].evidence", feedback)
        self.assertIn("非空", feedback)
        self.assertIn("chat", feedback)
        self.roles["coordinator"]["model"] = "ft:custom"
        _, _, calls = self.prepare([invalid, final])
        schema = calls[0][1]
        self.assertNotIn("minItems", schema["properties"]["acceptance"]["items"]["properties"]["evidence"])
        self.assertIn("acceptance[0].evidence", calls[1][0]["format_feedback"])

    def test_large_source_errors_name_the_row_with_bounded_public_examples(self):
        self.docs = [{"name":"主窗口", "segments":[{"id":f"segment-{n:03}", "text":"收藏"} for n in range(130)]}]
        invalid = deepcopy(self.final)
        invalid["questions"] = []
        invalid["acceptance"][0]["evidence"][0]["ref"] = "secret reply that must not be echoed"
        final = deepcopy(invalid)
        final["acceptance"][0]["evidence"] = [{"ref": "segment-129", "quote": "收藏"}]
        result, trace, sent = self.prepare([invalid, final])
        self.assertEqual(result["acceptance"][0]["refs"], ["segment-129"])
        evidence = sent[0][1]["properties"]["acceptance"]["items"]["properties"]["evidence"]
        self.assertEqual((evidence["minItems"], evidence["items"]["properties"]["ref"]), (1, {"type": "string"}))
        feedback = sent[1][0]["format_feedback"]
        self.assertIn("acceptance[0].evidence", feedback)
        self.assertIn("第 1 项", feedback)
        self.assertIn("segment-000", feedback)
        self.assertNotIn("secret reply", feedback)
        self.assertLess(len(feedback), 400)
        self.assertEqual(trace["stages"][0]["issue"], "invalid_source_ref")

    def test_no_source_never_dispatches_an_unsatisfiable_schema(self):
        self.docs = [{"name":"主窗口", "segments":[]}]
        with patch("providers.call_role") as model, self.assertRaisesRegex(WorkflowError, "原文片段"):
            prepare_contract(self.rooms, self.docs, self.standards, self.plan, [], strategy="extract-check-v1")
        model.assert_not_called()

    def test_conflicting_main_window_and_attachment_both_must_reach_second_stage(self):
        for keep, missing in ((1, "主窗口"), (0, "design.md")):
            with self.subTest(omitted=missing):
                partial = {"requirements": [self.extraction["requirements"][keep]]}
                _, trace, calls = self.prepare([partial, self.extraction, self.final], strategy="extract-check-v1")
                self.assertEqual([(r["name"], r["status"]) for r in trace["stages"]],
                                 [("extract", "invalid"), ("extract", "accepted"), ("check_conflicts", "accepted")])
                self.assertIn(missing, calls[1][0]["format_feedback"])
                self.assertEqual(calls[2][0]["extracted_requirements"], self.extraction)

    def test_attachment_only_intake_does_not_require_a_synthetic_chat_reference(self):
        (self.root / "design.md").write_text("收藏入口放在第二位。")
        self.docs = sources_for({"workspace": str(self.repo), "input_root": str(self.root)}, "  ", ["design.md"])
        self.assertEqual([d["name"] for d in self.docs], ["design.md"])
        segment, = self.docs[0]["segments"]
        extracted = {"requirements": [{"statement": segment["text"], "evidence": [{"ref": segment["id"], "quote": segment["text"]}]}]}
        final = deepcopy(self.final)
        final["questions"] = []
        final["acceptance"][0]["evidence"] = [{"ref": segment["id"], "quote": segment["text"]}]
        result = self.prepare([extracted, final], strategy="extract-check-v1")[0]["acceptance"][0]
        self.assertEqual(result["refs"], [segment["id"]])
        self.assertEqual(result["evidence"], [{"ref": segment["id"], "quote": segment["text"], "document": "design.md"}])

    def test_markdown_intake_preserves_chapters_paths_and_original_paragraphs(self):
        path = self.root / "design.markdown"
        path.write_bytes(("# 报表\r\n\r\n## 导出 ##\r\n保留表头。\r\n保留列顺序。\r\n\r\n"
                          "### 文件为空时\r\n跳过。\r\n```md\r\n## 示例标题\r\n```\r\n仍在空文件一节。\r\n"
                          "## 打印\r\n默认横向。\r\n# 审计\r\n保存日期。\r\n").encode())
        config = {"workspace": str(self.repo), "input_root": str(self.root), "coordinator_strategy": "markdown-sections-v1"}
        segments = sources_for(config, "", [path.name])[0]["segments"]
        by_line = {s["start_line"]: s for s in segments}
        self.assertEqual(by_line[4]["text"], "保留表头。\r\n保留列顺序。")
        self.assertEqual((by_line[4]["end_line"], by_line[4]["chapter_line"], by_line[4]["heading_path"]), (5, 3, ["报表", "导出"]))
        self.assertEqual(by_line[9]["text"], "```md\r\n## 示例标题\r\n```")
        self.assertEqual(by_line[12]["heading_path"], ["报表", "导出", "文件为空时"])
        self.assertEqual((by_line[14]["chapter_line"], by_line[14]["heading_path"]), (13, ["报表", "打印"]))
        self.assertEqual((by_line[16]["chapter_line"], by_line[16]["heading_path"]), (None, ["审计"]))
        config["coordinator_strategy"] = "classic-v1"
        original = sources_for(config, "", [path.name])[0]["segments"]
        self.assertEqual(set(original[0]), {"id", "text"})
        self.assertIn("保留列顺序。", [s["text"] for s in original])

    def test_markdown_job_checks_citation_paths_on_acceptance_and_clarification(self):
        path = self.root / "design.md"
        path.write_text("# 报表\n## 导出\n支持导出。\n保留表头。\n## 通用约束\n为空时跳过。\n")
        config = {"workspace": str(self.repo), "input_root": str(self.root), "roles": self.roles,
                  "coordinator_strategy": "markdown-sections-v1"}
        sources = sources_for(config, "", [path.name])[0]["segments"]
        first, second = sources[2], sources[4]
        certain = {"ref": first["id"], "quote": "保留表头。", "heading_path": first["heading_path"]}
        uncertain = {"ref": second["id"], "quote": second["text"], "heading_path": second["heading_path"]}
        answer = {"summary": "报表导出", "terms": [], "bindings": [],
                  "acceptance": [{"id": "AC-1", "evidence": [certain], "verification": "test",
                                  "verification_hint": "检查报表导出结果包含表头。"}],
                  "questions": [{"question": "为空时应跳过整份报表还是单个空工作表？", "evidence": [uncertain]}]}
        cases = [
            ("acceptance", "heading_path", second["heading_path"], "完整标题路径"),
            ("questions", "heading_path", first["heading_path"], "完整标题路径"),
            ("questions", "quote", certain["quote"], "连续原文"),
        ]
        for index, (field, key, wrong_value, error) in enumerate(cases):
            with self.subTest(field=field, key=key):
                invalid = deepcopy(answer)
                invalid[field][0]["evidence"][0][key] = wrong_value
                out = self.root / f"job-{index}"
                sent = []

                def model(backend, selected, role, docs, schema):
                    self.assertEqual(role, "coordinator")
                    sent.append(docs)
                    self.assertEqual(schema["properties"]["questions"]["items"]["type"], "object")
                    return deepcopy(invalid if len(sent) == 1 else answer), {"model": selected}

                with patch("providers.call_role", side_effect=model):
                    report = run_job(config, "", [path.name], out)
                self.assertEqual(report["status"], "needs_clarification", report)
                self.assertIn(f"{field}[0].evidence", sent[1]["format_feedback"])
                self.assertIn(error, sent[1]["format_feedback"])
                contract = read(out / "contract.json")
                self.assertEqual(contract["acceptance"][0]["evidence"], [dict(certain, document=path.name, start_line=4, end_line=4)])
                self.assertEqual(contract["questions"], [f"{answer['questions'][0]['question']}（「为空时跳过。」[{second['id']}]）"])
                self.assertEqual(report["questions"], contract["questions"])
                self.assertEqual([call["role"] for call in report["model_calls"]], ["coordinator", "coordinator"])
                self.assertFalse((out / "change.patch").exists())

    def test_markdown_strategy_keeps_the_classic_schema_without_markdown(self):
        classic, _, sent = self.prepare([self.final])
        result, _, sent_markdown = self.prepare([self.final], strategy="markdown-sections-v1")
        self.assertEqual((result, sent_markdown), (classic, sent))

    def test_normal_job_records_selected_strategy_and_stops_before_development_on_conflict(self):
        config = {"workspace": str(self.repo), "input_root": str(self.repo), "roles": self.roles,
                  "coordinator_strategy": "extract-check-v1"}
        def model(backend, selected, role, docs, schema):
            self.assertEqual(role, "coordinator")
            return deepcopy(self.extraction if "requirements" in schema["properties"] else self.final), {"model": selected}
        out = self.root / "job"
        with patch("providers.call_role", side_effect=model):
            result = run_job(config, "", [], out, source_docs=self.docs)
        self.assertEqual(result["status"], "needs_clarification", result)
        self.assertEqual(read(out / "contract.json"), self.expected_contract())
        self.assertEqual(result["questions"], self.final["questions"])
        self.assertEqual(result["coordinator_run"]["contract_sha256"], sha(canonical(self.expected_contract())))
        self.assertEqual([c["role"] for c in result["model_calls"]], ["coordinator", "coordinator"])
        self.assertFalse((out / "change.patch").exists())

    def test_clean_two_stage_contract_reaches_existing_development_test_and_review(self):
        import test_workflow_rules as fixture
        flow = fixture.RulesTests()
        flow.setUp()
        self.addCleanup(flow.doCleanups)
        flow.config["coordinator_strategy"] = "extract-check-v1"
        def extract_then_contract(role, docs, result):
            if role == "coordinator" and "extracted_requirements" not in docs:
                segment = docs["requirement_sources"][0]["segments"][0]
                return {"requirements": [{"statement": segment["text"],
                                          "evidence": [{"ref": segment["id"], "quote": segment["text"]}]}]}
            if role != "coordinator":
                self.assertNotIn("extracted_requirements", docs)
                self.assertNotIn("requirements", docs["contract"])
            return result
        flow.run_product(extract_then_contract)
        report = read(flow.out / "report.json")
        self.assertEqual(report["status"], "passed")
        self.assertEqual([c["role"] for c in report["model_calls"]],
                         ["coordinator", "coordinator", "developer", "tester", "reviewer"])
        self.assertEqual(report["coordinator_run"]["contract_sha256"], sha(canonical(read(flow.out / "contract.json"))))

    def test_other_roles_private_text_cannot_flow_through_extraction_to_conflict_checker(self):
        leaked = deepcopy(self.extraction)
        private = self.rooms.read_note("tester", "tester")["text"]
        leaked["requirements"][0]["statement"] = private
        trace = {}
        with patch("providers.call_role", return_value=(leaked, {})) as model:
            with self.assertRaisesRegex(WorkflowError, "私有"):
                prepare_contract(self.rooms, self.docs, self.standards, self.plan, [], strategy="extract-check-v1", trace=trace)
        self.assertEqual(model.call_count, 1)
        self.assertNotIn(private, str(trace))
        self.assertEqual(trace["stages"][0]["status"], "failed")
        self.assertNotIn("contract_sha256", trace)
