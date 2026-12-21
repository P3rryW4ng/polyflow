"""Order the common operations; adapters own execution and evidence formats."""
from dataclasses import dataclass, field

from common import WorkflowError, read, save, sha


class NotReproduced(WorkflowError):
    """The agreed tests actually ran and passed on the original."""


@dataclass
class Execution:
    mode: str
    steps: list = field(default_factory=list)
    regression: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.mode not in ("feature", "bugfix"):
            raise WorkflowError("未知的执行流程。")

    @property
    def reproduce_first(self):
        return self.mode == "bugfix"

    def prepare(self, develop, design_tests, baseline):
        if self.reproduce_first:
            suite = design_tests()
            result, observed = baseline(suite)
            expected = suite[1]
            if (result.get("errors", 0) or not expected
                    or any(observed.get(key) not in ("passed", "failed") for key in expected)):
                raise WorkflowError("基线未完整执行本单复现用例，不能开始开发。")
            failed = {k for k,v in observed.items() if v == "failed"}
            if not failed and result.get("status") == "passed":
                raise NotReproduced("原版已通过全部复现用例，未派发开发。")
            if result.get("status") != "tests_failed" or not failed.intersection(expected):
                raise WorkflowError("原版没有本单用例的明确断言失败，不能开始开发。")
            return develop(), suite, result
        return develop(), design_tests(), None

    def run(self, execute, out, rooms, meter, *, allow_retry):
        """Keep the first review and its bound artifacts intact before rework."""
        result = execute(execution=self)
        if not (allow_retry and result["status"] == "needs_changes" and
                result.get("failed_stage") != "checks" and (out/"review.json").is_file()):
            return result
        first = out/"attempts"/"01"
        first.mkdir(parents=True)
        feedback = read(out/"review.json")
        rooms.check(feedback)
        for name in ("developer.patch","tester.patch","change.patch","evidence.json","review.json","baseline","candidate"):
            (out/name).rename(first/name)
        prior = {"status":"needs_changes","review":"attempts/01/review.json"}
        for name in ("original", "review-context.json"):
            if (out/name).exists():
                (out/name).rename(first/name)
        if (first/"review-context.json").is_file():
            prior["review_context_sha256"] = sha((first/"review-context.json").read_bytes())
        save(first/"decision.json", result)
        rooms.review_rework = True
        if meter is not None:
            if result.get("review_passed") is True:
                meter.next_round("checks_rework")
            else:
                meter.next_round("review_rework", feedback=feedback)
        self.steps.append("review_rework")
        result = execute(feedback=feedback, execution=self)
        result["prior_attempt"] = prior
        return result
