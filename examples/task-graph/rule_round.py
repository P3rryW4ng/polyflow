"""One explicit partial revision of a verified gallery answer, under the original job lock."""
import rule_trial as trial
import rule_mixed as mixed
from common import STR, array, obj, read, save, sha, snapshot_digest, text_files
from history_update import replace_lines
from history_verify import unique_calls
from rule_contract import (COMMON, IMPLEMENTATION, TESTER, choice, edits_for, effect, indexed,
                           require, resolve)
from rule_delta import ANSWER, MASK, PARTIAL, extent, ready, subset
from rule_gap import AUDIT, COVERAGE, additions, prove_gap
from rule_resume import checkpoint, continue_job, role_call
from rule_verify import verify_delivery
from schedule_resolve import accept
from schedule_trial import digest

SECOND = "answer-2"
QUESTION = obj(dict(question=STR, refs=array(STR), reason=STR))
PLAN = obj(dict(state=choice("replace", "conflict", "unclear"), reason=STR,
                scope=array(array(STR)), supersedes=array(STR), expected=STR))
ASK = """你在核对修订意向。根据原需求及已确认答复，找出相互牵连的原段落和旧答复。
refs 只列出须被局部替代的来源 id。向用户提出一个具体问题，问清缺失条件、文案和替代范围。
不要自行决定新规则或填写预期表。"""
ASSESS = """用户正在修订已确认的决定。判断新答复是否明确授权局部替代旧答复和相关原文。
仅在有明确替代授权、范围清晰、符合修订意向且其余规则保留时填 replace。否则填 conflict 或 unclear。
supersedes 只填被局部替代的旧来源 id。scope 按新答复的完整适用条件填写，不能裁剪到允许的范围。
expected 填不含引号的新文案。只判断本轮变化，不重列其他预期。""" + MASK
RECHECK = COMMON + """
按第二次答复归纳这次替代条件的规则，ref 填 answer-2。只处理 inputs 和 cases 中给出的本轮局部范围。
根据原话独立判断完整适用条件 when，不能扩展到别的输入。每条规则给独立 id。
逐条填写 decisions，case 填原编号，rule 填对应规则 id，精确预期改变时选 update。""" + MASK


def opening(root, data, base, previous, pending, first, notice, *, replay):
    common = dict(requirement=data["payload"]["requirement"], signature=data["payload"]["signature"],
                  previous_answer=first, revision_request=notice)
    reply = role_call(root, data, base/"opening", "coordinator",
                      dict(common, role_contract=ASK), QUESTION, replay=replay)
    require(reply["question"].strip() and reply["reason"].strip() and
            sorted(reply["refs"]) == sorted([pending["ref"], ANSWER]),
            "修订问题未同时核对原问题出处和第一次答复。")
    asked = dict(state="needs_clarification", round=2, parent=digest(previous),
                 request=notice, question=reply["question"], judgment=digest(reply))
    asked["question_id"] = digest(asked)
    return asked, common


def round_two(root, data, job, pending, action, question_id, text):
    base = job/"continuation/round-2"
    current = read(job/"status.json")
    starting = not base.exists()
    require(action in ("revise", "answer", "verify"), "第二轮不能重建初始快照。")
    if action == "revise":
        require(question_id == pending["question_id"] and text and text.strip() and len(text) <= 12000,
                "请指定第一轮编号和有效的修订意向。")
    else:
        require(not starting and question_id == current["question_id"], "问题不属于当前待答轮。")
    previous = current if starting else read(base/"previous.json")
    require(previous.get("state") == "verified" and previous.get("approved") is True,
            "只有已获批的首轮候选可作为本轮基线。")
    frozen = checkpoint(root, data, job, pending, replay=True)
    continue_job(root, data, job, pending, frozen, None, replay=True, parent_status=previous)
    first = read(job/"continuation/accepted.json")
    if starting:
        base.mkdir(mode=0o700)
        save(base/"previous.json", previous)
        save(base/"request.json", text)
    notice = read(base/"request.json")
    if action == "revise":
        require(text == notice, "已有不同的修订意向。")
    path = base/"question.json"
    asked, common = opening(root, data, base, previous, pending, first, notice,
                            replay=path.exists() or action != "revise")
    if action == "revise" and current == previous:
        if not path.exists():
            save(path, asked)
        require(read(path) == asked, "待答问题与协调者回执不符。")
        save(job/"status.json", asked)
        current = asked
    require(read(path) == asked, "本轮问题与首轮批准或修订意向不符。")
    require(current.get("question_id") == asked["question_id"], "当前问题与第二轮编号不符。")
    if action == "revise" or (action == "verify" and current == asked):
        require(current == asked and not (base/"accepted.json").exists(), "该问题已受理或记录不一致。")
        print(asked)
        return asked
    return finish(root, data, job, previous, pending, first, asked, common, current,
                  text, replay=action == "verify")


