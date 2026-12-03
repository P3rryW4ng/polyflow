"""Delivery scope for Android navigation requests, including mixed Views/Compose projects."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "adapters/android"))
from android_context import navigation_request, select_sources, ui_evidence
from android_engine import development_delivery, WorkflowError


MAIN = "app/src/main/"
SRC = MAIN + "java/com/sample/"
RES = MAIN + "res/layout/"
MANIFEST = MAIN + "AndroidManifest.xml"
ENTRY = SRC + "Launch.java"
TABS = SRC + "Tabs.java"
OTHER = SRC + "Guide.kt"
PAGE = RES + "shell.xml"
CHILD = RES + "button.xml"
EXTRA = RES + "footer.xml"
API = "app/PUBLIC-API.md"
DIRS = {"app": {"module_dir": "app"}}


def fixture():
    sources = {
        ENTRY: 'package com.sample; class Launch { void setup() { setContentView(R.layout.shell); Tabs.show(); } }',
        TABS: 'package com.sample; class Tabs { void show() {} }',
        OTHER: 'package com.sample\n@Composable fun DetailGuide() { Text("说明") }',
        PAGE: '<LinearLayout><include layout="@layout/button"/></LinearLayout>',
        CHILD: '<Button/>', EXTRA: '<TextView/>',
        MANIFEST: '<manifest xmlns:android="http://schemas.android.com/apk/res/android"><application>'
                  '<activity android:name=".Launch"><intent-filter>'
                  '<action android:name="android.intent.action.MAIN"/>'
                  '<category android:name="android.intent.category.LAUNCHER"/>'
                  '</intent-filter></activity></application></manifest>',
        API: "共享说明", "app/build.gradle": 'android { namespace = "com.sample" }',
    }
    return {name: (value.encode(), False) for name, value in sources.items()}


def select(data, text="新增收藏 Tab", mode="auto"):
    eligible = [p for p in data if p.startswith((SRC, RES))]
    return select_sources(data, eligible, ["app"], text, mode)


class Broker:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.sent = []

    def call(self, role, args, schema, model, mode, report):
        self.sent.append(deepcopy(args))
        reply = next(self.replies)
        assert set(reply) == set(schema["required"])
        return reply


def develop(data, broker):
    report = {}
    changed = development_delivery(broker, data, [MAIN+"java", MAIN+"res"], [API], DIRS, {},
                                   "新增收藏 Tab", "model", "fixture", report)
    return changed, report["developer_context"]


class AndroidContextTest(unittest.TestCase):
    def test_real_xml_references_and_includes_without_disconnected_compose(self):
        files = fixture()
        selection = select(files)
        self.assertEqual(selection["mode"], "entry")
        self.assertEqual(selection["entry"], ENTRY)
        self.assertEqual(set(selection["production_files"]), {ENTRY, TABS, PAGE, CHILD})
        self.assertIn({"from": PAGE, "to": CHILD}, selection["edges"])
        self.assertEqual(select(files, mode="full")["mode"], "full")

    def test_compose_launcher_follows_top_level_function_in_differently_named_file(self):
        files = fixture()
        launcher = SRC + "Launch.kt"
        del files[ENTRY]
        files[launcher] = (b"""package com.sample
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent

class Launch : ComponentActivity() {
    override fun onCreate(state: Bundle?) {
        super.onCreate(state)
        setContent { Home() }
    }
}
""", False)
        files[OTHER] = (b"""package com.sample
import androidx.compose.runtime.Composable
import androidx.compose.material3.NavigationBar

