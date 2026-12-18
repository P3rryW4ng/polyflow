"""Compare unchanged historical tests and the new decision in memory only."""
import argparse
import json
import re
import tempfile
from pathlib import Path

from schedule_resolve import decision, job_lock, pinned, read, save, WorkflowError
from common import materialize, snapshot_digest
from mutation_testing import checked_cases
from project import run_checks

PROBE = "tests/test_authorized_schedule.py"


def expectations(old, limit):
    # Keep independent witnesses for every changed day and both neighbours.
    if not 28 < old < limit < 1023:
        raise WorkflowError("只验证预售区间内排产上限的延长。")
    values = sorted({0, 1, 27, 28, *range(old-1, limit+2)})
    expected = {}
    for n in values:
        if n == 0:
            word = "今天发货"
        elif n > limit:
            word = "发货时间待确认"
        else:
            word = ("预售，" if n >= 28 else "") + f"{n} 天后发货"
        expected[n] = [word, "列表｜"+word, "详情｜"+word]
    return expected


def probe(expected):
    lines = ["import json", "import unittest", "from dispatch import detail, label, listing",
             "class Schedule(unittest.TestCase):"]
    for n, values in expected.items():
        lines.extend([f"    def test_day_{n}(self):",
                      f"        seen = [page.render({n}) for page in (label, listing, detail)]",
                      f"        print('OBSERVED=' + json.dumps([{n}, seen]))",
                      f"        self.assertEqual(seen, {values!r})"])
    return {PROBE:(("\n".join(lines)+"\n").encode(), False)}


def inspect(folder, code, tests):
    with tempfile.TemporaryDirectory(prefix="polyflow-decision-") as tmp:
        materialize(Path(tmp), {**code, **tests})
        result = run_checks(Path(tmp), "python-unittest", folder, record_assertions=True)
    _, failed = checked_cases(folder, result, tests)
    observed = dict(json.loads(line.split("=", 1)[1]) for line in (folder/"check.log").read_text().splitlines()
                    if line.startswith("OBSERVED="))
    return dict(code=snapshot_digest(code), tests=snapshot_digest(tests), count=result["executed"],
                failed=[(r["source"],r["method_name"]) for r in failed], observed=observed)


def reference(code, old, limit):
    path = "src/dispatch/label.py"
    text, changes = re.subn(rf"^MAX_CONFIRMED_DAYS = {old} *([#].*)?$",
                            f"MAX_CONFIRMED_DAYS = {limit}", code[path][0].decode(), flags=re.M)
    if changes != 1:
        raise WorkflowError("参考实现的旧上限无法唯一定位。")
    return {**code, path:(text.encode(), False)}


def check(root, job, dest):
    with job_lock(job):
        _, status, findings, group, _, _ = pinned(root, job)
        if status["state"] != "resolved":
            raise WorkflowError("尚未获得新条件，禁止生成目标数据或构造参考实现。")
        receipt = read(job/f"round-{status['round']}/result.json")
        old = findings["current"]["value"]
        outcome = decision(receipt["sources"], receipt["contract"], old)
        if outcome != receipt["decision"]:
            raise WorkflowError("验收条件与原裁决不一致。")
    expected = expectations(old, outcome["limit"])
    if dest.is_relative_to(root) or dest.is_relative_to(job):
        raise WorkflowError("核验须在项目和原单外的独立目录进行。")
    dest.mkdir(mode=0o700)
    historical, new = group["tests"], probe(expected)
    code = group["code"]
    changed = reference(code, old, outcome["limit"])
    rows = {}
    for variant, source in (("old",code), ("reference",changed)):
        for suite, tests in (("history",historical), ("target",new)):
            key = variant+"-"+suite
            rows[key] = inspect(dest/key, source, tests)
            print(key, rows[key]["count"], rows[key]["failed"])
    stale = {(r["source"], r["method"]) for r in findings["historical_assertions"]
             if old < r["day"] <= outcome["limit"]}
    outdated = set(rows["reference-history"]["failed"])
    differences = {n for n in expected if rows["old-target"]["observed"][n] != expected[n]}
    if (rows["old-history"]["failed"] or rows["reference-target"]["failed"]
            or rows["reference-target"]["observed"] != expected
            or differences != set(range(old+1, outcome["limit"]+1))
            or not stale or not stale <= outdated):
        raise WorkflowError("实测变化范围或历史断言与裁决不符。")
    summary = dict(run_id=job.name, decision=outcome, receipt=status["receipt"], rows=rows,
                   changed_days=sorted(differences), historical_conflicts=sorted(outdated),
                   reference_only=True, writeback=False)
    save(dest/"verification.json", summary)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("root", "out", "dest"):
        parser.add_argument(key, type=Path)
    parser.add_argument("case", choices=("A", "B"))
    args = parser.parse_args()
    folder = args.out.resolve()
    check(args.root.resolve(strict=True), folder/read(folder/"jobs.json")[args.case], args.dest.resolve())