def affected(inputs, prior, answer, plan, ref):
    """Reject a broader answer rather than silently narrowing its scope."""
    require(plan["state"] == "replace" and sorted(plan["supersedes"]) == sorted([ref, ANSWER]),
            "未明确局部替代原要求和第一次答复，仍待澄清。" + plan["reason"])
    old = prior["outcomes"]
    require(old.keys() == inputs.keys(), "首轮组合与当前声明不符。")
    changed = extent(inputs, plan["scope"])
    eligible = {tag for tag, item in old.items() if item["ref"] == ANSWER}
    require(changed and changed < eligible, "修订须严格限于第一次答复的部分组合。")
    effect(dict(plan, ref=SECOND), {SECOND: answer})
    require(plan["expected"] and all(old[t]["expected"] != plan["expected"] for t in changed),
            "新答复未改变目标文案。")
    return changed


def revise(data, prior, answer, plan, ref, tester):
    inputs, rows = data["inputs"], data["rows"]
    decision = {k: v for k, v in tester.items() if k != "additions"}
    if "targets" in plan:
        sources, contract = mixed.targets(inputs, prior, answer, plan, ref)
        changed = {item["input"] for item in contract["outcomes"]}
        decision["decisions"] = mixed.check_history(inputs, rows, prior["outcomes"], changed, tester)
    else:
        changed = affected(inputs, prior, answer, plan, ref)
        sources = {SECOND: answer}
        contract = ready(outcomes=[dict(input=t, expected=plan["expected"], ref=SECOND,
                                        reason=plan["reason"]) for t in sorted(changed)])
    selected, linked = subset(inputs, rows, changed)
    require(tester["state"] == "ready" and
            extent(inputs, [r["when"] for r in tester["rules"]]) == changed,
            "测试岗归纳的替代范围与协调者不一致。")
    delta = resolve(sources, selected, linked, decision, contract, authorize=False)
    extra = additions(data, selected, delta, tester)
    updates = indexed(delta["decisions"], "case")
    tags = {tuple(args): t for t, args in inputs.items()}
    old = prior["outcomes"]
    details = []
    for row in rows:
        tag = tags.get(tuple(row["args"]))
        require(tag in old and old[tag]["expected"] in ("", row["expected"]),
                "首轮历史断言与批准规则不符。")
        if tag in changed:
            details.append(updates[row["id"]])
        else:
            details.append(dict(case=row["id"], input=tag, ref=old[tag]["ref"], action="keep",
                                before=row["expected"], after=row["expected"]))
    result = dict(state="ready", outcomes={**old, **delta["outcomes"]}, decisions=details,
                  changes=edits_for(rows, details), invalidated={t: old[t] for t in selected},
                  recalculated=sorted(changed), reused=sorted(inputs.keys() - changed))
    if "targets" in plan:
        require(len(extra) == len(result["changes"]) == 1, "混合实验要求一条更新和一条补建。")
    if "additions" in tester:
        result["additions"] = extra
    return result


def previous_snapshot(data, parent, previous, prior):
    source, = data["code"]
    path, = data["tests"]
    code = {source: (read(parent/"developer/result.json")["source"].encode(), False)}
    tests = replace_lines(data["tests"], prior["changes"])
    require(snapshot_digest({**code, **tests}) == previous["candidate_id"],
            "未能还原第一轮受测候选。")
    rows = trial.inventory(data["runner"], path, tests[path][0])
    return dict(data, code=code, tests=tests, rows=rows)


def document(name, ref, text):
    return dict(name=name, sha256=sha(text.encode()), warnings=[], segments=[dict(id=ref, text=text)])


def delivery(data, previous, first, asked, entry, verdict):
    docs = [*data["payload"]["requirement"],
            document("用户答复 1", ANSWER, first["answer"]),
            document("修订意向", "revision", asked["request"]),
            document("用户答复 2", SECOND, entry["answer"])]
    if verdict.get("additions") and verdict["changes"]:
        docs[-1]["segments"] = [dict(id=k, text=v) for k, v in mixed.clauses(entry["answer"]).items()]
    developer = dict(data["payloads"]["developer"], requirement=docs, question=asked["question"],
                     old_code=text_files(data["code"], data["code"]))
    payload = dict(developer, history=text_files(data["tests"], data["tests"]))
    binding = dict(data["binding"], parent=digest(previous), question_id=entry["question_id"],
                   answer=digest(entry), inventory=digest(data["rows"]), requirements=digest(docs),
                   payloads=digest(developer), revision=digest(verdict))
    return dict(data, binding=binding, payload=payload, payloads=dict(developer=developer))


