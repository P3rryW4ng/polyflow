"""Public synthetic logistics inputs and deterministic role deliveries."""
from pathlib import Path
import shutil
import uuid

from common import git


TITLE = ("发货天数为整数 0 时，dispatch.labels.shipping_label 返回「今天发货」，其他输入沿用原有行为。"
         "dispatch.packages.package_label 在包裹数为 0 时返回「待打包」，正数 N 返回「共 N 个包裹」。"
         "两个接口供调用方分别取用。")
CARD = "发货天数为整数 0 时，卡片提示今天发货；包裹数为 0 时，卡片提示待打包；同时命中时只能显示一条。"
QUESTION = "订单今天发货，而且包裹数为 0，卡片应显示『今天发货』还是『待打包』？"
ANSWERS = {"priority-shipping": "今天发货优先", "priority-package": "待打包优先"}
CASES = ("shared-tests", "dependency", "dependency-fails", "content-conflict",
         "conflict-loses-shipping", "conflict-loses-package", *ANSWERS)
BASE_TEXT = 'LABELS = {"expired": "已过期"}\n'
SHIPPING_TEXT = 'LABELS = {"expired": "已过期", "shipping_today": "今天发货"}\n'
PACKAGE_TEXT = 'LABELS = {"expired": "已过期", "package_waiting": "待打包"}\n'
RESOLVED_TEXT = 'LABELS = {"expired": "已过期", "shipping_today": "今天发货", "package_waiting": "待打包"}\n'
PACKAGE_CASE = '''def test_package_for_counts(self):
    try:
        from dispatch.packages import package_label
    except ModuleNotFoundError as error:
        if error.name != "dispatch.packages":
            raise
        self.fail("缺少 package_label")
    self.assertEqual(package_label(0), "待打包")
    self.assertEqual(package_label(3), "共 3 个包裹")
'''
SHIPPING_CASE = '''def test_integer_zero_ships_today(self):
    self.assertEqual(shipping_label(0), "今天发货")
'''
CARD_CASE = '''def test_card_priority(self):
    try:
        from dispatch.card import notice
    except ModuleNotFoundError as error:
        if error.name != "dispatch.card":
            raise
        self.fail("缺少卡片提示接口")
    self.assertEqual(notice(0, 0), {expected!r})
    self.assertEqual(notice(0, 3), "今天发货")
    self.assertEqual(notice(2, 0), "待打包")
'''
INTEGRATION = '''import unittest
from dispatch.labels import shipping_label
from dispatch.packages import package_label

class DeliveryAcceptance(unittest.TestCase):
    def test_both_interfaces(self):
        self.assertEqual((shipping_label(0), package_label(0), package_label(3)),
                         ("今天发货", "待打包", "共 3 个包裹"))
        self.assertEqual((shipping_label(False), shipping_label(0.0)), ("False 天后", "0.0 天后"))
'''
INTEGRATION_CARD = '''
    def test_card_rules(self):
        from dispatch.card import notice
        self.assertEqual((notice(0, 0), notice(0, 3), notice(2, 0)),
                         ({expected!r}, "今天发货", "待打包"))
'''


def is_conflict(name):
    return name == "content-conflict" or name.startswith("conflict-loses-")


def priority_text(name):
    return "今天发货" if name == "priority-shipping" else "待打包"


