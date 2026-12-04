# 只说「新增收藏 Tab」，开发者会找到 Compose 首页吗？

这个示例把[上次实验](../mixed-tabs/README.md)中的两种界面技术对调。首页用 Compose，阅读指南用 XML。两次实验沿用相同的栏目行为、公开接口和交付标准，同一句需求都经 Polyflow 的 `start_job` 发给四个独立岗位。测试者依据规格和公开接口编写用例。

## 同一句话，两次交付

下表的两次作业都启用了入口定位。文件统计来自发给开发者的实际正文。调度程序读取启动清单定位入口，两组开发者也都收到了相同的 `QUALITY.md` 和 `app/PUBLIC-API.md`。

| | 上次 · XML 首页 | 本次 · Compose 首页 |
| --- | --- | --- |
| 开发者收到的生产文件 | `MainActivity.java`、`HomeTabs.java`、`screen_home.xml`、`tab_button.xml` | `MainActivity.kt`、`ReadingHome.kt`、`HomeTabs.kt` |
| 仅列名，可申请补读 | `GuideActivity.kt`、`ReadingGuide.kt` | `GuideActivity.java`、`screen_guide.xml` |
| 生产文件正文字节（UTF-8） | 4 份，共 2,520 字节 | 3 份，共 3,534 字节 |
| 开发者依据 | Activity 从 XML 加载首页，遍历栏目列表创建按钮 | Activity 调用 `setContent { ReadingHome(…) }`，首页按同一栏目接口渲染 Tab |
| 实际业务改动 | `HomeTabs.java` 追加栏目，`MainActivity.java` 在首次进入及点击时更新选中态、下划线和标题 | 只修改 `HomeTabs.kt` 的栏目列表。已有的 Compose 选中态、标题和导航代码直接复用 |
| 测试者交付 | `HomeNavigationContractTest.java` | `FavoritesTabTest.java` |
| Gradle 单测 | 加入新测试后，原代码 5 项中 2 项失败，候选 5/5 通过 | 加入新测试后，原代码 4 项中 2 项失败，候选 4/4 通过 |
| 独立评审 | 初审要求补界面证据，Android 35 设备复审 **7/7 通过** | 初审要求补界面证据，Android 35 设备复审 **7/7 通过** |

本次经评审的业务差异如下。原有 `ReadingHome` 遍历 `HomeTabs.titles()`，用 `rememberSaveable` 保存当前栏目。用户点击时更新栏目，标题随 `HomeTabs.heading(selected)` 更新。[启动入口](project/app/src/main/java/example/mixedtabs/MainActivity.kt) · [Compose 首页](project/app/src/main/java/example/mixedtabs/ReadingHome.kt) · [栏目接口](project/app/src/main/java/example/mixedtabs/HomeTabs.kt)

```diff
-    private val sections = Collections.unmodifiableList(listOf("首页", "发现"))
+    private val sections = Collections.unmodifiableList(listOf("首页", "发现", "收藏"))
```

两份完整补丁都包含对应作业的业务代码和测试。它们由 Git 从各自的候选树导出，可从本仓库根目录检查是否适用于示例基线。[上次 XML 首页的完整改动](patches/xml-home.patch) · [本次 Compose 首页的完整改动](patches/compose-home.patch)

```sh
git apply --check --directory=examples/compose-home/project examples/compose-home/patches/compose-home.patch
git apply --check --directory=examples/mixed-tabs/project examples/compose-home/patches/xml-home.patch
```

上次还有一组对照采用完整模块投递，开发者收到了含两份指南源码在内的 6 个文件。那组单测 4/4，设备复审 6/7，评审要求补充可重复运行的界面断言及入口。[上次两种投递方式的记录](../../docs/architecture.md#哪些判断由程序做)

### 在模拟器上点开收藏

| 上次 · XML 按钮以下划线指示选中 | 本次 · Compose 标签以粗体指示选中 |
| --- | --- |
| <img src="../mixed-tabs/favorites.png" alt="XML 首页，收藏按钮带下划线，内容区显示收藏标题" width="210"> | <img src="favorites.png" alt="Compose 首页，收藏标签加粗，内容区显示收藏标题" width="210"> |

Android 35 模拟器从首页点击「收藏」、切回首页、打开阅读指南、展开说明，再用系统返回键回到首页。本次还在指南返回后再点了一次「收藏」。初审要求补测的选中状态和空内容区均有设备记录。首次采集发现已经选中的 Compose Tab 会报告 `selected=true`、`clickable=false`。设备检查据此分别核对唯一选中项和其他栏目能否点击，随后在同一业务补丁上完成了 7 个场景。

本次设备复审逐条核验后放行。原 MCP 作业保留初审 `needs_changes`，示例另存设备复审回执。初审也记录了一个来源标注问题：协调者的验收条件在正文中引用了项目标准，结构化 `refs` 只列了 `chat`。两次岗位都独立运行，文件数、字节数和用例数仅代表这两个项目上的实测结果。

## 从一个 Codex 窗口运行

按[环境准备说明](../mixed-tabs/README.md#复现)准备本机 Codex、Gradle 8.13、Android SDK 36 和 API 35 模拟器。为和上次可比，本例四岗使用同一个模型 `gpt-6.2-astra`。打开 `examples/compose-home` 文件夹，发送：

> 新增收藏 Tab

窗口会启动候选构建、测试和设备评审。每次运行在独立输出目录保存 `walkthrough.md`、`comparison.json`、实际补丁和截图。需要在终端复现时，在仓库根目录运行：

```sh
python3 examples/compose-home/run.py --output ../compose-home-run --device
```

已有上次 XML 首页实验的输出目录时，追加 `--previous ../mixed-tabs-run`，即可用两次原始记录生成并排对照。已完成的本次实验可用 `--resume` 接回。`--modules-cache` 可指定已准备好的离线 Gradle `modules-2` 目录。
