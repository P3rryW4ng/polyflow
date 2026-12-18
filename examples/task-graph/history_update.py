"""Narrow permission for migrating historical literal expectations in the schedule trial."""
from difflib import unified_diff

from common import BOOL, STR, WorkflowError, obj
from providers import check_shape

VERDICT = obj(dict(candidate_id=STR, evidence_id=STR, approved=BOOL, reason=STR,
                   observed=STR, inferred=STR, code_quote=STR))


def require_verdict(reply, candidate_id, evidence_id):
    if (not check_shape(VERDICT, reply) or reply["candidate_id"] != candidate_id
            or reply["evidence_id"] != evidence_id
            or any(not value.strip() for value in reply.values() if isinstance(value, str))):
        raise WorkflowError("评审未说明判断，或没有绑定本次用例和证据。")


def replace_lines(original, edits):
    """Only replace a specified full assertion in an existing UTF-8 test file."""
    if not edits:
        raise WorkflowError("没有获准变更的历史断言。")
    updated = original.copy()
    seen = set()
    for edit in edits:
        path, number = edit["source"], edit["line"]
        before, after = edit["before"], edit["after"]
        if (path not in original or type(number) is not int or number < 1 or (path, number) in seen
                or not after.strip() or before == after or after.splitlines() != [after]):
            raise WorkflowError("历史断言替换范围不正确。")
        seen.add((path, number))
        body, mode = updated[path]
        lines = body.decode().splitlines(keepends=True)
        if number > len(lines) or lines[number-1].strip() != before:
            raise WorkflowError("原断言与行号不一致。")
        lines[number-1] = lines[number-1].replace(before, after, 1)
        updated[path] = "".join(lines).encode(), mode
    return updated


def audit_update(original, candidate, changes):
    """Rebuild independently from verified targets. Never trust the author's edit list."""
    if candidate != replace_lines(original, changes):
        raise WorkflowError("存在未授权变动，或新断言未精确核对目标文案。")


def allowed_changes(data):
    """A failed historical test alone does not authorize any change."""
    edits = {}
    for fact in data["facts"]["historical_assertions"]:
        n = fact["day"]
        start, end = data["decision"]["changed_interval"]
        if not start <= n <= end:
            continue
        matches = [c for c in data["cases"].values() if (c[0],c[2]) == (fact["source"],fact["method"])]
        if len(matches) != 1 or matches[0] in edits:
            raise WorkflowError("不能唯一绑定已迁移的断言。")
        before = f"self.assertEqual(label.render({n}), {fact['expected']!r})"
        if before != fact["quote"]:
            raise WorkflowError("该断言不属于本例支持的直接比较。")
        edits[matches[0]] = dict(source=fact["source"], line=fact["line"], before=before,
                                after=f"self.assertEqual(label.render({n}), {data['expected'][n][0]!r})")
    if not edits or edits.keys() != data["failed"]:
        raise WorkflowError("旧回归失败项与获准变更范围不一致。")
    return edits


def proposed_suite(data, plan):
    return apply_decisions(data, plan, data["cases"], allowed_changes(data))


def apply_decisions(data, plan, items, authorized):
    """The caller supplies stable review units, which can be smaller than a test method."""
    valid_refs = {s["id"] for doc in data["payload"]["requirement"] for s in doc["segments"]}
    todo = items.copy()
    edits = []
    for row in plan["decisions"]:
        key = todo.pop(row["case"], None)
        if (key is None or not row["reason"].strip() or not row["refs"]
                or not set(row["refs"]) <= valid_refs):
            raise WorkflowError("测试岗遗漏用例依据、重复或伪造了用例。")
        if key not in authorized:
            if row["action"] != "keep" or row["before"] or row["after"]:
                raise WorkflowError("未经授权的历史断言必须完整保留。")
            continue
        if row["action"] != "update" or data["decision"]["ref"] not in row["refs"]:
            raise WorkflowError("冲突断言缺少更新或依据。")
        edits.append(dict(authorized[key], before=row["before"], after=row["after"]))
    if todo:
        raise WorkflowError("没有逐一审查全部历史用例。")
    candidate = replace_lines(data["tests"], edits)
    audit_update(data["tests"], candidate, list(authorized.values()))
    return candidate


def patch(original, candidate):
    return "".join(line for path in sorted(original)
                   for line in unified_diff(original[path][0].decode().splitlines(True),
                                            candidate[path][0].decode().splitlines(True),
                                            "a/"+path, "b/"+path))
