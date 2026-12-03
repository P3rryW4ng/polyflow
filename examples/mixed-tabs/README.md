# 同一个 Android 项目里的 XML 和 Compose

首页通过 Android Views 和 XML 显示栏目，阅读指南是从首页打开的 Compose 页面。项目的公开约定说明栏目如何排列、选中后显示什么。环境准备好后，**在 Codex 打开本目录 `examples/mixed-tabs`**，从主窗口发送：

> 新增收藏 Tab

本目录的 [窗口说明](AGENTS.md) 会引导主窗口启动对照、等待并展示结果。两组通过 MCP 的 `start_job` 派发同一句需求，通过 `status` 取回结果。第一组投递模块内全部获准源码，第二组从清单中的启动组件出发，投递相关源码和布局。每组的四个岗位独立运行。开发者根据项目资料选择技术并给出依据。

## 复现

准备已登录的 Codex 模型和可运行 Polyflow Android 适配器的 macOS 环境。示例使用 Gradle 8.13、Android SDK 36、JDK 17 或兼容版本。设备验证还需要 Android Emulator、平台工具和匹配主机架构的 API 35 Google Play 系统镜像。先让本机 Gradle 获取示例的构建和测试依赖，Polyflow 执行候选测试时从只读缓存离线构建。[工程构建文件](project/build.gradle) · [应用依赖](project/app/build.gradle)

在 Polyflow 仓库根目录运行，输出目录须全新：

```sh
gradle -p examples/mixed-tabs/project :app:testDebugUnitTest :app:assembleDebug
python3 examples/mixed-tabs/compare.py --output ../mixed-tabs-run --device
```

程序从本机 Codex 目录选一个可用模型并固定给两组四个岗位。可加 `--model gpt-6.2-astra` 显式指定。使用单独的离线缓存时加 `--modules-cache /绝对路径/caches/modules-2`。

### 从初审到设备复审

初审会查看实际补丁和 Gradle 用例。模型若认为单元测试不足以证明点击后的界面行为，MCP 作业会保留 `needs_changes` 及具体缺口。示例的 `--device` 扩展会对**同一份候选补丁**构建 APK，在专用模拟器验证首页默认选中、收藏页切换、内容区和独立 Compose 指南。它向新的真实评审会话补交同版本的差异、Gradle 结果和设备证据，单独记录补充结论。普通项目的 `status` 仍返回原始作业的初审结果。

要查看一次完整对照的已有结果，在同一输出目录加 `--resume`。程序会重新核对原始文件、证据和已保存的模型回执。要为只做过初审的对照补做设备验证，使用 `--resume --device`；只补做尚未取得的设备验证和复审。

默认验收要求两组具备完整、可核对的真实测试及评审结果，并要求改进后的实现通过评审。基线实际被退回时，表格会保留退回结论和原因。加 `--require-both` 可要求两组都放行才返回成功。选项只控制退出状态，两种模式报告的证据与结论相同。每组四个模型会话分别独立运行，规格和测试可能不同，单次评审差异也可能来自这些输入或模型采样。

打开输出目录的 `walkthrough.md` 查看两组文件清单、开发者的技术选择、实际改动、初审意见、设备截图和最终复审。详细回执在 `comparison.json`，每一组的原始补充评审在 `device/<组名>/review-device.json`。源码字节数按真实投递的 UTF-8 正文计算，补读时重复发送的正文会再次计入。项目标准、公共接口文档以及只出现了文件名的候选项另行记录。两次真实协调产生的规格也可逐项比较。

本次实跑中，两组都收到了 `MainActivity.java`、`HomeTabs.java`、`screen_home.xml` 和 `tab_button.xml` 的正文。基线还收到 `GuideActivity.kt` 和 `ReadingGuide.kt` 的正文；改进组只收到这两个指南文件的名称，没有请求补读。[模拟器实测的收藏页](favorites.png)
