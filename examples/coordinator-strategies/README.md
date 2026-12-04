# 同一位协调者，两种需求分析方式

把「新增收藏 Tab」写成简略、完整、互相矛盾的三份需求，让同一个 `gpt-6.2-astra` 分别按两种策略分析。默认的 `classic-v1` 直接交付验收合同。`extract-check-v1` 先逐字摘录原文，第二次调用再对照原文和摘录核查冲突、交付同一种合同。六组共享相同的 Android 工程、公共标准和协调者岗位说明。

原收藏示例首页只有一栏。在那样的首页上，「末尾」恰好就是「第二位」。本实验在共同基线中准备了可打开的「首页」「发现」「我的」三个已有栏目，并在项目约定中记录现状。因此，主窗口说的「末尾」对应第四位，与设计附件要求的第二位确实不同。[基线差异](baseline.patch) · [三份实际题面](cases.json) · [派单前冻结的独立核对标准](rubric.json)

## 首次实测看到了什么

| 题面 | 直接分析 | 先摘录再核查 | 可能影响交付的区别 |
| --- | --- | --- | --- |
| 简略 | 8 条验收，1 个问题，1 次调用 | 7 条验收，1 个问题，2 次调用 | 均保留 2 项明示行为，都请用户决定新 Tab 的位置 |
| 完整 | 7 条验收，0 个问题，1 次调用 | 7 条验收，0 个问题，2 次调用 | 均保留全部 7 个业务要点，给出了可区分数据源顺序与按标题排序的测试样例 |
| 冲突 | 7 条验收，1 个问题，1 次调用 | 7 条验收，1 个问题，3 次调用 | 均保留 6 个无争议要点。两阶段策略多做一次格式校正，终稿有一处空态措辞过强 |

六组共使用 **10 个独立模型线程**。每组只派一次，统计包含生产校验器自动要求的校正回合。工程规定的职责检查、文件数上限和交付流程也占用合同条目，所以表中的验收总数会多于业务要点。以下按每一条业务事实核对本次输出。[六份完整合同、摘录、首次无效稿和匿名回执](observed.json)

| 业务事实 | 简略 · 直接 / 两阶段 | 完整 · 直接 / 两阶段 | 冲突 · 直接 / 两阶段 |
| --- | --- | --- | --- |
| 首页新增名为「收藏」的入口 | AC-01 / AC-01 | AC-01 / AC-01 | AC-01 / AC-01 |
| 点击后看当前用户已收藏的内容 | AC-02 / AC-02 | AC-02 / AC-02 | AC-02 / AC-02 |
| 入口位于末尾 | 原文未定，均提问 | AC-01 / AC-01 | 与附件冲突，均交用户决定 |
| 保留原有栏目相对顺序 | AC-01 / AC-01，来自既有项目约定与保留原行为的团队标准 | AC-01 / AC-01 | AC-01 / AC-01 |
| 列表只展示条目标题 | 原文未定，均沿用既有展示行职责，未要求独立新增字段规则 | AC-02 / AC-02 | AC-02 / AC-02 |
| 沿用数据源的返回顺序 | 原文未定，均委托项目既有展示行入口 | AC-02 / AC-02 | AC-02 / AC-03 |
| 无收藏时显示「暂无收藏」 | 原文未定，均未自行规定文案 | AC-03 / AC-03 | AC-03 / AC-04，两阶段的「只显示」多限定了一层 |

**简略版。** 两种策略都问了原话没有回答的位置问题。直接策略列出四个可能的插入位置，两阶段策略问「应放在现有导航的哪个位置，还是由开发者决定？」。这些是待选项。两者均未把任何位置写死。它们另有验收要求显示结果与 `FavoritesList.rows(savedTitles)` 一致，依照的是项目 FAV-01 的职责约定。其中没有选定数据源顺序、强制新排序或指定空态文案。该对照用例不能证明已有展示函数自己的实现正确。

**完整版。** 两份合同都以完整栏目序列、跨用户的标题序列和精确空文案来核对，没有重复追问。与需求无关的用户登录、收藏增删或数据存储均未被规定。两个用户的数据是用于验证隔离范围的测试条件。两阶段的这份原始合同另交给后三个岗位实际消费，交接程序与记录见[下游交接](handoff.py) · [下游实测](handoff-observed.json)。

**冲突版。** 两份最终问题均明确给出「主窗口末尾」和「设计说明第二位」两个来源及其完整导航顺序。其余要点仍有对应验收条件，冲突题停在等待用户选择。两阶段复核的第一份终稿有两条工程检查的 `refs` 为空，生产校验器拒收后自动补正一次。其最终 AC-04 写的是「也只显示文字『暂无收藏』」，原文仅要求「显示文字『暂无收藏』」。若将「只」用于整个界面，可能误删导航或其他提示。空态文案这一明示要求已覆盖，独占显示缺少原文依据。直接策略没有这项限定。

本次两种策略对明示要求的覆盖、位置冲突的处理相同。两阶段留下了可逐字核验的摘录，完整题的 7 个要点被归成 4 组摘录，冲突题还同时保留了两个来源。代价是 7 次模型调用，直接策略用了 3 次。这组样本仅包含一个需求的三种写法。

## 同一份规格怎样交给开发、测试和评审

完整版的两阶段合同直接交给原有 Android 执行器，开发者、测试者、评审者分别在自己的会话中工作。首轮的 4 项 Gradle 测试有 1 项失败。开发者通过独立的空态控件显示「暂无收藏」，收藏列表返回 0 行。测试者把提示当成了一条收藏记录。评审者要求分别验证文字可见和条目数为零。首次结论和失败用例已保留。[首次交接和实际证据](handoff-observed.json)

