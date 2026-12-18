"""Validate the coordinator's source-backed tasks before creating worktrees."""
from graphlib import CycleError, TopologicalSorter
from string import ascii_uppercase

from common import STR, WorkflowError, array, obj
from coordinator_strategy import COORD_GUIDE, _checked_contract, contract_schema


# Up to twelve nodes including the system-owned integration gate.
TASK_IDS = ascii_uppercase[:11]
LEGACY_GUIDE = """
从主窗口和附件拆出恰好两项可独立实现、测试的子任务，均以同一个原始版本为基础。
每项按 A、B 编号，给出行为标题、验收项及逐字引文，尽量引用仅涉及该子任务的完整子句。
原话中各项要交付的行为、边界和保留条件均应覆盖。保留条件可以写入同一验收项的 verification_hint。
每个验收编号在整单内唯一。需要先完成另一项才能独立验证时，通过 depends_on 和 dependency_reason 说明。
不能合理拆为两项，或仍有会改变行为的问题时，在 questions 提出原因或澄清问题，可以返回空 tasks。
"""
GRAPH_GUIDE = """
从原始需求拆出 1 至 11 个可独立测试的开发任务，从 A 开始连续编号。控制器自动追加整体验收与终审，不要生成该任务。
每项标题描述要交付的行为，列出验收项、逐字引文和至少一项 test 验证。验收编号在整单内唯一。
覆盖需求中的全部行为、边界和保留条件，保留条件可以写入 verification_hint。不要自行添加功能。
depends_on 只列必须先交付的直接前置任务编号，在 dependency_reason 说明依据。不得依赖自己或形成环。
同一文件的不同修改本身不足以证明依赖。无前置条件时返回空数组。若仍有影响行为的歧义，先提问，可以返回空 tasks。
"""
SOURCE_GUIDE = """当不同条件可同时命中，但原文要求只能产生一个结果且没有说明优先级时，先问同时命中应该用哪个结果。
若 requirement_sources 中有已记录的用户答复，依照答复补全验收并逐字引用，保留其他已明确行为。
验收引用的 heading_path 从需求片段逐字取得，无标题路径时用空数组。
"""


def waves(tasks):
    """Return stable ready sets. A coordinator cannot name an implicit predecessor."""
    ids = [task["id"] for task in tasks]
    if not 1 <= len(tasks) <= len(TASK_IDS) or sorted(ids) != list(TASK_IDS[:len(tasks)]):
        raise WorkflowError("开发任务须从 A 起连续编号，最多 11 项。")
    graph = TopologicalSorter()
    for task in tasks:
        node, parents = task["id"], task["depends_on"]
        if not isinstance(parents, list) or any(parent not in ids for parent in parents):
            raise WorkflowError(f"任务 {node} 引用了不存在的前置任务。")
        if node in parents or len(set(parents)) != len(parents):
            raise WorkflowError(f"任务 {node} 不能依赖自己或重复指定前置任务。")
        graph.add(node, *parents)
    try:
        graph.prepare()
    except CycleError as error:
        raise WorkflowError("任务存在循环依赖 " + " → ".join(error.args[1])) from None
    result = []
    while graph.is_active():
        ready = sorted(graph.get_ready())
        result.append(ready)
        graph.done(*ready)
    return result


def leaves(tasks):
    """Return terminal task IDs once a graph has been validated."""
    parents = {parent for task in tasks for parent in task["depends_on"]}
    return sorted(task["id"] for task in tasks if task["id"] not in parents)


def integration(tasks):
    waves(tasks)
    return {"id": ascii_uppercase[len(tasks)], "depends_on": leaves(tasks), "title": "整体回归与终审"}


def split(rooms, docs, plan, standards, symbols, questions=(), *, legacy=False):
    fields = contract_schema(docs, [])["properties"]["acceptance"]
    evidence = fields["items"]["properties"]["evidence"]
    evidence["items"] = obj({**evidence["items"]["properties"], "heading_path": array(STR)})
    task_id = {"type": "string", "enum": list(TASK_IDS[:2] if legacy else TASK_IDS)}
    schema = obj({"tasks": array(obj({"id": task_id, "title": STR, "acceptance": fields,
                                     "depends_on": array(task_id), "dependency_reason": STR})),
                  "questions": array(STR)})
    guide = COORD_GUIDE + (LEGACY_GUIDE if legacy else GRAPH_GUIDE) + SOURCE_GUIDE
    prior = {"prior_questions": questions} if questions else {}
    response = rooms.call("coordinator", {"role_contract": guide, **prior,
                                          "requirement_sources": docs, "standards": standards,
                                          "project": {k: plan[k] for k in ("profile", "modules", "evidence")},
                                          "public_symbols": symbols}, schema)
    questions = response["questions"]
    if any(not question.strip() for question in questions):
        raise WorkflowError("拆单返回了空白的澄清问题。")
    tasks = sorted((dict(task) for task in response["tasks"]), key=lambda task: task["id"])
    if not tasks and questions:
        return tasks, questions
    titles = {task["title"].strip() for task in tasks}
    if legacy:
        if [task["id"] for task in tasks] != ["A", "B"] or len(titles) != 2:
            raise WorkflowError("拆单必须返回两个编号和标题各异的子任务。")
    else:
        waves(tasks)
        if len(titles) != len(tasks):
            raise WorkflowError("各子任务标题必须互不重复。")
    seen = set()
    for task in tasks:
        title, dependencies = task["title"].strip(), task["depends_on"]
        if (not title or len(title) > 2000 or task["id"] in dependencies or (legacy and len(dependencies) > 1)
                or (dependencies and not task["dependency_reason"].strip())):
            raise WorkflowError("子任务标题或依赖说明无效。")
        contract = {"summary": title, "acceptance": task.pop("acceptance"), "questions": [], "bindings": [], "terms": []}
        # A source can be relevant to just one branch. Check coverage across the entire plan below.
        used = {item["ref"] for row in contract["acceptance"] for item in row["evidence"]}
        scoped = [doc for doc in docs if doc["name"] == "主窗口"
                  or any(segment["id"] in used for segment in doc["segments"])]
        checked = _checked_contract(contract, scoped, symbols)
        ids = {row["id"] for row in checked["acceptance"]}
        if seen & ids:
            raise WorkflowError("两个子任务的验收编号必须互不重复。" if legacy else "各子任务的验收编号必须互不重复。")
        if not legacy and not any(row["verification"] == "test" for row in checked["acceptance"]):
            raise WorkflowError(f"任务 {task['id']} 缺少可执行的行为验收项。")
        seen.update(ids)
        task["contract"] = checked
    used = {ref for task in tasks for row in task["contract"]["acceptance"] for ref in row["refs"]}
    if not questions and any(doc["name"] != "主窗口" and not used.intersection(s["id"] for s in doc["segments"]) for doc in docs):
        raise WorkflowError("拆单遗漏了需求附件。")
    return tasks, questions
