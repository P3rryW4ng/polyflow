"""Cross-module discovery over a synthetic Git tree, with no Android project or model calls."""
from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from android_entry_discovery import discover
from common import WorkflowError, git, materialize, sha

APP = "panel/src/main/kotlin"
TEST = "panel/src/test/kotlin"
LIB = "domain/src/main/java"
BUILD = "panel/build.gradle.kts"
SCREEN = APP + "/demo/PanelScreen.kt"
MODEL = APP + "/demo/PanelViewModel.kt"
DEPENDENCY = 'implementation(project(":domain"))'
EXPR = "panel.summary.takeIf { panel.selected == panel.city }"
UPDATE = "it.copy(changes = received)"
LABEL = "if (hint != null) hint else caption"
CALL = """    DetailRow(
        caption = panel.city,
        hint = panel.summary.takeIf { panel.selected == panel.city },
        onClick = callback,
    )"""
FILES = {
    BUILD: "dependencies {\n    " + DEPENDENCY + "\n}\n",
    SCREEN: """package sample.ui

@Composable
fun PanelScreen(
    callback: () -> Unit,
    model: PanelViewModel = hiltViewModel(),
) {
    val panel by model.viewState.collectAsStateWithLifecycle()
    PanelContent(
        panel = panel,
        callback = callback,
    )
}

@Composable
private fun PanelContent(
    panel: Panel,
    callback: () -> Unit,
) {
""" + CALL + """
}

@Composable
private fun DetailRow(
    caption: String,
    hint: String?,
    onClick: () -> Unit,
) {
    Text(
        text = if (hint != null) hint else caption,
    )
}
""",
    MODEL: """package sample.ui

data class Panel(
    val city: String = "",
    val selected: String = "",
    val summary: String = "",
    val changes: List<String> = emptyList(),
)

class PanelViewModel {
    private val _state = MutableStateFlow(Panel())
    val viewState: StateFlow<Panel> = _state.asStateFlow()

    private fun apply(result: Result) {
        when (result) {
            is Result.Success -> {
                val received = result.history
                _state.update { it.copy(changes = received) }
            }
            else -> Unit
        }
    }
}
""",
}
FROZEN = {
    "prior_plan": {"coverage": [
        {"id": "P1", "category": "integration"}, {"id": "P2", "category": "backend"}]},
    "contract": {"acceptance": [
        {"id": "P1", "check": "PanelViewModel 的页面保留已选城市的摘要"},
        {"id": "P2", "check": "PanelViewModel 仍等待接口"}]},
    "model": {"projects": [
        {"path": ":domain", "directory": "domain", "dependencies": [], "android": True,
         "sources": {"main": [LIB]}},
        {"path": ":panel", "directory": "panel", "dependencies": [":domain"], "android": True,
         "sources": {"main": [APP], "test": [TEST]}},
    ]},
}


class EntryDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "--template=")
        self.frozen = deepcopy(FROZEN)
        self.pin = dict(module=":domain", integration_count=1, base_commit=self.snapshot())

    def snapshot(self, override=None):
        files = {**FILES, **(override or {})}
        materialize(self.repo, {p: (s.encode(), False) for p, s in files.items()})
        git(self.repo, "add", "--", ".")
        return git(self.repo, "write-tree").stdout.decode().strip()

    def run_discovery(self, override=None):
        pin = dict(self.pin, base_commit=self.snapshot(override)) if override else self.pin
        return discover(self.repo, self.frozen, pin)

    def test_tracks_verified_dependency_state_collection_argument_and_render(self):
        (self.repo / SCREEN).write_text("local change")
        result = self.run_discovery()
        self.assertEqual(set(result["criteria"]), {"P1"})
        self.assertEqual(result["inspected"], [dict(
            module=":panel", screen=SCREEN, state_path=MODEL, symbol="PanelViewModel")])
        item, = result["candidates"]
        expected = dict(module=":panel", screen=SCREEN, state_path=MODEL, symbol="PanelViewModel",
                        focus_id="P1", entry="PanelScreen", host="PanelContent", package="sample.ui",
                        state_name="Panel", row="DetailRow", arg="hint", row_call=CALL, expr=EXPR,
                        render=LABEL, field="changes", incoming="received", update=UPDATE,
                        build=BUILD, dependency=DEPENDENCY, test_root=TEST,
                        library_roots=[LIB], consumer_roots=[APP],
                        originals={p: sha(s.encode()) for p, s in FILES.items()})
        for key, value in expected.items():
            self.assertEqual(item[key], value, key)
        self.assertIn(UPDATE, item["update_context"])
        for path, key, snippet in ((SCREEN, "line", EXPR), (SCREEN, "render_line", LABEL),
                                   (MODEL, "update_line", UPDATE)):
            self.assertIn(snippet, FILES[path].splitlines()[item[key] - 1])

    def test_requires_dependency_in_both_graph_and_build_script(self):
        with self.assertRaises(WorkflowError):
            self.run_discovery({BUILD: FILES[BUILD].replace(":domain", ":domainFake")})
        self.frozen["model"]["projects"][1]["dependencies"] = []
        with self.assertRaises(WorkflowError):
            self.run_discovery()

    def test_source_excerpts_keep_literals_and_comments_from_real_owner(self):
        label = 'if (hint != null) "[$hint]" else "($caption)"'
        declaration = """@HiltViewModel
class PanelViewModel @Inject constructor(
    private val store: Store,
) : ViewModel() {"""
        comment = '                // Keep this source fragment: "}"'
        model = FILES[MODEL].replace("class PanelViewModel {", declaration)
        model = model.replace("                val received", comment + "\n                val received")
        screen = FILES[SCREEN].replace(LABEL, label)
        candidate, = self.run_discovery({MODEL: model, SCREEN: screen})["candidates"]
        self.assertEqual(candidate["render"], label)
        self.assertIn(comment, candidate["update_context"])

    def test_missing_or_ambiguous_acceptance_does_not_select_an_entry(self):
        self.pin["integration_count"] = 2
        with self.assertRaises(WorkflowError):
            self.run_discovery()
        self.frozen["prior_plan"]["coverage"][1]["category"] = "integration"
        with self.assertRaises(WorkflowError):
            self.run_discovery()

    def test_multiple_possible_states_or_updates_rejected(self):
        for path, line in (
            (MODEL, "    val viewState: StateFlow<Panel> = _state.asStateFlow()"),
            (MODEL, "                _state.update { it.copy(changes = received) }"),
            (SCREEN, "    val panel by model.viewState.collectAsStateWithLifecycle()"),
            (SCREEN, CALL),
        ):
            with self.subTest(line=line), self.assertRaises(WorkflowError):
                self.run_discovery({path: FILES[path].replace(line, line + "\n" + line)})

    def test_rejects_missing_links_in_the_chain(self):
        for path, before, after in (
            (SCREEN, "model.viewState", "different.viewState"),
            (SCREEN, "panel = panel,", "panel = another,"),
            (SCREEN, "panel: Panel,", "panel: Other,"),
            (SCREEN, "panel.selected == panel.city", "panel.selected != panel.city"),
            (SCREEN, "hint: String?", "hint: Int?"),
            (SCREEN, LABEL, "caption"),
            (MODEL, "package sample.ui", "package other.ui"),
            (MODEL, "StateFlow<Panel>", "StateFlow<Other>"),
            (MODEL, "is Result.Success", "is Result.Failure"),
            (MODEL, "val received", "val other"),
        ):
            with self.subTest(before=before), self.assertRaises(WorkflowError):
                self.run_discovery({path: FILES[path].replace(before, after)})

    def test_rejects_disconnected_update(self):
        other = "    private val other = MutableStateFlow(Panel())\n"
        text = FILES[MODEL].replace("    val viewState", other + "    val viewState")
        disconnected = text.replace("_state.update", "other.update")
        elsewhere = FILES[MODEL].replace(
            "    private fun apply", "}\nclass Another {\n" + other.replace("other", "_state") + "    private fun apply")
        shadowed = FILES[MODEL].replace("val received", "val _state = MutableStateFlow(Panel())\n                val received")
        empty = FILES[MODEL].replace("class PanelViewModel {", "class PanelViewModel\nclass Another {")
        for body in (disconnected, elsewhere, shadowed, empty):
            with self.subTest(body=body), self.assertRaises(WorkflowError):
                self.run_discovery({MODEL: body})

    def test_block_comments_cannot_prove_a_real_call_or_dependency(self):
        for path, fragment in ((SCREEN, CALL), (BUILD, FILES[BUILD]), (MODEL, FILES[MODEL])):
            for left, right in (("/*", "*/"), ('val ignored = """', '"""')):
                with self.subTest(path=path, marker=left), self.assertRaises(WorkflowError):
                    self.run_discovery({path: FILES[path].replace(fragment, left + "\n" + fragment + "\n" + right)})

    def test_update_and_value_must_belong_to_the_same_success_branch_in_order(self):
        text = FILES[MODEL]
        success = "is Result.Success -> {"
        value = "                val received = result.history"
        update = "                _state.update { it.copy(changes = received) }"
        cases = {
            "else": text.replace(success, success + " return }\n            else -> {").replace(
                "            else -> Unit\n", ""),
            "before_success": text.replace(value + "\n", "").replace(
                "        when (result)", "        val received = cached\n        when (result)"),
            "after_update": text.replace(value + "\n" + update, update + "\n" + value),
            "nested_assignment": text.replace(value, "                run {\n" + value + "\n                }"),
            "shadowed_update": text.replace(update, "                rows.forEach { received ->\n" + update + "\n                }"),
            "duplicate_success": text.replace(success, success + " return }\n            " + success),
        }
        for case, model in cases.items():
            with self.subTest(case=case), self.assertRaises(WorkflowError):
                self.run_discovery({MODEL: model})

    def test_success_assignment_may_have_its_own_lambda_and_nested_calls(self):
        incoming = 'val received = result.history.sortedBy { it.trim().removeSuffix("}") }'
        model = FILES[MODEL].replace("val received = result.history", incoming)
        candidate, = self.run_discovery({MODEL: model})["candidates"]
        self.assertEqual(candidate["incoming"], "received")
        self.assertIn(incoming, candidate["update_context"])
        self.assertEqual(candidate["update"], UPDATE)

    def test_library_not_in_model(self):
        self.frozen["model"]["projects"].pop(0)
        with self.assertRaises(WorkflowError):
            self.run_discovery()

    def test_missing_test_root_prevents_untestable_entry(self):
        self.frozen["model"]["projects"][1]["sources"]["test"] = ["external/test/kotlin"]
        with self.assertRaises(WorkflowError):
            self.run_discovery()


if __name__ == "__main__":
    unittest.main()
