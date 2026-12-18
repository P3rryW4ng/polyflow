"""Offline comparison of one delivery plan under two worker limits."""
import argparse
from pathlib import Path
import sys
import tempfile
import time
from unittest.mock import patch
import uuid

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from archive_job import job_lock
from common import ROLES, git, sha
from dual_subtasks import run_dual_subtasks
from job_usage import JobMeter, initial, summary
import managed_worktrees


TASKS = {
    "A": ("label", "公共配送函数在零天时返回今天发货。", "今天发货"),
    "B": ("listing", "订单列表使用公共配送函数，保留列表前缀。", "列表｜今天发货"),
    "C": ("detail", "订单详情使用公共配送函数，保留详情前缀。", "详情｜今天发货"),
}
REQUEST = "".join(text for _, text, _ in TASKS.values())
SOURCE = "src/dispatch"


def _baseline():
    return {
        "pyproject.toml": '[project]\nname="dispatch"\nversion="1.0"\ndependencies=[]\n',
        f"{SOURCE}/__init__.py": "",
        f"{SOURCE}/label.py": 'def render(days):\n    return f"{days} 天后发货"\n',
        f"{SOURCE}/listing.py": 'def render(days):\n    return f"列表｜{days} 天后发货"\n',
        f"{SOURCE}/detail.py": 'def render(days):\n    return f"详情｜{days} 天后发货"\n',
        "tests/test_existing.py": (
            "import unittest\nfrom dispatch import label, listing, detail\n\n"
            "class Existing(unittest.TestCase):\n"
            "    def test_three_days(self):\n"
            "        self.assertEqual(label.render(3), '3 天后发货')\n"
            "        self.assertEqual(listing.render(3), '列表｜3 天后发货')\n"
            "        self.assertEqual(detail.render(3), '详情｜3 天后发货')\n"),
        "integration/test_delivery.py": (
            "import unittest\nfrom dispatch import listing, detail\n\n"
            "class Delivery(unittest.TestCase):\n"
            "    def test_both_pages(self):\n"
            "        self.assertEqual((listing.render(0), detail.render(0)), "
            "('列表｜今天发货', '详情｜今天发货'))\n"),
    }


def _implementation(key):
    if key == "A":
        return 'def render(days):\n    return "今天发货" if days == 0 else f"{days} 天后发货"\n'
    prefix = {"B": "列表", "C": "详情"}[key]
    return ("from dispatch.label import render as shipping_label\n\n"
            f'def render(days):\n    return "{prefix}｜" + shipping_label(days)\n')


