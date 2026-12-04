package example.mixedtabs

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.selection.selectableGroup
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp

@Composable
fun ReadingHome(onGuide: () -> Unit) {
    val titles = HomeTabs.titles()
    var selected by rememberSaveable { mutableStateOf(titles.first()) }
    Column(
        Modifier.fillMaxSize().safeDrawingPadding().padding(16.dp)
            .semantics { testTagsAsResourceId = true }
    ) {
        Row(Modifier.fillMaxWidth().testTag("tabs").selectableGroup()) {
            titles.forEachIndexed { index, title ->
                val active = title == selected
                BasicText(
                    text = title,
                    modifier = Modifier.testTag("tab_$index")
                        .selectable(selected = active, role = Role.Tab, onClick = { selected = title })
                        .padding(horizontal = 16.dp, vertical = 12.dp),
                    style = TextStyle(fontWeight = if (active) FontWeight.Bold else FontWeight.Normal)
                )
            }
        }
        Box(Modifier.weight(1f).fillMaxWidth().testTag("content")) {
            BasicText(
                text = HomeTabs.heading(selected),
                modifier = Modifier.testTag("heading").semantics { heading() },
                style = TextStyle(fontSize = 24.sp)
            )
        }
        BasicText(
            text = "阅读指南",
            modifier = Modifier.testTag("guide").clickable(role = Role.Button, onClick = onGuide)
                .padding(12.dp)
        )
    }
}
