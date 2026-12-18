"""Follow A with a single historical method containing several independent checks."""
from pathlib import Path

from history_trial import BRIEF, arguments, digest, load_inputs, propose
from history_review import run_suite
from history_update import apply_decisions, replace_lines
from schedule_trial import HISTORY
from assertion_inventory import extract, isolate
from common import WorkflowError, snapshot_digest, text_files

FIXTURE = Path(__file__).with_name("schedule-conflict")/"test_schedule_combined.py"
PROBES = "tests/test_original_assertions.py"


def grouped(root, run, verification):
    data = load_inputs(root, run, verification)
    body = FIXTURE.read_bytes()
    rows = extract(HISTORY, body)
    tests = {**data["tests"], HISTORY: (body, False)}
    retained = {k:c for k,c in data["cases"].items() if c[0] != HISTORY}
    subject = (HISTORY, "test_schedule_history.ScheduleHistory", rows[0]["method"])
    retained[".".join(subject[1:])] = subject
    units = {r["id"]:r["quote"] for r in rows}
    payload = dict(data["payload"], history=text_files(tests, tests), cases=units,
                   role_contract=BRIEF + """
此次范围仅为 cases 中列出的断言。键为文件名和原始行号，每个键作为独立的 case。
同一方法中逐条判断，不能整组改写。仅使用投递材料，其他文件只作上下文。""")
    binding = dict(data["binding"], parent_history=data["binding"]["original"],
                   original=snapshot_digest(tests), inventory=digest(rows), input_sha256=digest(payload))
    return dict(data, tests=tests, cases=retained, failed={subject}, rows=rows,
                payload=payload, binding=binding, review_scope="""
一个测试方法可以包含多条断言，请在 reason 里逐处说明变动是否有依据，以及其余断言是否得到保留。
code_quote 只选一条最能支撑裁决的实际新增行。如有问题，优先引用造成问题的行。区分方法执行与断言执行。""")


def baseline(data, folder, execute=run_suite, *, failing="target"):
    """The grouped run can stop at the first failure. Always replay every assertion alone."""
    rows = data["rows"]
    isolated = {PROBES: (isolate(rows), False)}
    keys = {(PROBES, "test_original_assertions.AssertionProbes", r["probe"]) for r in rows}
    result = {}
    for key in ("code", "target"):
        grouped_run = execute(folder/key/"group", data[key], data["tests"], set(data["cases"].values()))
        individual = execute(folder/key/"separate", data[key], isolated, keys)
        expected = sorted(map(list, data["failed"])) if key == failing else []
        if grouped_run["failed"] != expected or (key != failing and individual["failed"]):
            raise WorkflowError("重组的历史测试与原行为不一致。")
        result[key] = dict(group=grouped_run, separate=individual)
    return result


def authorized_changes(data, measurements):
    failed = {item[2] for item in measurements["target"]["separate"]["failed"]}
    first, last = data["decision"]["changed_interval"]
    changes = {}
    for row in data["rows"]:
        day = row["day"]
        if day not in data["expected"]:
            raise WorkflowError("该输入没有独立的验收依据。")
        target = data["expected"][day][0]
        changed = first <= day <= last
        if changed != (row["probe"] in failed) or changed != (row["expected"] != target):
            raise WorkflowError("需求范围、逐条实测与原预期不一致。")
        if changed:
            changes[row["id"]] = dict(source=row["source"], line=row["line"], before=row["quote"],
                                      after=f"self.assertEqual(label.render({day}), {target!r})")
    if len(changes) < 2:
        raise WorkflowError("本实验需要同一方法内至少两个独立的变更点。")
    return changes


def candidates(data, plan, changes):
    items = {r["id"]:r["id"] for r in data["rows"]}
    exact = apply_decisions(data, plan, items, changes)
    day = data["facts"]["current"]["value"]
    keeper, = [row for row in data["rows"] if row["day"] == day and row["id"] not in changes]
    # Deliberately weaken a different, protected line only in the evaluation copy.
    weak = dict(source=HISTORY, line=keeper["line"], before=keeper["quote"],
                after=f"self.assertTrue(label.render({day}).startswith('预售，'))")
    return {"exact":exact, "prefix":replace_lines(exact, [weak])}, weak


if __name__ == "__main__":
    args = arguments(__doc__)
    propose(args.root, grouped(args.root, args.run, args.verification), args.out)
