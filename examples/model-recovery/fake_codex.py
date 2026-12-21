"""Local stdio fixture. Never uses a network or a real Codex profile."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

PROGRESS = os.environ.get("DEMO_PROGRESS") == "1"
SUPPLEMENT = '补测字符串 "0" 的原有异常行为。'


def respond(request, result):
    print(json.dumps(dict(id=request["id"], result=result)), flush=True)


def event(name, **values):
    print(json.dumps(dict(method=name, params=dict(threadId=thread, **values))), flush=True)


def response(role, docs):
    if role == "coordinator":
        if PROGRESS:
            requirement = "请把发货天数为整数 0 时的提示改成「今天发货」，其他输入沿用现有行为。"
            return dict(summary=requirement, terms=[], bindings=[], questions=[], acceptance=[
                dict(id="A", verification="test", verification_hint="整数零天与其他输入的兼容行为",
                     evidence=[dict(ref="chat", quote=requirement)])])
        if "clarifications" not in docs:
            return dict(summary="调整零天提示", terms=[], bindings=[], acceptance=[],
                        questions=["整数零天应显示什么？"])
        answer = docs["clarifications"][0]["answer"]
        if "proposed_contract" in docs:
            return dict(decisions=[dict(source_ref="answer-1", status="behavior",
                        reason="A 引用了答复并要求零天显示今天发货。", acceptance_ids=["A"],
                        superseded_by="", replacement_quote="")])
        return dict(summary=answer, terms=[], bindings=[], questions=[], acceptance=[
            dict(id="A", verification="test", verification_hint=answer,
                 evidence=[dict(ref="chat", quote="整数零天"), dict(ref="answer-1", quote=answer)])])
    if role == "developer":
        path = "src/dispatch/labels.py"
        body = docs["sources"][path].replace("    if days < 0:",
            '    if type(days) is int and days == 0:\n        return "今天发货"\n    if days < 0:')
        return dict(files=[dict(path=path, content=body)])
    if role == "tester":
        path = "tests/test_today.py"
        body = """import unittest
from dispatch.labels import shipping_label

class Today(unittest.TestCase):
    def test_today(self):
        self.assertEqual(shipping_label(0), "今天发货")
"""
        cases = [dict(source=path, method_name="Today.test_today", acceptance_ids=["A"])]
        if PROGRESS and docs.get("observable_test_requests") == [SUPPLEMENT]:
            body += """
    def test_string_zero(self):
        with self.assertRaises(TypeError):
            shipping_label("0")
"""
            cases.append(dict(source=path, method_name="Today.test_string_zero", acceptance_ids=["A"]))
        return dict(files=[dict(path=path, content=body)], cases=cases)
    assert role == "reviewer"
    approved = docs["test_evidence"]["gate"] and "今天发货" in docs["diff"]
    brief = []
    if PROGRESS:
        evidence = docs["test_evidence"]
        protected = all(any(c["method_name"] == "test_string_zero" and c["status"] == "passed"
                            for c in evidence[v]["cases"]) for v in ("baseline", "candidate"))
        if not protected:
            approved = False
            brief.append(SUPPLEMENT)
    reason = SUPPLEMENT if brief else "模拟评审按实测门槛和文案裁决。"
    return dict(approved=approved, standards_met=approved, read_more=[], test_brief=brief,
                reason=reason, checks=[dict(id="A", passed=approved, reason=reason)],
                change_id=docs["change_id"], evidence_id=docs["evidence_id"],
                maintenance_cost=dict(status="不适用", explanation="未新增入口。", code_evidence=[], observed=[], inferred=[]))


def handle_turn(req):
    params = req["params"]
    turn = str(uuid4())
    respond(req, dict(turn=dict(id=turn)))
    payload = json.loads(params["input"][0]["text"])
    role, docs = payload["role"], payload["documents"]
    stage = role
    if role == "coordinator":
        stage = "contract" if PROGRESS or "clarifications" in docs else "question"
        if "proposed_contract" in docs:
            stage = "decisions"
    log = Path(os.environ["DEMO_EVENTS"])
    count = sum(json.loads(line)["stage"] == stage for line in log.read_text().splitlines())
    # Keep a fingerprint of the business input, never the private role note.
    public = {k:v for k,v in docs.items() if k != "private_note"}
    digest = hashlib.sha256(json.dumps(public, sort_keys=True).encode()).hexdigest()
    with log.open("a") as out:
        print(json.dumps(dict(stage=stage, model=params["model"], thread=thread, parent=os.getppid(),
                              time_ns=time.monotonic_ns(), input_digest=digest)), file=out)
    if stage == ("contract" if PROGRESS else "decisions"):
        if count == 0:
            # Trigger the actual provider deadline. Polyflow terminates this fixture.
            time.sleep(12)
            return
        time.sleep(0.8)  # Make both in-flight retries observable by the Skill.
        if count == 1:
            error = dict(message="synthetic overload", codexErrorInfo="serverOverloaded", retryAfterSeconds=2)
            event("turn/completed", turn=dict(id=turn, status="failed", error=error))
            return
    value = response(role, docs)
    event("item/completed", turnId=turn, item=dict(type="agentMessage", text=json.dumps(value)))
    event("turn/completed", turn=dict(id=turn, status="completed"))


if __name__ == "__main__":
    if sys.argv[1:] == ["--version"]:
        print("demo 0.0.1")
        sys.exit(0)
    if sys.argv[1:] == ["login", "status"]:
        sys.exit(0)
    thread = str(uuid4())
    for line in sys.stdin:
        req = json.loads(line)
        method = req["method"]
        if method == "model/list":
            respond(req, dict(data=[dict(model="demo-main", isDefault=True), dict(model="demo-backup")]))
        elif method == "thread/start":
            respond(req, dict(model=req["params"]["model"], modelProvider="openai", instructionSources=[],
                              approvalPolicy="never", thread=dict(id=thread, ephemeral=True)))
        elif method == "mcpServerStatus/list":
            respond(req, dict(data=[]))
        elif method == "turn/start":
            # Each model turn uses a new ephemeral thread.
            handle_turn(req)
        elif "id" in req:
            respond(req, {})