def seed(tool_root, repo, inputs, name):
    shutil.copytree(tool_root / "sample-project", repo, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    inputs.mkdir()
    (repo / "integration").mkdir()
    check = INTEGRATION
    if name in ANSWERS:
        (inputs / "card.txt").write_text(CARD, encoding="utf-8")
        check += INTEGRATION_CARD.format(expected=priority_text(name))
    (repo / "integration/test_delivery.py").write_text(check, encoding="utf-8")
    if name == "shared-tests":
        path = repo / "tests/test_labels.py"
        with path.open("a", encoding="utf-8") as f:
            f.write("\n\nclass PackageLabelTests(unittest.TestCase):\n"
                    "    def test_dispatch_package_namespace(self):\n"
                    "        import dispatch\n"
                    "        self.assertEqual(dispatch.__name__, 'dispatch')\n")
    if name.startswith("dependency"):
        (repo / "QUALITY.md").write_text("本项目要求物流提示文案共用 dispatch.text.render_label 渲染入口。\n", encoding="utf-8")
    if is_conflict(name):
        (repo / "src/dispatch/text.py").write_text(BASE_TEXT, encoding="utf-8")
        (repo / "QUALITY.md").write_text("静态物流文案集中在 dispatch.text.LABELS。发货提示和包裹提示是独立接口。\n", encoding="utf-8")
    git(repo, "init", "-q", "--template=")
    git(repo, "add", "--", ".")
    git(repo, "-c", "user.name=Polyflow Example", "-c", "user.email=polyflow@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-qm", "Freeze logistics fixture and integrated acceptance")
    return git(repo, "rev-parse", "HEAD").stdout.decode().strip()


def acceptance(ident, quote, hint, ref="chat"):
    return {"id": ident, "verification": "test", "verification_hint": hint,
            "evidence": [{"ref": ref, "quote": quote, "heading_path": []}]}


def split(payload, name):
    docs = payload["requirement_sources"]
    answer = [doc for doc in docs if doc["name"].startswith("用户答复 ")]
    if name in ANSWERS and not answer:
        return {"tasks": [], "questions": [QUESTION]}
    a = acceptance("A1", TITLE.split("。")[0] + "。", "整数零返回今天发货，原有输入不变。")
    b = [acceptance("B1", TITLE.split("。")[1] + "。", "包裹数 0 返回待打包，3 返回共 3 个包裹。")]
    if answer:
        assert payload["prior_questions"] == [QUESTION]
        rule_doc = next(doc for doc in docs if doc["name"] == "card.txt")
        rule = rule_doc["segments"][0]
        choice = answer[0]["segments"][0]
        assert choice["text"] == ANSWERS[name]
        row = acceptance("B2", CARD, f"同时命中时显示{priority_text(name)}，单独命中时显示对应提示。", rule["id"])
        row["evidence"].append({"ref": choice["id"], "quote": choice["text"], "heading_path": []})
        b.append(row)
    tasks = [{"id": key, "title": title, "acceptance": rules, "depends_on": [], "dependency_reason": ""}
             for key, title, rules in (("A", "发货提示", [a]), ("B", "包裹提示", b))]
    return {"tasks": tasks, "questions": []}


def files(*entries):
    return {"files": [{"path": name, "content": content} for name, content in entries]}


def developer(name, payload):
    if "git_conflicts" in payload:
        assert "private_note" in payload and len(payload["branch_diffs"]) == 2
        repaired = {"conflict-loses-shipping": PACKAGE_TEXT, "conflict-loses-package": SHIPPING_TEXT}.get(name, RESOLVED_TEXT)
        return files(("src/dispatch/text.py", repaired))
    if payload["contract"]["summary"] == "发货提示":
        source = payload["sources"]["src/dispatch/labels.py"]
        extra = []
        expression = '"今天发货"'
        if name.startswith("dependency"):
            source = "from dispatch.text import render_label\n\n" + source
            expression = 'render_label("今天发货")'
            extra.append(("src/dispatch/text.py", "def render_label(text: str) -> str:\n    return text\n"))
        elif is_conflict(name):
            source = "from dispatch.text import LABELS\n\n" + source
            expression = 'LABELS["shipping_today"]'
            extra.append(("src/dispatch/text.py", SHIPPING_TEXT))
        source = source.replace("    if days < 0:", f"    if type(days) is int and days == 0:\n        return {expression}\n    if days < 0:")
        return files(("src/dispatch/labels.py", source), *extra)
    wait = '"待打包"'
    positive = 'f"共 {count} 个包裹"'
    imports = ""
    extra = []
    if name.startswith("dependency"):
        imports = "from dispatch.text import render_label\n\n\n"
        wait = f"render_label({wait})"
        if name == "dependency-fails":
            positive = 'f"共 {count + 1} 个包裹"'
        positive = f"render_label({positive})"
    elif is_conflict(name):
        imports = "from dispatch.text import LABELS\n\n\n"
        wait = 'LABELS["package_waiting"]'
        extra.append(("src/dispatch/text.py", PACKAGE_TEXT))
    if name in ANSWERS:
        other = '    if count == 0:\n        return "待打包"\n'
        ship = '    if type(days) is int and days == 0:\n        return "今天发货"\n'
        ordered = ship + other if name == "priority-shipping" else other + ship
        extra.append(("src/dispatch/card.py", "def notice(days, count):\n" + ordered + "    return None\n"))
    source = imports + f"def package_label(count: int) -> str:\n    if count == 0:\n        return {wait}\n    return {positive}\n"
    return files(("src/dispatch/packages.py", source), *extra)


def indent(source):
    return "".join("    " + line for line in source.splitlines(keepends=True))


def tester(name, payload):
    assert "sources" not in payload and "branch_diffs" not in payload and "conflict_files" not in payload
    if "retained_tests" in payload:
        return {"cases": [{"source": c["source"], "method_name": c["method"], "acceptance_ids": c["acceptance_ids"]}
                          for c in payload["declared_cases"]]}
    if payload["contract"]["summary"] not in {"发货提示", "包裹提示"}:
        path = "tests/test_resolved_delivery.py"
        content = INTEGRATION
        ids = [("test_both_interfaces", ["A1", "B1"])]
    elif payload["contract"]["summary"] == "发货提示":
        path = "tests/test_labels.py" if name == "shared-tests" else "tests/test_shipping_zero.py"
        if name == "shared-tests":
            content = payload["existing_tests"][path].replace("class ShippingLabelTests(unittest.TestCase):\n",
                "class ShippingLabelTests(unittest.TestCase):\n" + indent(SHIPPING_CASE) + "\n")
        else:
            content = "import unittest\nfrom dispatch.labels import shipping_label\n\nclass ShippingZero(unittest.TestCase):\n" + indent(SHIPPING_CASE)
        ids = [("test_integer_zero_ships_today", ["A1"])]
    else:
        path = "tests/test_labels.py" if name == "shared-tests" else "tests/test_packages_new.py"
        content = (payload["existing_tests"][path] + "\n" if name == "shared-tests"
                   else "import unittest\n\nclass PackageLabels(unittest.TestCase):\n") + indent(PACKAGE_CASE)
        ids = [("test_package_for_counts", ["B1"])]
        if name in ANSWERS:
            content += "\n" + indent(CARD_CASE.format(expected=priority_text(name)))
            ids.append(("test_card_priority", ["B2"]))
    return {**files((path, content)), "cases": [{"source": path, "method_name": method, "acceptance_ids": links}
                                              for method, links in ids]}


def reviewer(payload):
    evidence = payload["test_evidence"]
    assert payload["commit"] == evidence["regression"]["commit"] == evidence["candidate_commit"]
    assert evidence["regression"]["status"] == "passed"
    if evidence["regression"]["integration_test"]["cases"][-1]["method_name"] == "test_card_rules":
        choices = [doc for doc in payload["requirement_sources"] if doc["name"].startswith("用户答复 ")]
        assert len(choices) == 1
        assert any(item["quote"] == choices[0]["segments"][0]["text"]
                   for row in payload["contract"]["acceptance"] for item in row["evidence"])
    return {**{key: payload[key] for key in ("commit", "change_id", "evidence_id")},
            "approved": True, "standards_met": True, "read_more": [], "test_brief": [],
            "maintenance_cost": {"status": "不适用", "explanation": "此替身只复核集成行为。",
                                 "code_evidence": [], "observed": [], "inferred": []},
            "reason": "替身评审已核对集成提交、回归证据与需求来源。",
            "checks": [{"id": c["id"], "passed": True, "reason": "替身核对同提交回归通过。"}
                       for c in payload["contract"]["acceptance"]]}


def fixture_role(name, role, payload):
    if role == "coordinator":
        data = split(payload, name)
    elif role == "developer":
        data = developer(name, payload)
    elif role == "tester":
        data = tester(name, payload)
    else:
        data = reviewer(payload)
    return data, {"model": "fixture", "model_source": "synthetic_fixture", "thread_id": uuid.uuid4().hex, "usage": None}
