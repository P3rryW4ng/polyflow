"""State projection uses only declarations in a temporary Git tree, never the checkout."""
from pathlib import Path
import tempfile
import unittest

from android_entry_types import project_state
from common import WorkflowError, git, materialize, sha

APP = "feature/src/main/java"
LIB = "common/src/main/kotlin"
HOST = APP + "/ui/PanelModel.kt"
FLAG = LIB + "/signals/Flag.kt"
VALUE = LIB + "/signals/Value.kt"
LABEL = LIB + "/signals/fmt/Label.kt"
HEADER = """package ui

import android.util.Log
import javax.inject.Inject
import signals.Flag
import signals.Value as Amount

class PanelModel @Inject constructor() {
    fun show() = Log.d("()", "}")
    data class Internal(val item: String)
}
"""
STATE = """data class Panel(
    val first: Item? = null, /* /* nested } */ ) */
    val flag: Flag = Flag.None,
    val choices: List<Choice> = listOf(Choice(")")),
) {
    val count get() = choices.count { it.id.isNotEmpty() }
}"""
FORMAT = """    fun display(value: String): String {
        // preserve this code exactly: { )
        return DecimalFormat("0.00").format(value.toDouble())
    }"""
FILES = {
    HOST: HEADER + STATE + """

data class Choice(val id: String)
data class Item(val amount: Amount = Amount.empty())
data class Other(val x: Int)
""",
    FLAG: """package signals
import unrelated.Result

sealed interface Flag {
    object None : Flag
    data class Error(val id: Int) : Flag
}

fun Result.Error.toFlag(): Flag = Flag.Error(1)
""",
    VALUE: """package signals
import java.math.BigDecimal
import java.util.Locale
import signals.fmt.Label

data class Value(val amount: BigDecimal) {
    companion object {
        fun empty(): Value = Value(BigDecimal.ZERO)
        fun label(value: String) = Label.display(value.lowercase(Locale.ROOT))
    }
}
""",
    LABEL: """package signals.fmt
import android.annotation.DrawableRes
import signals.R
import java.text.DecimalFormat

object Label {
""" + FORMAT + """

    @DrawableRes
    fun icon(): Int = R.mipmap.primary

    @DrawableRes fun other(): Int {
        return R.mipmap.secondary
    }
}
""",
}


class EntryTypesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        git(self.repo, "init", "-q", "--template=")
        self.base = self.snapshot(FILES)

    def snapshot(self, files):
        materialize(self.repo, {path: (body.encode(), False) for path, body in files.items()})
        git(self.repo, "add", "--", ".")
        return git(self.repo, "write-tree").stdout.decode().strip()

    def project(self, base=None, name="Panel"):
        return project_state(self.repo, base or self.base, HOST, name, [APP], [LIB])

    def test_reads_reachable_declarations_from_pinned_tree_only(self):
        (self.repo / HOST).write_text("replaced locally")
        library, consumer, origins = self.project()
        self.assertEqual(origins, {path: sha(body.encode()) for path, body in FILES.items()})
        self.assertEqual(set(consumer), {HOST})
        self.assertEqual(set(library), {FLAG, VALUE, LABEL})
        self.assertIn(STATE, consumer[HOST])
        self.assertIn("data class Choice", consumer[HOST])
        self.assertIn("import signals.Value as Amount", consumer[HOST])
        self.assertIn("Amount.empty()", consumer[HOST])
        self.assertNotRegex(consumer[HOST], "Inject|Log|Other|PanelModel|Internal")
        self.assertIn("data class Error(val id: Int) : Flag", library[FLAG])
        self.assertNotIn("Result", library[FLAG])
        self.assertIn("Locale.ROOT", library[VALUE])
        self.assertIn("import java.math.BigDecimal", library[VALUE])
        self.assertIn("import java.util.Locale", library[VALUE])
        self.assertIn(FORMAT, library[LABEL])
        self.assertIn("import java.text.DecimalFormat", library[LABEL])
        self.assertNotRegex(library[LABEL], "DrawableRes|mipmap|signals.R|fun icon")

    def test_rejects_unsupported_state_or_path(self):
        for name in ("Internal", "PanelModel", "Absent"):
            with self.subTest(name=name), self.assertRaises(WorkflowError):
                self.project(name=name)
        with self.assertRaises(WorkflowError):
            project_state(self.repo, self.base, HOST, "Panel", [LIB], [APP])
        with self.assertRaises(WorkflowError):
            project_state(self.repo, self.base, HOST, "Panel", [APP], ["common/src/test/java"])

    def test_rejects_unknown_or_mismatched_import(self):
        for imported in ("unknown.Flag", "unknown.OtherFlag"):
            host = FILES[HOST].replace("signals.Flag", imported + " as Flag")
            with self.subTest(imported=imported), self.assertRaises(WorkflowError):
                self.project(self.snapshot({HOST: host}))

    def test_refuses_to_drop_pure_member_after_resource_accessors(self):
        for member in ("fun stillNeeded() = true", "val stillNeeded = true"):
            text = FILES[LABEL].rstrip()[:-1] + member + "\n}\n"
            with self.subTest(member=member), self.assertRaises(WorkflowError):
                self.project(self.snapshot({LABEL: text}))

    def test_rejects_reverse_dependency(self):
        body = FILES[VALUE].replace("import signals.fmt.Label", "import ui.OtherLabel as Label")
        path = APP + "/ui/OtherLabel.kt"
        with self.assertRaisesRegex(WorkflowError, "反向依赖"):
            self.project(self.snapshot({VALUE: body, path: "package ui\nobject OtherLabel {}"}))

    def test_rejects_incomplete_declaration_and_non_data_entry(self):
        for body in ("object Panel {}", "data class Panel(val id: String) {", STATE + "\n/*"):
            with self.subTest(text=body), self.assertRaises(WorkflowError):
                self.project(self.snapshot({HOST: "package ui\n" + body}))

    def test_rejects_duplicate_import_candidates(self):
        path = APP + "/other/Flag.kt"
        with self.assertRaisesRegex(WorkflowError, "唯一定位"):
            self.project(self.snapshot({path: FILES[FLAG]}))


if __name__ == "__main__":
    unittest.main()
