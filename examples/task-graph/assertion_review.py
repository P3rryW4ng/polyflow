"""Review two actual diffs without disclosing the tester's choices or the controls."""
from assertion_trial import arguments, authorized_changes, baseline, candidates, grouped
from history_review import read_plan, review_suites
from common import save


def compare(root, run, verification, out):
    data = grouped(root, run, verification)
    plan = read_plan(data, out)
    measured = baseline(data, out/"baseline")
    changes = authorized_changes(data, measured)
    suites, _ = candidates(data, plan, changes)
    save(out/"baseline/report.json", dict(inventory=data["rows"], measured=measured, authorized=changes))
    review_suites(root, data, out, suites)


if __name__ == "__main__":
    args = arguments(__doc__)
    compare(args.root, args.run, args.verification, args.out)