@Composable fun Home() { NavigationBar {} }
""", False)
        self.assertEqual(set(select(files)["production_files"]), {launcher, OTHER})

    def test_only_clear_single_entry_intent_is_reduced(self):
        for title in ("新增收藏 Tab", "请在首页导航中增加一个新的收藏选项卡", "Add a Favorites tab to the home screen"):
            self.assertTrue(navigation_request(title), title)
        for title in ("给订单详情增加支付 Tab", "调整设置里的通知 Tab", "新增收藏 Tab，并修改阅读指南文案",
                      "show tablets", "database table", "新增详情中的评价 Tab", "Add a favorites tab on settings"):
            self.assertFalse(navigation_request(title), title)

    def test_launch_screen_contains_no_navigation_even_when_a_secondary_screen_does(self):
        data = fixture()
        data[ENTRY] = (b"package com.sample; class Launch { Object onCreate() { return mutableStateOf(editable, stable); }}", False)
        data[OTHER] = (b"package com.sample\n@Composable fun Payment() { TabRow {} }", False)
        self.assertEqual(select(data)["mode"], "full")

    def test_secondary_tab_host_ambiguous_for_bare_title(self):
        data = fixture()
        data[OTHER] = (b"package com.sample\nimport androidx.compose.runtime.Composable\n@Composable fun Guide() { TabRow {} }", False)
        self.assertEqual(select(data)["mode"], "full")
        self.assertEqual(select(data, "在首页新增收藏 Tab")["mode"], "entry")
        data[OTHER] = (b"package com.sample\n// TabRow only in a comment", False)
        self.assertEqual(select(data)["mode"], "entry")

    def test_layout_dispatch_through_unavailable_navigation_graph_or_menu_retains_full(self):
        for reference in ("@navigation/root", "@menu/main_tabs"):
            data = fixture()
            data[PAGE] = (f'<FragmentContainerView xmlns:app="urn:example" app:resource="{reference}"/>'.encode(), False)
            self.assertEqual(select(data)["mode"], "full")

    def test_stack_inventory_uses_real_compose_import_and_call_not_comments(self):
        files = fixture()
        kotlin = SRC + "Example.kt"
        literal = SRC + "Literal.kt"
        misleading = "import androidx.compose.runtime.Composable\n@Composable fun Guide() {}"
        files[kotlin] = (("/* " + misleading + " */").encode(), False)
        files[literal] = (('val sample = """' + misleading + '"""').encode(),False)
        files[OTHER] = (("package com.sample\n" + misleading).encode(),False)
        inventory = ui_evidence(files, sorted([OTHER, kotlin, literal, PAGE, CHILD]))
        self.assertEqual(inventory["compose_sources"], [OTHER])
        self.assertEqual(set(inventory["xml_layouts"]), {PAGE, CHILD})

    def test_named_other_screen_ambiguous_or_missing_launcher_and_dynamic_route_keep_full_set(self):
        original = fixture()
        for request in ("在设置页新增收藏 Tab", "给 SettingsScreen 增加收藏 Tab", "调整归档页面"):
            self.assertEqual(select(original, request)["mode"], "full")
        code_only = {k:v for k,v in original.items() if not k.startswith(RES)}
        self.assertEqual(select(code_only)["mode"], "full")
        eligible = [p for p in original if p.startswith((SRC, RES))]
        for spec in ("在设置页面中添加收藏 Tab", "将收藏 Tab 添加到设置页", "Add a Favorites tab on the Settings page"):
            self.assertEqual(select_sources(original, eligible, ["app"], "新增收藏 Tab", "auto", spec)["mode"], "full")
            broker = Broker([{"files": [{"path": OTHER, "content": "package com.sample; class Payment {}"}]}])
            report = {}
            development_delivery(broker, original, [MAIN+"java", MAIN+"res"], [API], DIRS,
                                 {"developer_context_request": "新增收藏 Tab"}, "新增收藏 Tab", "model",
                                 "fixture", report, acceptance=[spec])
            self.assertEqual(report["developer_context"]["mode"], "full")
        activity = original[MANIFEST][0].split(b"<application>")[1].split(b"</application>")[0]
        for modified in (
                {MANIFEST: (b'<manifest/>', False)},
                {MANIFEST: (original[MANIFEST][0].replace(b"</application>", activity + b"</application>"), False)},
                {MAIN.replace("/main/", "/debug/")+"AndroidManifest.xml": (b'<manifest/>',False)},
                {ENTRY: (b'package com.sample; class Launch { int tabs() { return getIdentifier(foo); } }',False)},
                {SRC+"Other.java": (b'package another; class Tabs {}',False)}):
            with self.subTest(modified=sorted(modified)):
                self.assertEqual(select({**original, **modified})["mode"], "full")

    def test_targeted_reread_only_sends_requested_body_and_counts_both_deliveries(self):
        data = fixture()
        repair = {"path": OTHER, "content": "package com.sample\nfun Guide() {}"}
        broker = Broker([{"files": [], "read_more": [OTHER], "decision": "补读条目"},
                         {"files": [repair], "decision": "使用现有导航"}])
        changed, receipt = develop(data, broker)
        self.assertEqual(set(changed), {OTHER})
        self.assertNotIn(OTHER, broker.sent[0]["production_sources"])
        self.assertIn(OTHER, broker.sent[0]["source_selection"]["available_files"])
        self.assertEqual(broker.sent[1]["production_sources"][OTHER], data[OTHER][0].decode())
        self.assertNotIn(EXTRA, broker.sent[1]["production_sources"])
        self.assertEqual(receipt["name_only_files"], [EXTRA])
        for sent, logged in zip(broker.sent, receipt["deliveries"]):
            bodies = sent["production_sources"]
            self.assertEqual(set(logged["production_files"]), set(bodies))
            self.assertEqual(logged["production_bytes"], sum(len(v.encode()) for v in bodies.values()))
        self.assertEqual(receipt["total_production_bytes"], sum(i["production_bytes"] for i in receipt["deliveries"]))
        self.assertEqual(receipt["decision"], "使用现有导航")

    def test_private_or_undelivered_path_never_read_or_overwritten(self):
        data = fixture()
        for reply in ({"files": [], "decision": "更多", "read_more": ["../../private.md"]},
                      {"files": [{"path": OTHER, "content": "replacement"}], "decision": "确定", "read_more":[]},
                      {"files": [], "decision": "更多", "read_more": [MANIFEST]}):
            with self.subTest(reply=reply), self.assertRaises(WorkflowError):
                develop(data, Broker([reply]))
