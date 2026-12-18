"""Built-in role guidance. A strategy sees only the permitted explanation field."""
from dataclasses import dataclass
from typing import Callable

from common import ROLES, WorkflowError


DEFAULT = "default-v1"


def _default(explanation_field):
    return ""


def _impact(explanation_field):
    guidance = (
        "先依据已提供的导入、调用和验收引文，分别核对哪些调用方应改变，哪些应维持原行为。"
        "比较复用已有规则和增加专用入口各自的影响。若引入新入口，核对未来调用方选错入口的后果。"
        "避免根据未提供的代码猜测调用关系。"
    )
    if explanation_field:
        guidance += (
            f"在已有的 {explanation_field} 字段简述选择，引用具体调用与行为。"
            "说明新增维护成本，区分代码推断和已有实测。"
        )
    return guidance


def _generalize(_field):
    return (
        "从具体漏检或待验收行为提炼共同规则，区分不变量、入口差异和有依据的例外。"
        "根据已提供的契约、公开接口和原用例，自行找出承担相同职责的调用方。"
        "交叉检查各调用方与适用输入域，包括边界、常规区间和有代表性的非示例值。"
        "逐项核对旧断言是否真的能排除违反规则却碰巧输出正确的实现。"
        "对漏项优先用共享的参数化测试验证规则，适合枚举时用有界、确定性的样本覆盖一段范围。"
        "让失败能定位到具体调用方和输入，测试方法关联实际覆盖的验收编号。"
        "保留各入口自己的预期，不把单个例子推广成缺乏依据的业务要求，不限定等价实现。"
    )


@dataclass(frozen=True)
class Strategy:
    role: str
    id: str
    guidance: Callable[[str], str]


_REGISTRY = {
    **{(role, DEFAULT): Strategy(role, DEFAULT, _default) for role in ROLES},
    ("developer", "impact-v1"): Strategy("developer", "impact-v1", _impact),
    ("tester", "generalize-v1"): Strategy("tester", "generalize-v1", _generalize),
}


def available(role):
    if role not in ROLES:
        raise WorkflowError("未知岗位。")
    return [key for owner, key in _REGISTRY if owner == role]


def resolve(role, key):
    if not isinstance(key, str) or key not in available(role):
        raise WorkflowError("该岗位没有登记此策略。")
    return _REGISTRY[role, key]
