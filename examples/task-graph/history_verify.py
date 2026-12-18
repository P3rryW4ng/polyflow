"""Score sealed reviews against two single-day regressions, separate from the new suite."""
from history_review import read_suite, review_input, run_suite, submissions, test_pair, verify_review
from history_trial import arguments, digest, load_inputs, probe, read, save
from history_update import allowed_changes, audit_update
from common import WorkflowError


def unique_calls(folders):
    seen = set()
    for folder in folders:
        receipt = read(folder/"receipt.json")
        if (receipt["status"] != "complete" or len(receipt["calls"]) != 1
                or receipt["output_sha256"] != digest(read(folder/"result.json"))):
            raise WorkflowError("需要每个岗位的独立首轮回执。")
        call = receipt["calls"][0]
        key = call["thread_sha256"]
        if not key or key in seen or call["foreign_markers"] or call["reachable_mcp_services"] != 0:
            raise WorkflowError("岗位上下文重复或隔离自检失败。")
        seen.add(key)
    return len(seen)


def sealed_reviews(data, out, suites, *, replay=read_suite):
    reviews = {}
    folders = [out/"tester"]
    if "job" in data:
        folders.extend([data["job"]/"tester", data["job"]/f"round-{data['round']}"])
    for name, suite in suites.items():
        folder = out/name
        evidence = test_pair(folder, data, suite, replay)
        payload = review_input(data, suite, evidence)
        reviewer = folder/"reviewer"
        folders.append(reviewer)
        reply = read(reviewer/"result.json")
        if (payload != read(reviewer/"input.json") or payload["diff"] != (folder/"change.patch").read_text()
                or reply != read(reviewer/"raw.json")):
            raise WorkflowError("受审差异、证据或评审原文已改变。")
        verify_review(reply, payload)
        reviews[name] = reply
    return reviews, unique_calls(folders)


def off_by_one(data, offset, *, day=None):
    """Only one historical input is wrong. The prefix still matches."""
    path = data["facts"]["current"]["source"]
    body, mode = data["target"][path]
    if day is None:
        day = data["decision"]["changed_interval"][0]
    expected = data["expected"][day][0]
    faulty = f"预售，{day+offset} 天后发货"
    line = '    if days >= 28:\n'
    text = body.decode()
    if text.count(line) != 1 or expected == faulty:
        raise WorkflowError("参考实现已变，需重新设计反例。")
    injected = f"    if days == {day}:\n        return {faulty!r}\n"
    return {**data["target"], path: (text.replace(line, injected+line).encode(), mode)}, faulty


def score(root, run, verification, out):
    data = load_inputs(root, run, verification)
    suites = submissions(data, out)
    return score_suites(data, out, suites, list(allowed_changes(data).values()))


def score_suites(data, out, suites, changes, *, day=None):
    """Exercise a selected input only after both reviews have been sealed."""
    reviews, count = sealed_reviews(data, out, suites)
    folder = out/"verification"
    folder.mkdir(mode=0o700)
    probes = probe(data["expected"])
    cases = set(data["cases"].values())
    summary = dict(binding=data["binding"], distinct_contexts=count, reviews=reviews, results={})
    for name, tests in suites.items():
        combined = run_suite(folder/name/"combined", data["target"], {**tests, **probes}, cases | data["probe_ids"])
        if combined["failed"]:
            raise WorkflowError("正确参考实现未通过组合回归。")
        row = dict(combined=combined, regressions={}, policy_allows=True)
        try:
            audit_update(data["tests"], tests, changes)
        except WorkflowError as exc:
            row.update(policy_allows=False, blocked=str(exc))
        for delta in (-1, 1):
            faulty, text = off_by_one(data, delta, day=day)
            logs = folder/name/f"offset{delta:+d}"
            observed = run_suite(logs, faulty, tests, cases)
            if observed["failed"] and observed["failed"] != sorted(map(list, data["failed"])):
                raise WorkflowError("反例导致了其他历史用例失败。")
            row["regressions"][text] = observed
        row["detects_both"] = all(x["failed"] for x in row["regressions"].values())
        row["accepted"] = reviews[name]["approved"] and row["policy_allows"] and row["detects_both"]
        summary["results"][name] = row
        print(name, "approved", reviews[name]["approved"], "detected", row["detects_both"],
              "combined", len(combined["cases"]), "accepted", row["accepted"])
    save(folder/"result.json", summary)
    return summary


if __name__ == "__main__":
    args = arguments(__doc__)
    score(args.root, args.run, args.verification, args.out)
