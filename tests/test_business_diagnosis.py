"""The tester and the observations must agree before a code change is authorized."""
from pathlib import Path
import tempfile
import unittest

from common import save
import business_diagnosis as diagnosis
import copy_repair


def observations(*, expected="legacy", first="new", repeat="new", old="legacy",
                 neutral="new", reference="legacy"):
    call = dict(file="src/item.ts", function="show", args=[None, True], expected=expected)
    values = [first, repeat, old, neutral, reference]
    names = ["original_error"] + [r[0] for r in diagnosis.EXPERIMENTS]
    rows = {}
    for i, name in enumerate(names):
        original = i in (2, 4)
        rows[name] = dict(case=call, cwd=str(i), spec="spec/a.spec.ts", spec_sha256="probe",
                          command=["vitest"], neutral=i>=3, lock_sha256="lock",
                          snapshot_sha256=str(original), source_sha256=str(original),
                          config_sha256=str(i>=3), actual=values[i],
                          status="passed" if values[i]==expected else "failed")
    return rows


class BusinessDiagnosisTests(unittest.TestCase):
    def test_source_expectation_and_configuration_are_independent(self):
        self.assertEqual(diagnosis.classify(observations()), "code")
        self.assertEqual(diagnosis.classify(observations(
            expected="wrong", first="legacy", repeat="legacy", neutral="legacy")), "test")
        self.assertEqual(diagnosis.classify(observations(neutral="legacy")), "environment")

    def test_nonrepeatable_and_mixed_failures_are_not_attributed(self):
        for change in (dict(repeat="legacy"), dict(repeat="third"), dict(first="legacy"),
                       dict(expected="wrong"), dict(neutral="third"), dict(old="third"),
                       dict(old="other",neutral="legacy")):
            with self.subTest(change=change):
                self.assertEqual(diagnosis.classify(observations(**change)), "uncertain")

    def test_modified_experiment_cannot_attribute_a_failure(self):
        for key in ("case","command","lock_sha256","spec","spec_sha256","cwd","source_sha256","config_sha256",
                    "snapshot_sha256","neutral","status"):
            rows = observations()
            rows["control"][key] = {"cwd":"0", "neutral":True}.get(key, "bad")
            self.assertEqual(diagnosis.classify(rows), "uncertain", key)

    def test_decision_requires_explicit_consistent_contract_and_corroboration(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp).resolve()
            source = "渠道为 null 时仍显示「legacy」。"
            save(job/"confirmed/artifacts/contract.json", dict(acceptance=[
                dict(evidence=[dict(ref="chat", quote=source)])]))
            save(job/"artifacts/impact-preview.json", dict(parameters=["channel","flag"],
                changes=[dict(core_args=[value, True]) for value in ("left","right")],
                layers=[dict(file="src/item.ts", function="show")]))
            def freeze(text):
                save(job/"confirmed/artifacts/sources.json", [dict(segments=[dict(id="chat", text=text)])])
            freeze(source)
            decision = dict(classification="code", reason="missing fallback", code="business",
                            file="src/item.ts", expected="legacy", quote=source)
            self.assertTrue(diagnosis.confirmed(job, decision, observations()))
            for changes in (dict(expected="wrong"),dict(quote="legacy"),dict(file="x.ts"),
                            dict(classification="environment"),dict(reason=" ")):
                self.assertFalse(diagnosis.confirmed(job, dict(decision,**changes), observations()))
            self.assertFalse(diagnosis.confirmed(job, decision, observations(neutral="legacy")))
            for title in ("其他规则不变", source+"旧渠道 null 显示「new」。"):
                freeze(title)
                self.assertFalse(diagnosis.confirmed(job, decision, observations()))
            for text in ("渠道为 null 时由「legacy」改为「new」。", "渠道为 null 时不再沿用「legacy」。",
                         "flag 为 null 时仍显示「legacy」。", "渠道为 null 仍显示「legacy」或「new」。"):
                freeze(text)
                save(job/"confirmed/artifacts/contract.json", dict(acceptance=[
                    dict(evidence=[dict(ref="chat", quote=text)])]))
                self.assertFalse(diagnosis.confirmed(job, dict(decision,quote=text), observations()))

    def test_copy_diagnosis_uses_the_same_frozen_attachment_segment(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp).resolve()
            folder = job/"confirmed/artifacts"
            rule = "渠道为 null 时仍显示「legacy」。"
            ref = "0123456789ab#L3"
            save(job/"artifacts/impact-preview.json", dict(parameters=["channel","flag"],
                changes=[dict(core_args=[value, True]) for value in ("left","right")],
                layers=[dict(file="src/item.ts", function="show")]))
            save(folder/"contract.json", dict(acceptance=[dict(evidence=[dict(ref=ref, quote=rule)])]))
            decision = dict(classification="code", reason="missing fallback", code="business",
                            file="src/item.ts", expected="legacy", quote=rule)
            for actual in (ref, "chat", "0123456789ab#L2"):
                save(folder/"sources.json", [dict(segments=[dict(id=actual, text="其他条件不变。\n" + rule)])])
                self.assertEqual(diagnosis.confirmed(job, decision, observations()), actual == ref)

    def test_case_must_be_callable_and_only_omit_the_shared_discriminant(self):
        case = observations()["original_error"]["case"]
        preview = dict(parameters=["channel","flag"], layers=[dict(file="src/item.ts", function="show")],
                       changes=[dict(core_args=[value, True]) for value in ("left","right")])
        self.assertTrue(diagnosis.matches_preview(case,preview))
        self.assertFalse(diagnosis.matches_preview(dict(case,function="typo"),preview))
        for args in ([None], [None, 1], [None,"false"], [None,False], ["left",None], [None,None]):
            self.assertFalse(diagnosis.matches_preview(dict(case,args=args),preview), args)

    def test_requires_complete_green_base_checks_and_no_previous_diagnosis(self):
        record = dict(result=dict(changed_sources=["src/item.ts"], change_id="c", evidence_id="e"))
        business = observations()["original_error"]
        summary = dict(attempt=1, vitest_status="passed", typecheck=dict(status="passed"), business=business)
        response = dict(status="regression_failed", approval_id="x", regression=summary)
        self.assertEqual(copy_repair.checkpoint(record, response)["code"], "business")
        for changes in (dict(typecheck=dict(status="failed")),dict(attempt=2),
                        dict(vitest_status="failed"),dict(business=dict(business,status="passed"))):
            self.assertIsNone(copy_repair.checkpoint(record,dict(response, regression=dict(summary,**changes))))
        for key in ("copy_repair","copy_diagnosis"):
            self.assertIsNone(copy_repair.checkpoint(dict(record, **{key:True}), response))