测试者按这条意见修正了失败用例，生产补丁及其余测试保持原样。用同样的 `:app:testDebugUnitTest` 检查，基线 4 项中有 3 项失败，候选 4 项全部通过。复审读取同一生产树的 Gradle 和设备证据，逐项通过全部 7 条验收。[测试返工与复审](recheck.py) · [设备检查](favorites_device.py)

另用独立 Python 示例从正常 Codex MCP 派单入口验证过，新策略的规格到达原来的开发、测试和评审岗位。原模型配置照常生效。11 项测试在原版本有 1 项失败，候选全部通过，评审接受了 9 项验收。[主窗口切换记录与普通作业结果](handoff-observed.json)

## 页面的空态与数据行

设备检查在一次性 Android 35 模拟器安装实际应用和单独的测试 APK，打开同一个 `MainActivity`，发送触屏事件点「收藏」。测试工装在页面创建之前调用现有 `HomePage` 构造器，分别注入空标题集合与 `Zeta, Alpha, Mango`。这个例子验证 UI 如何呈现给定收藏数据。[测试工装](device-test/FavoritesProbe.java) · [设备验证入口](favorites_device.py) · [公开设备观测](device-observed.json)

两个场景都先验证首页有「首页、发现、我的、收藏」四个按钮及原首页内容。点击后分别读取适配器总条目数、实际可见行和空态控件。截图在窗口提交绘制后采集，同时核对可访问性窗口中的文字，等待连续两次画面内容稳定。

| 输入 | 截图中的内容 | 列表实际条目数 | 空态控件可见 |
| --- | --- | --- | --- |
| 空集合 | 暂无收藏 | 0 | 是 |
| Zeta、Alpha、Mango | Zeta、Alpha、Mango，依次三行 | 3 | 否 |

第一次设备检查读到了正确的控件值，其中一张截图仍停在点击前的首页。补充绘制同步后重新运行，逐张核对了上表的两张截图。两个场景安装同一个调试 APK（SHA-256 前八位为 `9183d16d`）。补跑使用新的临时调试签名，生产 APK 的全部 5 个非签名条目与首次构建逐字节相同。测试使用注入的当前用户标题集合，账号鉴权和真实收藏数据服务超出此示例的验证范围。

## 复现或复核

准备 Git、Python 3.11 或更新版本和已登录、能使用 `gpt-6.2-astra` 的 Codex CLI。从 Polyflow 根目录运行，输出须为仓库外的全新目录。

```sh
python3 -B examples/coordinator-strategies/run.py --output /tmp/polyflow-coordinator-demo
python3 -B examples/coordinator-strategies/run.py --output /tmp/polyflow-coordinator-demo --stage verify
```

如需先检查题面与标尺，用 `--stage prepare` 冻结它们，再对同一目录执行 `--stage run`。新实验会得到自己的真实输出，模型的文字和是否触发校正可能变化。`--stage verify` 只读复查已有结果，不产生模型调用。

输出目录的 `manifest.json` 固定了业务树、需求、项目与团队标准、协调岗位说明及独立核对标准的指纹。每组在 `cases/<题面>/<策略>/` 保存最终 `contract.json`、逐阶段 `trace.json`、原始回执和公开的逐轮输入输出。代码逐轮核查实际供给模型的项目、原文和标准，验证第二阶段拿到本组第一阶段的摘录，再用生产策略逐轮回放原始回应，核实岗位指令、校正结果和最终合同。核对标准和另一组的回答不进入角色材料。公开文件仅保留合成项目内容及会话指纹。

首次交接可在上面完成的实验目录运行。需要本机具备示例使用的 Android SDK、Gradle 8.13 离线环境和模型登录状态。每次真实模型输出可能不同。

```sh
python3 -B examples/coordinator-strategies/handoff.py --output /tmp/polyflow-coordinator-demo
python3 -B examples/coordinator-strategies/handoff.py --output /tmp/polyflow-coordinator-demo --verify-first
```

若已有 `handoff/android/production.patch`，在同一实验目录另行运行设备检查和只读复核。沿用 Android 示例的 SDK 35、Gradle 8.13、Android Studio JDK、本地 Gradle 缓存和 Android 35 Google Play 模拟器镜像。该命令创建专用模拟器并在结束时回收，在 `device/` 保存两个 APK、仪器测试原始结果、两张截图和绑定生产版本的 `evidence.json`。若已完成一次设备验证，可以直接使用第二条命令。

```sh
python3 -B examples/coordinator-strategies/favorites_device.py --output /tmp/polyflow-coordinator-demo
python3 -B examples/coordinator-strategies/favorites_device.py --output /tmp/polyflow-coordinator-demo --verify
```

如果首次交接恰好遇到本次记录的空态断言分歧，复现该测试返工时使用下列命令。最后一条只读取已有材料。

```sh
python3 -B examples/coordinator-strategies/recheck.py --output /tmp/polyflow-coordinator-demo --stage tester
python3 -B examples/coordinator-strategies/recheck.py --output /tmp/polyflow-coordinator-demo --stage gradle
python3 -B examples/coordinator-strategies/recheck.py --output /tmp/polyflow-coordinator-demo --stage review
python3 -B examples/coordinator-strategies/recheck.py --output /tmp/polyflow-coordinator-demo --stage verify
```
