"""Independent fixtures and scoring for the podcast transfer experiment only."""
from pathlib import PurePosixPath

from history_review import read_plan, review_suites
from history_update import apply_decisions, replace_lines
from common import WorkflowError, save
from vitest_history import HistoryRunner

# Independent acceptance table. The two columns mean new / previously started.
LABELS = {
    ("offline", "complete"): ("开始播放", "继续播放"),
    ("offline", "saving"):   ("联网后播放", "联网后播放"),
    ("offline", "empty"):    ("联网后播放", "联网后播放"),
    ("online", "complete"):  ("开始播放", "继续播放"),
    ("online", "saving"):    ("开始播放", "继续播放"),
    ("online", "empty"):     ("开始播放", "继续播放"),
}
PROTECTED = ("offline", "saving", True)


def separate(path, assertions):
    source = str(PurePosixPath(path).with_name("separate.test.ts"))
    lines = ["import { expect, it } from 'vitest';", "import { episodeAction } from './action';"]
    keys = set()
    for key, statement in assertions.items():
        lines.append(f"it('{key}', () => {{ {statement} }});")
        keys.add((source, "", key))
    return {source:(("\n".join(lines)+"\n").encode(), False)}, keys


def matrix(path):
    cases = {}
    for (network, download), labels in LABELS.items():
        for started, label in enumerate(labels):
            key = f"{network}-{download}-{started}"
            call = f"episodeAction('{network}', '{download}', {str(bool(started)).lower()})"
            cases[key] = f"expect({call}).toBe('{label}');"
    return separate(path, cases)


def isolated(data, suite):
    path, = suite
    lines = suite[path][0].decode().splitlines()
    return separate(path, {f"line-{r['line']}":lines[r["line"]-1].strip() for r in data["rows"]})


def permissions(data, failed_titles):
    edits = {}
    for row in data["rows"]:
        network, download, started = row["args"]
        if type(started) is not bool or (network, download) not in LABELS:
            raise WorkflowError("未知播客状态，不能推导应有文案。")
        expected = LABELS[network, download][started]
        if row["expected"] == expected:
            continue
        if (network, download) != ("offline", "complete") or row["expected"] != "联网后播放":
            raise WorkflowError("存在需求之外的历史差异。")
        edits[row["id"]] = dict(source=row["source"], line=row["line"], before=row["quote"],
                                after=f"expect({row['call']}).toBe('{expected}');")
    if not edits or {f"line-{e['line']}" for e in edits.values()} != set(failed_titles):
        raise WorkflowError("逐条实测与需求表不符。")
    return edits


def samples(data, plan, edits):
    ids = {r["id"]:r["id"] for r in data["rows"]}
    exact = apply_decisions(data, plan, ids, edits)
    keep, = [r for r in data["rows"] if tuple(r["args"]) == PROTECTED and r["id"] not in edits]
    weak = dict(source=keep["source"], line=keep["line"], before=keep["quote"],
                after=f"expect({keep['call']}).toContain('播放');")
    return {"exact":exact, "partial":replace_lines(exact, [weak])}, weak


def original(data, out, run):
    """Measure the unmodified suite as grouped tests and as individual assertions."""
    lines, keys = isolated(data, data["tests"])
    evidence = {}
    for name in ("code", "target"):
        folder = out/"baseline"/name
        evidence[name] = dict(
            group=run(folder/"group",data[name],data["tests"],set(data["cases"].values())),
            separate=run(folder/"separate",data[name],lines,keys))
    if any(row["failed"] for row in evidence["code"].values()):
        raise WorkflowError("原始实现未通过原测试。")
    target = evidence["target"]
    edits = permissions(data, [f[2] for f in target["separate"]["failed"]])
    failed = {data["cases"][r["title"]] for r in data["rows"] if r["id"] in edits}
    if failed != set(map(tuple, target["group"]["failed"])):
        raise WorkflowError("失败的历史分组不符。")
    data["failed"] = failed
    return evidence, edits


def compare(root, data, out):
    plan = read_plan(data, out)
    adapter = HistoryRunner(data)
    baseline, edits = original(data, out, adapter.run)
    save(out/"baseline/report.json",dict(evidence=baseline, edits=edits, rows=data["rows"]))
    suites, _ = samples(data, plan, edits)
    review_suites(root, data, out, suites, execute=adapter.run)