def collect(root, data, folder, prior, ref, common, asked, entry, *, replay):
    answer = entry["answer"]
    context = dict(common, question=asked["question"], answer=dict(id=SECOND, text=answer))
    multiple = answer.count("「") > 1
    if multiple:
        context["answer"]["segments"] = [dict(id=k, text=v) for k, v in mixed.clauses(answer).items()]
    plan = role_call(root, data, folder/"coordinator", "coordinator",
                     dict(context, role_contract=mixed.SPLIT if multiple else ASSESS),
                     mixed.TARGETS if multiple else PLAN, replay=replay)
    if multiple:
        mixed.targets(data["inputs"], prior, answer, plan, ref)
    else:
        changed = affected(data["inputs"], prior, answer, plan, ref)
    # Old sealed reviews used selected inputs. Fresh calls receive the whole inventory
    # without hints about the coordinator's choice or whether any input is missing.
    if not multiple and replay and "additions" not in read(folder/"decision.json"):
        selected, linked = subset(data["inputs"], data["rows"], changed)
        task = dict(context, role_contract=RECHECK, inputs=selected,
                    cases={r["id"]: r["quote"] for r in linked})
        schema = TESTER
    else:
        task = dict(context, role_contract=mixed.INVENTORY if multiple else AUDIT,
                    cases={r["id"]: r["quote"] for r in data["rows"]})
        schema = COVERAGE
    tester = role_call(root, data, folder/"tester", "tester", task, schema, replay=replay)
    verdict = revise(data, prior, answer, plan, ref, tester)
    verdict.update(parent=asked["parent"], supersedes=plan["supersedes"],
                   answer=digest(entry), judgments=digest([plan, tester]))
    return verdict


def finish(root, data, job, previous, pending, first, asked, common, current, text, *, replay):
    base = job/"continuation/round-2"
    receipt = base/"accepted.json"
    saved = read(receipt) if receipt.exists() else None
    if saved:
        require(replay or text == saved["answer"], "同一问题已收到其他答复。")
        text = saved["answer"]
    else:
        require(not replay and current == asked, "缺少受理记录或当前轮次已改变。")
    entry = accept(dict(asked, answers=[first], questions=[asked["question"]]), asked["question_id"], text)
    require(entry["source_ref"] == SECOND and (saved is None or saved == entry), "答复与第二轮问题不符。")
    parent = job/previous["continuation"]
    prior = read(parent/"decision.json")
    data = previous_snapshot(data, parent, previous, prior)
    folder = base/digest(entry)
    if not replay:
        folder.mkdir(mode=0o700, exist_ok=True)
    verdict = collect(root, data, folder, prior, pending["ref"], common, asked, entry,
                      replay=replay or saved is not None)
    if saved is None:
        save(folder/"decision.json", verdict)
        save(receipt, entry)
    require(verdict == read(folder/"decision.json"), "本轮增量结论或旧规则发生变化。")
    active = dict(state="accepted", round=2, question_id=entry["question_id"], answer_id=SECOND,
                  parent=asked["parent"], continuation=str(folder.relative_to(job)),
                  decision=digest(verdict), reused=verdict["reused"], recalculated=verdict["recalculated"])
    if not replay and current == asked:
        save(job/"status.json", active)
        current = active
    closed = current["state"] == "verified"
    require(current == active or closed, "第二轮状态与当前答复不符。")
    if closed or replay:
        require((folder/"status.json").is_file() and (folder/"evidence.json").is_file(),
                "没有完整的第二轮验收回执。")
    task = delivery(data, previous, first, asked, entry, verdict)
    if verdict.get("additions"):
        prove_gap(task, verdict, folder/"before-development", trial.inventory,
                  replay=replay or closed or (folder/"developer").exists())
    role_call(root, task, folder/"developer", "developer", task["payloads"]["developer"],
              IMPLEMENTATION, replay=replay or closed)
    result = verify_delivery(root, task, folder, verdict)
    contexts = unique_calls(
        [p/role for p in (job, job/"continuation/initial", parent, folder) for role in PARTIAL]
        + [p/role for p in (parent, folder) for role in ("developer", "exact/reviewer", "control/reviewer")]
        + [base/"opening"])
    approved = result["reviews"]["exact"]
    status = dict(active, state="verified", receipt=digest(result), contexts=contexts,
                  candidate_id=approved["candidate_id"], evidence_id=approved["evidence_id"],
                  approved=approved["approved"], writeback="not_applied")
    if not replay and not closed:
        save(job/"status.json", status)
    require(read(job/"status.json") == status, "第二轮批准与受测版本或答复不一致。")
    print(status)
    return status
