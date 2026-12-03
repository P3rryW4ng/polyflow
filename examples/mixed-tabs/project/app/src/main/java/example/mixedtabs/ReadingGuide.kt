package example.mixedtabs

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.text.BasicText
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp

@Composable
fun ReadingGuide() {
    var expanded by remember { mutableStateOf(false) }
    Column(modifier = Modifier.padding(32.dp)) {
        BasicText("阅读指南")
        BasicText(
            if (expanded) "收起说明" else "展开说明",
            modifier = Modifier.clickable { expanded = !expanded }.padding(vertical = 16.dp)
        )
        if (expanded) BasicText("从首页顶部的栏目切换阅读内容。")
    }
}
