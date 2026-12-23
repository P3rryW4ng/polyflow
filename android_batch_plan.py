"""Select an evidence-backed set of pure rules. No business IDs or module names live here."""
from pathlib import Path
import re

from android_slice import _package, _require, _reserve
from common import STR, WorkflowError, array, obj, safe_path, save
from policy import enforce

CATEGORIES = ("offline", "covered", "protocol", "integration", "decision")
COVERAGE = obj(dict(id=STR, category=dict(type="string", enum=list(CATEGORIES)), reason=STR,
                    ref=STR, quote=STR, remaining=STR))
TASK = obj(dict(id=STR, acceptance_ids=array(STR), goal=STR, excludes=STR, filename=STR,
                api=STR, mode=dict(type="string", enum=["implement", "test_existing"]),
                depends_on=array(STR)))
PLAN = obj(dict(coverage=array(COVERAGE), tasks=array(TASK)))

GUIDE = """你是原单中的协调者。以原验收、答复引文、冻结的模块及上一项已批准的实际代码和用例为依据。
不再从头分析、不改变约束。逐条给出 coverage，每条原 id 恰好一次。ref 与 quote 从该 id 的 evidence 原样摘取，
quote 取同一处简短连续的 6–45 字原文，不要省略号或拼接。reason 具体说明判断依据。
category 取主要处置。offline 代表在已确认模块内现在就能独立完成、测试的纯 Kotlin/JVM 规则，
covered 仅用于已有证据覆盖的范围或持续遵守的约束，protocol 表示必须等待后端协议、生成类或真实服务，
integration 表示缺宿主装配、其他模块、界面、生命周期、并发环境或联调，decision 表示缺业务裁决。
remaining 写该条仍待处理的部分和具体依赖，确无剩余才留空；混合项优先拆出真正可离线实现的规则。
不可把所有工作笼统归为依赖后端，也不可猜测协议、造占位实现、模拟宿主、实现通用框架或为其他模块凭空新增 API。
只在现有草稿归属的同一领域模块处理有明确输入、输出且能直接复用的业务行为。技术策略、边界和工作约束不作为待开发功能。
所有 offline 条目必须分配任务，每条只归一个任务。按职责归并相关规则，独立职责分别派单。不要为了增加数量拆碎函数。
每项 id 用 T1、T2 等，acceptance_ids 为相关的原编号。goal 和 excludes 明确验收范围与未覆盖部分。
mode=implement 在与草稿同包的新文件实现小而完整的领域逻辑。filename 为唯一的 PascalCase.kt，
api 给出约定的 Kotlin 函数名、精确参数、返回类型，以及必要的枚举/类型定义，不含函数体，使两个独立岗位可分别实现和测试。
优先复用现有类型。不可依赖 Android、后端、生成类、网络、I/O、时钟或外部库，不要把未授权操作设计成可调用代码。
若某项已有真正实现但尚无直接单测，可用 test_existing，只补测，filename 填已存在的生产文件名，api 指明已有接口。
不得重复已通过的子任务。depends_on 仅列必须先完成的本批次任务编号。不能安全拆分时写明原因，tasks 可空。"""


def validate(plan, frozen, repo, pin):
    original = {a["id"]: a for a in frozen["contract"]["acceptance"]}
    coverage = plan["coverage"]
    _require(sorted(row["id"] for row in coverage) == sorted(original), "原验收编号必须逐一分类，不得缺失或重复。")
    available = set()
    for row in coverage:
        key = row["id"]
        clause = original[key]
        _require(row["category"] in CATEGORIES and row["reason"].strip(), f"{key} 缺少分类依据。")
        _require(len(row["quote"].strip()) >= min(5, max(len(e["quote"].strip()) for e in clause["evidence"]))
                 and any(q["ref"] == row["ref"] and row["quote"] in q["quote"] for q in clause["evidence"]),
                 f"{key} 的 ref 与 quote 须逐字来自同一条验收原文。")
        if row["category"] == "covered":
            _require(clause["verification"] == "policy" or key == frozen["prior_plan"]["id"],
                     f"{key} 不是持续约束，也不在此前独立批准的范围中。")
        if row["category"] == "offline":
            _require(clause["verification"] != "policy", f"{key} 是执行约束，不能转为功能。")
            available.add(key)
    tasks = plan["tasks"]
    _require(sorted(i for t in tasks for i in t["acceptance_ids"]) == sorted(available),
             "只可派发 offline 项，编号须全部分配且不得重复。")
    ids = {t["id"] for t in tasks}
    _require(len(ids) == len(tasks) and all(re.fullmatch(r"T[1-9][0-9]{0,3}", i) for i in ids),
             "任务号必须唯一且形如 T1。")
    sources = frozen["sources"]
    parent = Path(next(iter(sources))).parent
    package = _package(next(iter(sources.values())))
    test_root = next((p for p in frozen["test_roots"] if "/src/test/" in p and
                      p.endswith(("/java", "/kotlin"))), None)
    _require(test_root, "无法确认单元测试根。")
    outputs, new_sources, ordered, done = [], [], [], set()
    while len(done) < len(ids):
        t = next((x for x in tasks if x["id"] not in done and set(x["depends_on"]) <= done), None)
        _require(t, "任务引用了未知依赖或存在循环。")
        _require(t["acceptance_ids"] and all(t[k].strip() for k in ("api", "goal", "excludes"))
                 and re.fullmatch(r"[A-Z][a-zA-Z0-9_]{0,79}\.kt", t["filename"]),
                 "任务须有原编号、接口、范围、边界及简单 Kotlin 文件名。")
        path = safe_path(str(parent/t["filename"]))
        if t["mode"] == "test_existing":
            _require(path in sources, "只可补测已核验的生产文件。")
        else:
            _require(t["mode"] == "implement", "不支持的开发模式。")
            outputs.append(path)
            new_sources.append(path)
        cls = Path(path).stem + "Test"
        test = safe_path(f"{test_root}/{package.replace('.', '/')}/{cls}.kt")
        outputs.append(test)
        ordered.append(dict(t, package=package, production_path=path, test_path=test, test_class=cls))
        done.add(t["id"])
    paths = [*sources, *frozen["tests"], *outputs]
    _require(len(set(p.casefold() for p in paths)) == len(paths), "任务间或历史文件路径冲突。")
    _require(len(new_sources)+len(sources) <= 24 and len(tasks)+len(frozen["tests"]) <= 24,
             "离线执行器单组生产文件和测试文件上限各为 24 份，请缩小范围。")
    enforce(frozen["standards"]["machine_rules"], paths)
    if outputs:
        _reserve(repo, pin["base_commit"], outputs)
    return ordered


def choose(rooms, frozen, repo, pin, out):
    docs = dict(acceptance=frozen["contract"]["acceptance"], summary=frozen["contract"].get("summary", ""),
                module=pin["module"], original_plan=frozen["plan"], draft=frozen["sources"],
                accepted_scope=frozen["prior_plan"], accepted_cases=[x["name"] for x in frozen["prior_cases"]],
                role_contract=GUIDE)
    for n in range(1, 4):
        plan = rooms.call("coordinator", docs, PLAN)
        save(out/f"proposal-{n}.json", plan)
        try:
            ordered = validate(plan, frozen, repo, pin)
        except WorkflowError as exc:
            if n == 3:
                raise
            docs.update(previous_plan=plan, format_feedback=str(exc))
        else:
            save(out/"plan.json", plan)
            return plan, ordered
