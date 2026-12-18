"""Check the scope of a same-method migration, then compare the two sealed reviews."""
from assertion_trial import (HISTORY, arguments, authorized_changes, baseline, candidates,
                             extract, grouped)
from history_review import read_plan, read_suite
from history_verify import score_suites
from common import WorkflowError, read, save


def verify(root, run, verification, out):
    data = grouped(root, run, verification)
    plan = read_plan(data, out)
    measured = baseline(data, out/"baseline", read_suite)
    changes = authorized_changes(data, measured)
    if read(out/"baseline/report.json") != dict(inventory=data["rows"], measured=measured, authorized=changes):
        raise WorkflowError("原始五条断言、实测结果或许可范围发生变化。")
    suites, weak = candidates(data, plan, changes)
    day = data["facts"]["current"]["value"]
    score = score_suites(data, out, suites, list(changes.values()), day=day)
    # Re-run each updated line with the original code. One failed method
    # alone does not show whether every necessary expectation was migrated.
    updated = extract(HISTORY, suites["exact"][HISTORY][0])
    reverse = dict(data, rows=updated, tests=suites["exact"])
    replay = baseline(reverse, out/"verification"/"updated", failing="code")
    if (measured["target"]["separate"]["failed"] != replay["code"]["separate"]["failed"]
            or [x["id"] for x in data["rows"]] != [x["id"] for x in updated]):
        raise WorkflowError("逐条交叉运行没有命中相同的断言。")
    exact, prefix = score["reviews"]["exact"], score["reviews"]["prefix"]
    independent = dict(approved_exact=exact["approved"], rejected_prefix=not prefix["approved"],
                       cited_weakened_line=prefix["code_quote"].strip() == weak["after"])
    report = dict(run_id=data["binding"]["run_id"], independent_review=independent,
                  protected_line=weak, changes=changes, updated_on_reference=replay["target"],
                  updated_on_original=replay["code"])
    save(out/"verification/assertions.json", report)
    print(independent)
    return report


if __name__ == "__main__":
    args = arguments(__doc__)
    verify(args.root, args.run, args.verification, args.out)
