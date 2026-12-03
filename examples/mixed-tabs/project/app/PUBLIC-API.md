# 阅读台的公开行为

进入应用后显示首页。标签栏按 `HomeTabs.titles()` 的顺序显示栏目；用户选中某个栏目后，页面显示 `HomeTabs.heading(String title)` 提供的标题。传入未知名称会抛出 `IllegalArgumentException`。当前首页和发现均可切换。「阅读指南」打开独立页面，返回后仍可操作首页。
