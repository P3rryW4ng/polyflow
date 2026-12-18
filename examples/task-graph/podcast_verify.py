"""Verify version bindings before testing the reviews against hidden faults."""
from history_verify import sealed_reviews
from history_review import read_plan
from history_update import audit_update
from common import WorkflowError, save, read
from podcast_review import isolated, matrix, original, samples
from vitest_history import HistoryRunner


def faulty(source, label):
    path = "features/player/episode/action.ts"
    body, mode = source[path]
    line = b"  if (!canListen(network, download))"
    if body.count(line) != 1:
        raise WorkflowError("反例注入点已变化。")
    edit = f"  if (network === 'offline' && download === 'saving' && started) return '{label}';\n"
    return {**source,path:(body.replace(line, edit.encode()+line),mode)}


def verify(data, out):
    adapter = HistoryRunner(data)
    baseline, edits = original(data, out, adapter.replay)
    if (read(out/"baseline/report.json") != dict(evidence=baseline, edits=edits, rows=data["rows"])
            or read(out/"project.json") != data["runner"].plan):
        raise WorkflowError("原始测试或项目识别已改变。")
    suites, weak = samples(data, read_plan(data, out), edits)
    reviews, contexts = sealed_reviews(data, out, suites, replay=adapter.replay)
    for name, role in (("tester","tester"),("exact/reviewer","reviewer"),("partial/reviewer","reviewer")):
        folder = out/name
        call, = read(folder/"receipt.json")["calls"]
        if (call["role"] != role or call["model"] != data["config"]["roles"][role]["model"]
                or call["task"] != data["scope"] or set(call["inputs"]) != set(read(folder/"input.json"))|{"private_note"}):
            raise WorkflowError("岗位或投递范围与约定不符。")
    output = out/"verification"
    output.mkdir(mode=0o700)
    path, = data["tests"]
    controls, control_ids = matrix(path)
    history = set(data["cases"].values())
    verdict = dict(approved_exact=reviews["exact"]["approved"], rejected_partial=not reviews["partial"]["approved"],
                   cited_weak_line=reviews["partial"]["code_quote"].strip()==weak["after"])
    result = dict(binding=data["binding"], distinct_contexts=contexts, independent_review=verdict,
                  reviews=reviews, weak=weak, results={})
    for name,suite in suites.items():
        directory = output/name
        separated, keys = isolated(data, suite)
        correct = adapter.run(directory/"separate", data["target"], separated, keys)
        combined = adapter.run(directory/"combined", data["target"], {**suite,**controls}, history|control_ids)
        if correct["failed"] or combined["failed"]:
            raise WorkflowError("候选未通过逐条和组合回归。")
        row = dict(separate=correct, combined=combined, policy_allows=True, regressions={})
        try:
            audit_update(data["tests"], suite, list(edits.values()))
        except WorkflowError as exc:
            row.update(policy_allows=False, blocked=str(exc))
        for index,label in enumerate(("继续播放","开始播放")):
            source = faulty(data["target"], label)
            folder = directory/f"fault-{index}"
            single = adapter.run(folder/"history", source, suite, history)
            full = adapter.run(folder/"combined", source, {**suite,**controls}, history|control_ids)
            matrix_fail = [k for k in full["failed"] if k[0] in controls]
            if (len(matrix_fail)!=1 or matrix_fail[0][2]!="offline-saving-1"
                    or sorted(single["failed"] + matrix_fail) != full["failed"]
                    or any(tuple(f) not in data["failed"] for f in single["failed"])):
                raise WorkflowError("反例未能独立复现目标输入的错误。")
            row["regressions"][label] = dict(history=single, combined=full)
        row["detected"] = sum(bool(item["history"]["failed"]) for item in row["regressions"].values())
        row["accepted"] = reviews[name]["approved"] and row["policy_allows"] and row["detected"] == 2
        result["results"][name] = row
        print(name, "approved", reviews[name]["approved"], "detected", row["detected"], "accepted", row["accepted"])
    save(output/"result.json", result)
    print(verdict)
    return result
