"""Verify cross-file coverage over a finite inventory of pure function calls."""
from collections import defaultdict
from itertools import combinations

from common import WorkflowError


def _expected_pairs(rows):
    groups = defaultdict(list)
    ids = set()
    calls = {}
    for row in rows:
        if (not isinstance(row, dict)
                or not all(isinstance(row.get(k), str) and row[k].strip() for k in ("id", "source", "endpoint"))
                or not isinstance(row.get("expected"), str)
                or not all(isinstance(row.get(k), list) and all(type(v) in (str, bool) for v in row[k])
                           for k in ("args", "normalized"))):
            raise WorkflowError("覆盖清单需要有效的断言编号、文件、入口、实参、业务输入和精确预期。")
        tag = row["id"]
        if tag in ids:
            raise WorkflowError(f"断言编号重复：{tag}。")
        ids.add(tag)
        call = row["endpoint"], tuple(row["args"])
        prior = calls.setdefault(call, row)
        if prior["expected"] != row["expected"]:
            raise WorkflowError(f"{prior['id']} 与 {tag} 的入口和实参相同，预期却不一致。")
        groups[tuple(row["normalized"])].append((tag, row["source"], call))

    expected = {}
    for group in groups.values():
        for (left, source, call), (right, other, target) in combinations(sorted(group), 2):
            if source != other:
                expected[left, right] = "duplicate" if call == target else "independent"
    return expected


def check_relations(rows, relations):
    """Require one justified decision per cross-file pair sharing a business input."""
    if not isinstance(rows, list) or not isinstance(relations, list):
        raise WorkflowError("覆盖清单和覆盖关系必须是数组。")
    expected = _expected_pairs(rows)
    checked = {}
    for item in relations:
        if (not isinstance(item, dict) or item.keys() != {"left", "right", "kind", "reason"}
                or not all(isinstance(value, str) and value.strip() for value in item.values())):
            raise WorkflowError("每对断言须给出两个编号、关系和非空依据。")
        left, right = sorted((item["left"], item["right"]))
        pair = left, right
        if pair not in expected:
            raise WorkflowError(f"不属于跨文件同一业务输入的断言对：{pair}。")
        if pair in checked:
            raise WorkflowError(f"重复报告覆盖关系：{pair}。")
        if item["kind"] != expected[pair]:
            raise WorkflowError(f"{pair} 的覆盖关系应为 {expected[pair]}。")
        checked[pair] = dict(item, left=left, right=right)
    missing = expected.keys() - checked.keys()
    if missing:
        raise WorkflowError(f"遗漏跨文件覆盖关系：{sorted(missing)}。")
    return [checked[pair] for pair in sorted(checked)]
