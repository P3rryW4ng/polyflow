package example.mixedtabs

import java.util.Collections

object HomeTabs {
    private val sections = Collections.unmodifiableList(listOf("首页", "发现"))

    @JvmStatic
    fun titles(): List<String> = sections

    @JvmStatic
    fun heading(title: String): String {
        require(title in sections) { "未知栏目" }
        return title
    }
}