class Fixture:
    """One synthetic Git baseline. Every run gets a distinct job, not a fresh baseline."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.repo = self.root / "project"
        self.repo.mkdir()
        self.config = {"workspace": str(self.repo), "input_root": str(self.repo),
                       "roles": {role: {"backend": "codex", "model": "fixture"} for role in ROLES}}
        for name, text in _baseline().items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        git(self.repo, "init", "-q", "--template=")
        git(self.repo, "add", "--", ".")
        git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "-c", "commit.gpgSign=false", "commit", "-qm", "Synthetic delivery baseline")
        self.base = self.rev("HEAD")

    def rev(self, name):
        return git(self.repo, "rev-parse", name).stdout.decode().strip()

    def job(self):
        job = self.root / "state" / "jobs" / str(uuid.uuid4())
        job.mkdir(parents=True)
        return job

    def model(self, backend, model, role, payload, schema):
        # No invented provider usage. The worker must expose missing token receipts.
        receipt = {"model": model, "thread_id": str(uuid.uuid4())}
        if role == "coordinator":
            return {"tasks": [
                {"id": key, "title": feature, "depends_on": [] if key == "A" else ["A"],
                 "dependency_reason": "" if key == "A" else "依赖公共配送规则。",
                 "acceptance": [{"id": key, "verification": "test", "verification_hint": text,
                                 "evidence": [{"ref": "chat", "quote": text, "heading_path": []}]}]}
                for key, (feature, text, _) in TASKS.items()], "questions": []}, receipt
        if role == "reviewer":
            regression = payload["test_evidence"]["regression"]
            if regression["commit"] != payload["commit"] or regression["status"] != "passed":
                raise AssertionError("Review needs the exact regression commit")
            return {**{k: payload[k] for k in ("commit", "change_id", "evidence_id")},
                    "approved": True, "standards_met": True, "reason": "Both pages verified.",
                    "test_brief": [], "read_more": [],
                    "maintenance_cost": {"status": "不适用", "explanation": "One shared rule.",
                                         "code_evidence": [], "observed": [], "inferred": []},
                    "checks": [{"id": key, "passed": True, "reason": "Test passed on the final commit."}
                               for key in TASKS]}, receipt
        feature = payload["contract"]["summary"]
        key = next(k for k, task in TASKS.items() if task[0] == feature)
        if role == "developer":
            return {"files": [{"path": f"{SOURCE}/{feature}.py", "content": _implementation(key)}]}, receipt
        if role != "tester" or "sources" in payload or "diff" in payload:
            raise AssertionError("Unexpected role or private implementation input")
        path = f"tests/test_{feature}.py"
        test = (f"import unittest\nfrom dispatch.{feature} import render\n\n"
                "class Behavior(unittest.TestCase):\n"
                f"    def test_zero(self):\n        self.assertEqual(render(0), {TASKS[key][2]!r})\n")
        return {"files": [{"path": path, "content": test}],
                "cases": [{"source": path, "method_name": "test_zero", "acceptance_ids": [key]}]}, receipt

    def run(self, job, concurrency, *, model=None):
        raw = initial()
        meter = JobMeter(raw, lambda: None)
        started = time.monotonic_ns()
        with patch("providers.call_role", side_effect=model or self.model):
            result = run_dual_subtasks(job, self.config, REQUEST, [], concurrency, graph=True, meter=meter)
        elapsed_ns = time.monotonic_ns() - started
        meter.finish()
        usage = summary({"state": "finished", "_meter": raw, "result": result}, details=True)
        return result, usage, elapsed_ns


def _check(condition, detail):
    if not condition:
        raise AssertionError(detail)


def _retire(sample, job, release):
    """Exercise the resource API on only this temporary job, without archiving it."""
    with job_lock(job):
        preview = managed_worktrees.preview(job, sample.config, release)
        removed = managed_worktrees.cleanup(job, sample.config, release)
    by_key = {r["key"]: r["action"] for r in preview}
    retired = {r["key"]: r["action"] for r in removed}
    _check(by_key and set(by_key.values()) == {"remove"}, preview)
    _check(retired == dict.fromkeys(by_key, "removed"), removed)
    _check(all(not Path(r["path"]).exists() for r in removed), removed)
    return {"preview": by_key, "result": retired}


def measure(sample, concurrency):
    job = sample.job()
    result, usage, elapsed = sample.run(job, concurrency)
    _check(result["status"] == "dual_subtasks_passed", result)
    steps = result["steps"]
    _check([s["id"] for s in steps] == ["A", "B", "C"], steps)
    first, second, third = (s["commit"] for s in steps)
    commit = result["final_commit"]
    regression = result["final_regression"]
    review = result["review"]
    _check(commit == regression["commit"] == review["commit"] == sample.rev(result["branch"]), "Wrong commit")
    _check(review["approved"] and review["evidence_id"] == result["evidence_id"], "Wrong review")
    _check(regression["status"] == "passed" and not regression["missing_cases"], "Missing regression cases")
    _check(sample.rev(first + "^") == sample.base and sample.rev(second + "^") == sample.rev(third + "^") == first,
           "B and C must each test their changes on A")
    _check({sample.rev(commit + "^1"), sample.rev(commit + "^2")} == {second, third}, "Wrong merge parents")
    _check(sample.rev("HEAD") == sample.base and not git(sample.repo, "status", "--porcelain").stdout,
           "The source workspace changed")
    _check(usage["total"]["total_tokens"] is None, "The fixture cannot measure model tokens")
    diff = git(sample.repo, "diff", "--no-ext-diff", "--no-textconv", sample.base, commit, "--").stdout
    return {
        "run_id": job.name, "concurrency": concurrency, "base": sample.base, "status": result["status"],
        "elapsed_ns": elapsed, "usage": usage, "rework_rounds": result["rework_rounds"],
        "technical_retries": result["technical_retries"], "plan_digest": result["plan_digest"],
        "steps": [{k: v for k, v in step.items() if k in ("id", "status", "parent_commit", "commit",
                   "started_at", "ended_at", "tests", "evidence_id")} for step in steps],
        "commit": commit, "tree": sample.rev(commit + "^{tree}"), "diff_sha256": sha(diff),
        "regression": regression, "review": review, "evidence_id": result["evidence_id"],
        "worktrees": _retire(sample, job, commit),
    }


def compare():
    with tempfile.TemporaryDirectory(prefix="polyflow-graph-") as temp:
        sample = Fixture(temp)
        serial, parallel = (measure(sample, n) for n in (1, 2))
        for key in ("base", "plan_digest", "tree", "diff_sha256"):
            _check(serial[key] == parallel[key], f"Unequal {key}")
        _check(git(sample.repo, "worktree", "list", "--porcelain").stdout.count(b"worktree ") == 1,
               "A registered checkout remained")
        return {"request": REQUEST, "model": "fixture", "serial": serial, "parallel": parallel,
                "serial_over_parallel": serial["elapsed_ns"] / parallel["elapsed_ns"]}


if __name__ == "__main__":
    import json

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="Write a new JSON report in an existing directory")
    args = parser.parse_args()
    report = compare()
    if args.report:
        with args.report.open("x", encoding="utf-8") as stream:
            json.dump(report, stream, indent=2, ensure_ascii=False)
    for mode in ("serial", "parallel"):
        row = report[mode]
        print(f"{mode} {row['elapsed_ns'] / 1e9:.3f}s, {row['usage']['total']['calls']} fixture calls, "
              f"{row['regression']['executed']} regression cases, {row['commit']}")
    print("Same tree", report["serial"]["tree"])
