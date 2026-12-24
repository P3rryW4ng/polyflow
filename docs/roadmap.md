# Polyflow 维护能力表

**2026-12-23 维护基线**　当前检出基于 [v0.2.2](https://github.com/P3rryW4ng/polyflow/releases/tag/v0.2.2)。　按 [v0.1.4](https://github.com/P3rryW4ng/polyflow/releases/tag/v0.1.4)、[v0.2.0](https://github.com/P3rryW4ng/polyflow/releases/tag/v0.2.0) 及[源码实验](#main-源码与独立实验)分列。维护进度见[六阶段重构和展馆退票验收](refactoring-v0.2.md)，取舍见[决策记录](decisions.md)。

**[v0.2.0 已发布](#v020-正式源复验)，普通聊天默认支持文档自动派单。** 本次验证使用 macOS 上的展馆示例、单包 TypeScript、npm、Vitest 和一个可静态核对的共享函数。已有目录绑定优先，仅新聊天自动识别项目根。没有验证任意项目、图形界面拖拽或聊天结束后的主动推送。详见[自动文档单记录](refactoring-v0.2.md#本地自动文档单)。

从这张表判断能否派单、需要准备什么，以及该看哪份回执。[当前架构](architecture.md) · [中文指南](guide.md) · [English guide](guide.en.md)

**先核对安装来源**。普通聊天默认从 GitHub Release 安装。下表的 v0.2.0 功能需要同一版本的完整 Skill 和运行时。升级前核对 [Latest](https://github.com/P3rryW4ng/polyflow/releases/latest) 指向的实际版本。独立实验需另行运行，结果不计入普通工单的终审。[五层退票验证](../examples/task-graph/gallery-layers/README.md)

| 使用入口 | 现在能观察到的结果 |
| --- | --- |
| v0.2.0 · 默认文档单 | [普通聊天仅两条消息](guide.md#文档自动模式)。识别当前项目，核对来源，按输入拆分，冻结测试后隔离开发，独立终审，同轮通知验收。显式只读预览仍不自动开发。 |
| v0.1.4 正式运行时 | 既有测试总数、交付阶段和维护成本等摘要。没有本次增加的函数链与新增用例分项 |
| v0.2.0 的普通 Vitest 工单 | 通过同版本验收后，在聊天与 CLI 状态里看到已确认的静态链或未能确认提示，以及有证据的新增用例分项 |
| v0.2.0 的普通聊天只读预览 | [开启一次](guide.md)，后续只描述需求。状态显示调用方、待更新或补建的断言、保留项和依据。无法确认时不列建议。不会自动进入开发 |
| v0.2.0 的预览确认 | 确认后在原单执行，查询实际改、补、留及终审。限可验证的单链和共享函数体。源码变动拒绝旧确认，重复确认不重复执行。开发确认只交付隔离补丁 |
| v0.2.0 的写回前兼容检查 | 示例未预登记兼容用例，需求明确给出 `null` 和旧文案。两岗从需求与源码独立推导，测试岗核对历史断言后提出补建。确认后，若仅新源码破坏该用例，可在原单返工一次 |
| v0.2.0 的副本写回 | [普通聊天](guide.md)单独查看实际差异与测试，确认后只写入预登记的独立 Git 副本。状态显示重新读取副本后完整回归的结果。原项目保持不变 |
| v0.2.0 的副本回归续跑 | 查看失败轮次和用例后，回复「继续副本回归」。原工单只重测，保留第一次失败记录和副本。副本变化会拒绝执行 |
| v0.2.0 的副本返工 | 显式启用严格编译的 TypeScript 影响预览单，首次写入后可对单一源码诊断做对照，在原工单自动返工一次。查看增量并重新确认后才更新副本 |
| v0.2.0 的业务回归归因 | 已登记独立兼容用例时，原单可区分源码变化、预期写错、Vitest 配置干扰和证据不足。只对确认的源码缺陷返工一次 |
| 维护检出的五层独立实验 | 测试岗决定哪些旧断言要改、哪些补建和保留。出现不确定路径就停止。普通聊天的默认文档模式自动核对受支持的计划，显式只读预览则需用户确认。两者都只在隔离补丁调整历史断言 |

| 能力 | 已发布版本或本地候选 | 适用范围 | 已验证与证据 | 尚缺验证 |
| --- | --- | --- | --- | --- |
| 普通 Codex 聊天安装与开关 | v0.1.1 起，v0.1.3 已发布 | 安装 Skill 后在原聊天批准安装。运行时校验发行包 SHA-256。用 `$polyflow on`、`status`、`off` 管理当前聊天，关闭后已派单继续。不同聊天各自绑定工单。 | [普通聊天安装和查询](guide.md#从普通-codex-聊天开启) · [安装与隔离回归](../tests/test_skill_install.py) | 其他宿主的安装与审批流程 |
| Skill 请求 UUID 重试 | v0.1.2 起 | 同一聊天、项目和业务输入的大写或小写请求 UUID 只受理一次。输入冲突会被拒绝。CLI 和 MCP 的普通字符串 `request_id` 仍按原值识别。 | [配送重试回执](../examples/skill-retry/README.md) | 多台宿主共享同一个状态目录 |
| 普通补丁单的测试和终审 | v0.1.3 已发布 | 适配器负责运行可发现的测试。原始需求和实际引文、基线及补丁、测试证据和终审相互绑定。普通补丁可按快照和证据验收。有 Git 候选的流程还核对测试和终审提交。预览后才确认写回。 | [需求出处](../examples/scope-provenance/README.md) · [候选源码绑定](../tests/test_review_context.py) · [新会话查单](guide.md#按工单号接手) | 各适配器之外的构建和集成环境 |
| Markdown 分章和歧义检查 | v0.1.3 已发布 | `markdown-sections-v1` 用二级标题分章，并保留完整标题路径、行号和引文。有歧义时停在开发前。分章后的需求材料仍共享单次 190,000 字节上限，以编码后的来源 JSON 计。 | [同一规则的两份附件](../examples/markdown-sections/README.md) · [原文校验](../coordinator_strategy.py) | 超过单次输入容量的多轮处理 |
| 普通单澄清后在原聊天续办 | v0.1.4 已发布 | 普通聊天可提交登记目录内的 Markdown 附件。协调者提问后，原聊天用答复原话续办。保留原工单、冻结的来源及已受理答复，同一问题的重复答复不再起跑，冲突答复被拒绝。 | [普通单实测与边界](../examples/markdown-sections/README.md#普通工单在原聊天续办) · [续办回归](../tests/test_ordinary_clarification.py) | 在团队项目中验证续办。v0.1.3 已暂停且未生成问题编号的历史普通单没有兼容入口。 |
| 单包 TypeScript、npm 与 Vitest | v0.1.3 已发布 | macOS 和 `sandbox-exec`。项目有源码、原有测试、唯一可识别的 `vitest run` npm 脚本及配置，以及使用 npm 官方 registry 和完整性摘要的 v2 或 v3 锁文件。程序提取可识别的相对导入、直接调用和外部库，Agent 决定实现。 | [三入口配送示例](guide.md#试跑-typescript-配送示例) · [适配器回归](../tests/test_typescript_vitest.py) | 团队 TypeScript 项目、多包 workspace、其他包管理器或测试运行方式 |
| 维护成本回执 | v0.1.3 已发布 | 评审者依据 diff、实际调用和测试，说明开发者是否交代维护成本。业务批准独立于该项。旧回执显示未采集，实测和推断分字段记录。 | [配送示例中的读法](guide.md#试跑-typescript-配送示例) · [新旧回执回归](../tests/test_handoff_summary.py) | 更多团队调用结构中的判断一致性 |
| 有序子任务提交 | v0.1.3 已发布 | Git 业务基线。用 `subtasks` 按依赖顺序开发、测试、提交和评审，最后跑整体回归。交付本地功能分支。此模式无 `answer_job` 续办入口。 | [有序交付](guide.md#一个需求按子任务提交) · [步骤与整体回归](../tests/test_subtask_flow.py) | 在此模式中处理需求澄清 |
| 自动拆分的 Python 双子任务 | v0.1.3 已发布 | 内置 Python `unittest` 适配器，Git 基线和固定整体验收文件。并发度 1 或 2。明确依赖按证据重排或暂停，需求冲突用 `answer_job` 原单续办。交付本地功能分支，由用户决定合并。普通写回和 `archive_job` 清理不适用。 | [串并行与终审](../examples/dual-subtasks/README.md) · [冲突、重排和澄清](../examples/dual-conflicts/README.md) | 更多子任务、其他技术栈和双子任务归档 |
| Android 设备维护单 | v0.1.3 已发布 | macOS 上单个 Android library 的 Debug 变体。设备测试先复现并暂停，新会话可凭工单号查询，用 `resume_android_repair` 同号续修。设备用例、Gradle 回归和终审绑定同一候选提交。候选写回须确认。归档入口有设备维护证据校验，仍须先写回并发布。 | [单模块设备交接和维护范围](guide.md#接手并续修-android-设备工单) · [生命周期回归](../tests/test_android_maintenance.py) · [归档校验](../archive_job.py) | 设备维护单的发布后归档实跑、整包、多渠道、跨仓联调，以及与普通澄清入口联动 |
| 复合 Gradle 构建的团队 Android 普通单 | v0.1.4 已发布 | macOS，已登记离线环境。静态发现遇到复合构建时，使用匹配 Wrapper 的 Gradle 查询主构建模块、源码、依赖和任务。 | 团队实单已从需求与模型定位直接受影响模块和 Debug 单测，并在锁定 checkout 上执行原版与候选回归。[模型查询](../adapters/android/gradle_model.py) · [改名模块回归](../tests/test_gradle_model.py) | 多个变体无法唯一确定时的自动选择，以及其他团队构建。 |
| Android 多任务同号续办 | v0.2.2 已发布 | [从单项批准继续](guide.md#在原单连续验收多个离线任务)，逐条区分可执行与待依赖部分。按序开发或补测，统一回归及独立终审。 | [流程图](architecture.md#如何在同一单连续验证多项规则) · [隔离与重放](../tests/test_android_batch_resume.py) · [合并与退回](../tests/test_android_batch.py) · [方法级回归](../tests/test_android_batch_regression.py) | 限同一模块纯 Kotlin/JVM、离线工具链。未包含真实协议、宿主接入、设备或整单写回。 |
| Android 跨模块页面入口 | v0.2.2 已发布 | [在已批准批次上继续](guide.md#在原单验证一个跨模块页面入口)，从 ViewModel 定位一个 Compose 调用方，接入共享规则。分模块离线编译，新旧用例合跑并独立终审。 | [流程图](architecture.md#如何从离线批次接入一个页面) · [合成回归](refactoring-v0.2.md#android-原单跨模块入口验证) | 仅直接依赖、可提取的 Kotlin 状态类和 `takeIf` 可空字符串参数。未验整页、Gradle、设备或后端。禁止写回。 |
| Android 草稿单项验收 | v0.2.2 已发布 | [维护 CLI](guide.md#从开发草稿验收一个子任务)从原单草稿新增一项 Kotlin/JVM 规则，测试岗独立编写测试和错误对照，评审核实同一补丁与证据。 | [实单记录](refactoring-v0.2.md#android-草稿单项验收) · [同号和失效](../tests/test_android_slice_resume.py) · [执行器](../tests/test_android_kotlin_runner.py) | 限 macOS 离线工具链和单一纯函数。无协议、Gradle、页面、整单批准或写回。 |
| Android 模块发现中断后同号续办 | v0.2.2 已发布 | 原单有离线 Gradle 模型、已确认的验收合同及可读 Git 基线。[先预览再确认](guide.md#从模块发现继续)，按需读源码。成功只生成开发草稿。 | [原单材料校验](../tests/test_discovery_checkpoint.py) · [索引范围](../tests/test_gradle_catalog.py) · [源码与引用](../tests/test_android_scope.py) · [输入超限](../tests/test_codex_input_limit.py) · [实单与重放](refactoring-v0.2.md#android-模块发现续办) | 此入口未覆盖业务回归、终审、写回或迁移到新提交。 |
| 普通 Android 终审退回后同号返工 | v0.1.4 已发布 | macOS，已登记离线 Gradle 环境，一个直接变更模块及其模块单测。 | 原聊天同号返工一次。原版和退回候选实测新反例，修正补丁通过首轮 24 项和新增反例，终审绑定同一补丁与证据。[中文指南](guide.md#普通-android-工单终审退回后继续修复) · [English guide](guide.en.md#rework-an-ordinary-android-job-after-review) · [幂等与证据回归](../tests/test_android_review_repair.py) | 普通工单的多模块返工、设备验收及发布后归档。 |
| Python 历史版本接手、写回和归档 | v0.1.3 已发布 | 既有多版本 Python 维护单。只发工单号查当前版本。写回副本前核对候选提交、证据号和批准提交。发布后确认清单摘要再归档，保留发布索引。 | [多版本接手和副本写回](guide.md#在副本验证写回) · [版本校验](../tests/test_version_handoff.py) · [副本归档](guide.md#归档已写回业务副本的-python-版本单) | 通用普通单的多版本登记 |
| 已发布普通单与已登记工作树归档 | v0.1.3 已发布 | 已验收、写回并发布的普通单。先预览归档范围，再按真实发布提交确认。清理只处理核验过的文件和登记的工作树。 | [Android 合成示例全流程](../examples/favorites-lifecycle/README.md) · [工作树与归档回归](../tests/test_managed_worktrees.py) | 普通澄清单完成发布后的归档实跑 |
| 工单用量和首次通过 | v0.1.3 已发布 | 按工单列逐岗耗时、模型调用、已知 token、返工和失败。缺失用量保持未知。一张单记 0/1 或 1/1。比较提速需要同题和相同验收条件。 | [统计口径](architecture.md#工单用量) · [同题对比](../examples/favorites-benchmark/README.md) | 历史本地维护笔记中的澄清等待细分字段不在 v0.1.3 公开接口中。 |
| 团队 TypeScript 实单 | 尚待验证 | 优先选已授权、能隔离运行现有测试的单包 TypeScript 项目。只登记项目目录并提交真实待办原话。需求确有歧义时才提问。整单停在待确认写回。 | [已验收的合成 TypeScript 示例](guide.md#试跑-typescript-配送示例) | 若缺明确授权或真实待办，只索取获准的项目目录和需求原话。 |


## v0.2.3 本地候选 · Android 草稿原生测试

| 能力 | 状态 | 范围 | 代表证据 | 待验证 |
| --- | --- | --- | --- | --- |
| 原单多文件草稿 | 本地候选 | 同一 Android 模块，新增与修改可混合 | [冻结和逐文件校验](../tests/test_android_draft_pin.py) | 跨模块草稿仍受模块边界限制 |
| 项目原生 Gradle 路线 | 本地候选，真实项目局部已验证 | 固定 Git 基线、一个直接变更模块、已登记离线环境 | 历史 344 项通过，修订验收用例在原版出现 5 项失败，返工候选 351 项通过，可编译错误对照 6 项失败。同号一次业务返工及一次终审技术重试。另见[路线和证据门槛](../tests/test_android_native_draft.py) | 外部协议、页面设备与整单集成验收 |

## 本地候选的协调者恢复

| 能力 | 验收方式 | 限制 |
| --- | --- | --- |
| 长回合持续输出 | [时钟边界测试](../tests/test_codex_reliability.py)验证有效增量刷新 150 秒空闲窗口，900 秒总时限固定 | 默认设置，仅限 Codex。显式超时值保留旧行为 |
| 初次协调者超时 | [同号续办](../tests/test_coordinator_resume.py)与[已绑定聊天](../tests/test_coordinator_route.py)核对重复请求、执行锁、证据及轮次 | 普通 Git Android 功能单，classic-v1，合同未形成，最后一次超时且自动重试耗尽。须明确要求 |
| 恢复后进入开发 | [多模块交接](../tests/test_android_scope.py)与[恢复实测](refactoring-v0.2.md#首次分析超时后的原单恢复)核对已读源码与首步选择 | 自动单的多模块路径只到隔离草稿。真实单分两段执行，最终自动交接用同单副本离线回放 |
| 发布验收条件 | [安装与默认参数检查](../examples/model-recovery/installed_defaults.py)核验包内实现及成功回执 | 仅包检查无法证明真实模型交付。另需记录实单、执行来源和安装摘要 |

## v0.2.2 正式版

| 能力 | 适用范围 | 代表证据 | 尚缺验证 |
| --- | --- | --- | --- |
| 按需读取与输入限制 | 已有原单合同、澄清和可读 Git 基线，按 Gradle 模块关系查询 Android 源码；调用前检查输入体积。 | [发现与限制回归](../tests/test_android_scope.py) · [模型输入边界](../tests/test_codex_input_limit.py) | 首次大项目发现前的自动恢复、更多模块和模型组合。 |
| 普通聊天原单续办 | 已登记的离线草稿、批准单项或批准批次；依赖有向顺序，同号重放。 | [普通聊天入口](guide.md#在普通聊天继续-android-离线工单) · [续办和重复请求回归](../tests/test_android_entry_resume.py) | 通用首轮离线派单；跨项目检查点迁移。 |
| 跨模块入口与统一回归 | 本地 Kotlin/JVM、JUnit、直接依赖与可提取的调用方。实际负向对照、累计补丁与证据绑定，保留协议依赖。 | [分模块回归](../tests/test_android_entry_runner.py) · [证据绑定](../tests/test_android_entry_pin.py) | Android 项目构建、APK、设备、真实后端和整单写回。 |

## v0.2.1 正式版验收

**已通过本地验收，等待发布确认。** [从 v0.2.0 升级](guide.md#从-v020-升级到-v021)要同时更新完整 Skill 和运行时。隔离升级期间，旧工单由原执行器完成。新装后在普通聊天里只发 `$polyflow on` 和配送需求，四岗真实执行，用户没有查询进度，聊天主动报告了岗位交接、退回补测和最终结果。

[验收记录](refactoring-v0.2.md#v021-候选包验收)区分最终包实单、模拟故障和旧版工单。正式源升级和全新安装需发布后另验。

## 本地候选 · 聊天进度和通知

**尚未发布。** [普通聊天跟进](guide.md#在聊天里跟进工单)覆盖一次文字需求在同一工单内的协调、开发、测试、评审及返工。状态给出在岗模型、动作、耗时、下一步和等待原因。运行中只显示已有交付信息。评审返工时仍可看到此前的模型恢复。

[实测记录](refactoring-v0.2.md#聊天进度和通知)区分真实岗位、模拟故障和离线演练。[进度测试](../tests/test_job_progress.py)覆盖同号接续、非消耗式读取、并行角色、拒绝错误工单、无效批准和不可用的历史数据。通知限当前回合。未实现离线推送，不承诺跨聊天自动续接或修复 Codex 主服务拥塞。

## 本地候选 · Codex 岗位调用恢复

**尚未发布，v0.2.0 安装包不含此功能。** [离线配送示例](../examples/model-recovery/README.md)经过临时打包安装、Skill、后台工单和实际单测，模型及评审答复由协议替身生成。单张工单核对用户答复时先超时、再遇到过载、最后切换已登记的备用模型。聊天状态显示原因、倒计时和尝试进度。重复答复未再次启动。

[备用协调者实测](refactoring-v0.2.md#真实备用协调者接手)只注入前两次失败。备用模型、开发、测试和评审实际调用 Codex。技术重试后在同一工单完成一次补测返工，最终 7 项通过并获批。进入返工轮后，前一轮模型恢复记录从用量明细查询。

[恢复策略测试](../tests/test_model_recovery.py)覆盖不配置备用、累计等待上限、并行任务和中断。[传输测试](../tests/test_codex_reliability.py)覆盖限流、错误回合、输入阻塞和子进程回收。[配置测试](../tests/test_fallback_config.py)核对配置冻结及耗尽后停止。边界为同一在运行的后台执行器。未验证真实服务过载时的成功率，不接管主聊天或已结束的旧工单。

## v0.2.0 正式源复验

[正式标签](https://github.com/P3rryW4ng/polyflow/releases/tag/v0.2.0)对应提交 `6574a7e0c05ab226d7051511594ff6a0f5caa87b`。GitHub Latest 清单与版本清单一致。匿名下载的 ZIP 共 408,722 字节，SHA-256 为 `57a2b3ecc81d7e29968b7d92a67934373076ad9e162476ea32f0e1663dfe6e9d`，与批准原件相同。旧版用户请先[替换整份 Skill](guide.md#从-v014-升级到-v020)。

两个隔离的普通 Codex 聊天均从 GitHub 正式源安装运行时。新聊天返回 `install`，已有 v0.1.4 运行时的聊天返回 `update`。两次均为 `local_release=false`，116 个文件与正式包逐项一致。另用旧工单的隔离状态副本回放升级、重复开启，未调用模型。原有 9 项测试、批准、绑定及 21 份工单材料保持原状。

正式源的两张展馆退票实单由测试客户端通过 Codex app-server 发送消息。每个聊天只收到 `$polyflow on` 和一条正文为空的文件消息。宿主先批准读取清单、安装或更新，再批准一次示例派单。新装传一份 Markdown，升级后把需求、后端约定、UI 说明三份 Markdown 一起发。两单均由真实四岗执行，5 条验收条件引用了各自全部来源，原聊天同轮收到终审通过和补丁位置。未写回项目。详见[正式源记录](refactoring-v0.2.md#正式源验收)。

## v0.2.0 候选包验收

### 含默认自动模式的重打包候选

使用隔离的 Codex app-server 普通聊天。由测试客户端发送消息，宿主放行本地候选的安装或升级及示例派单。运行时和完整 Skill 来自同一份源码，无专用控制台或 Polyflow MCP。正式源的复验结果另列在上方。

| 场景 | 本轮实测 |
| --- | --- |
| 升级保留原单 | 从正式 v0.1.4 配送示例的 9 项通过、已获批工单开始。更新完整 Skill 后，原聊天开启时升级，重复开启复用运行时。21 份材料、绑定、测试证据、批准和未写回状态不变 |
| 仅安装 Skill 的新聊天 | 开启后仅发 [Markdown 示例](guide.md#文档自动模式)。真实四岗核对两项业务变化和历史渠道，同轮返回工单号、12 项测试、独立终审与补丁，未写回。没有手动确认计划，也未发送查询指令 |
| 升级后同时发三份资料 | 用 v0.1.4 安装的展馆项目预置旧运行时，完整新 Skill 在同一聊天升级。下一条消息只附需求、后端和 UI 三份 Markdown。5 条验收条件引用了全部三份，四岗真实运行，候选 12 项全过，同轮通知验收，未写回 |
| 混合附件输入 | 本地安装包走真实摄取与引文校验，替身宿主和协调者收到需求、后端、UI 的 Markdown 和埋点 XLSX。行号和单元格可引用。Figma 仅保留地址，未验证界面还原或事件上报 |

### 早期候选的只读预览与手动确认

以下是纳入默认自动模式前的验收记录。从官方 v0.1.4 ZIP 起步，目标为本地 v0.2.0 包。普通聊天由 Codex app-server 驱动，测试客户端按步骤提交消息并核对每次操作。没有配置 Polyflow MCP 或专用控制台。以下结果包括真实模型调用，仅描述早期候选包。

| 场景 | 实际核对 |
| --- | --- |
| 从已批准的工单升级 | 在 v0.1.4 选择可用岗位模型，配送示例候选 8 项通过。更新整份 Skill，原聊天开启后升级运行时。工单号、候选、证据、终审和待写回状态一致，21 份工单文件未变。再次开启复用安装 |
| 从受阻的工单升级 | 旧版协调者一次请求超时。升级保留原工单及超时原因，没有隐式重跑 |
| 仅安装 Skill 后开启 | 新聊天从本地清单安装候选包，逐项核对 116 个 ZIP 条目，开启只读预览并登记全新的 Git 副本 |
| [展馆退票完整流程](guide.md#展馆退票示例) | 四岗真实执行。调用链五层，确认后更新 3 条、补建 6 条、保留 10 条。旧代码配新测试 12 项中 8 项失败，候选 12 项全过。独立评审通过后，单独确认写回临时副本。副本重新执行同一批 12 项，全部通过。写回前后严格编译均通过 |

首版已正确保留历史渠道为 `null` 时的文案。真实聊天未触发自动返工。返工仍依照[错误首版与反例](../tests/test_compatibility_integration.py)及[历史试验](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)界定。

## v0.1.4 已发布能力

[v0.1.4](https://github.com/P3rryW4ng/polyflow/releases/tag/v0.1.4) 对应提交 `173bfacd`。已用正式包验证原聊天升级和工单绑定保留。先更新完整 Skill，再在原聊天用 `$polyflow on` 更新运行时。[从 v0.1.3 升级](guide.md#从-v013-升级) · [Upgrade from v0.1.3](guide.en.md#upgrade-from-v013)

| 发布能力 | 已核验证据 |
| --- | --- |
| 普通 Markdown 工单澄清续办 | 原聊天回答后沿用工单号和原始材料。相同答复只生效一次，冲突答复拒绝。[同号续办实测](../examples/markdown-sections/README.md#普通工单在原聊天续办) · [回归](../tests/test_ordinary_clarification.py) |
| 普通 Android 工单的模块单测与同号返工 | 登记离线构建环境和锁定依赖，定位一个直接变更模块。原聊天同号返工，先实测退回问题，再执行完整模块 Gradle 回归，终审绑定实际受测补丁。[返工入口](guide.md#普通-android-工单终审退回后继续修复) · [回归](../tests/test_android_review_repair.py) |
| 普通聊天的交付摘要 | Android 实单回执回放显示补丁快照、候选标识、证据号和 25 项实测通过。开发说明单独归因。按 Git 提交验收的回归继续核对同一提交。[状态回归](../tests/test_handoff_summary.py) · [版本回归](../tests/test_version_handoff.py) |

## main 源码与独立实验

| 能力 | 验证方式 | 边界 |
| --- | --- | --- |
| 轮次与用量 | [合成多轮返工](../tests/test_android_review_repair.py) 与[计量回归](../tests/test_job_usage.py)，另有两份历史回执只读对账 | 部分旧工单缺少历史用量或起止时间 |
| 有效交付 | [合成三轮归档](../tests/test_archive.py) 核对写回与清理范围，[确认校验](../tests/test_version_handoff.py) | 未在真实 Android 业务上执行写回或清理 |
| 澄清答复 | [语义复核](../decision_review.py) 与[替代决定回归](../tests/test_decision_review.py)，另有两个真实模型合成样例 | 语义正确性仍依赖模型判断 |
| 岗位策略 | [单岗替换](../tests/test_role_strategies.py)、[新旧工单策略固定](../tests/test_console.py)及[测试岗盲测](../examples/task-graph/transfer-results.md) | 开发岗可选 `impact-v1`，测试岗可选 `generalize-v1`。后者仅在合成 Python 配送示例上实测，依赖已提供的公开上下文，选样仍会漏掉个别区间。默认均保留 `default-v1` |
| 属性补测 | [程序生成输入与独立盲测](../examples/task-graph/property-results.md)，[生成与约束测试](../tests/test_property_testing.py)，[同模板换种子](../tests/test_transfer.py) | 本地 Python unittest 配送实验。模型归纳规则，程序仅生成非负整数。固定种子可重放，换种子可能改变结果。未接入默认工单或发行包 |
| 业务边界选样 | [实测对照](../examples/task-graph/boundary-results.md)、[条件与引文核验](../tests/test_business_boundaries.py)、[预算和封存](../tests/test_boundary_trial.py) | 本地合成配送示例，支持 Python `render(days)` 中直接比较非负整数和单次赋值模块常量。未覆盖任意表达式、外部配置或跨文件常量。正式派单不自动读取额外源码 |
| 需求与旧行为冲突 | [两个真实岗位的配对验证](../examples/task-graph/schedule-conflict/README.md)、[授权与反例](../tests/test_schedule_decision.py)、[历史证据与问题绑定](../tests/test_schedule_trial.py) | 合成排产示例，独立预检目录。测试岗提供证据，协调者形成合同或提问。只核验受支持的中文排产句式和直接断言。没有接入普通正式派单、自动迁移历史测试或批准写回 |
| 历史测试更新 | [A 单精确比较与前缀对照](../examples/task-graph/schedule-conflict/history-update.md)、[变更范围和回执绑定](../tests/test_history_update.py)、[隔离执行](../tests/test_history_trial.py) | 源码实验只允许在合成 A 单副本更新一个有引文、区间和实测依据的精确字符串断言。只检验错一天的两种错误。普通工单仍禁止替换原测试。未验证多处变更、参数化测试和其他项目 |
| 同一方法多条断言 | [五条断言与两次独立评审](../examples/task-graph/schedule-conflict/multiple-assertions.md)、[静态解析与拆分](../tests/test_assertion_inventory.py)、[行级更新权限](../tests/test_assertion_trial.py) | 沿用 A 单的合成副本。只处理固定导入、一个无共享状态的方法、直接比较且输入互异的单行断言。未支持生命周期钩子、循环、动态断言或普通工单 |
| 跨业务与测试框架的历史断言迁移 | [播客单包实测](../examples/task-graph/podcast/README.md)、[语法解析](../tests/test_vitest_inventory.py)、[版本与证据检查](../tests/test_podcast_trial.py) | 本地合成题，真实测试岗选对 2 改 4 留。独立评审退回同样通过 14 项回归的放宽版。限同步、独立、直接比较的 Vitest 断言，参考实现和状态表按题设计，未接入普通工单 |
| 无预设答案的规则提取 | [展馆票实测](../examples/task-graph/gallery/README.md)、[判定测试](../tests/test_rule_contract.py)、[纯函数输入提取](../tests/test_vitest_domain.py)、[隔离和暂停](../tests/test_rule_trial.py) | 本地 TypeScript 合成题。明确版真实测试岗判对 3 改 4 留，独立评审拦截放宽版。歧义版在开发前停问。限同步纯函数、最多 64 组有限输入和可直接核对的中文文案。已另验一次原单续办。普通派单未开放历史断言自动迁移 |
| 单次答复与局部规则更新 | [原 B 复验](../examples/task-graph/gallery/resume.md)、[范围和冲突](../tests/test_rule_delta.py)、[原问题与重试](../tests/test_rule_resume.py) | 旧 B 先补建 10 个组合的结论，答复后 2 个组合重新推导。全量业务组合重测，独立评审按快照验收。本行仅记录首次续办。第二次局部修订另列 |
| 第二轮澄清与局部失效 | [B 版实测和复现](../examples/task-graph/gallery/rounds.md)、[处理入口](../examples/task-graph/rule_round.py)、[范围与旧批准检查](../tests/test_rule_round.py) | 本地合成单与模拟二次答复，真实岗位。仅重算 1 组，沿用 11 组。14 项组合回归和 7 条逐条复测通过，旧批准与放宽断言均被拦截。本行记录已有断言的局部修订，缺失时的补建另列。未接入普通工单或写回 |
| 变更输入缺少历史断言 | [窗口票复现](../examples/task-graph/gallery/gaps.md)、[覆盖核对](../examples/task-graph/rule_gap.py)、[回归](../tests/test_rule_gap.py) | 合成题与真实岗位。窗口票保留 7 条并补 1 条，用例在旧版失败，修正后 15 项组合回归及 8 条断言通过。独立评审拦截放宽版。本行记录单独补建，混合情况另列。未接入普通工单或写回 |
| 同单更新、补建与保留 | [双渠道实测](../examples/task-graph/gallery/mixed.md)、[规则核对](../tests/test_rule_mixed.py)、[测试合并](../tests/test_mixed_cases.py) | 真实四岗与合成答复。1 条更新、1 条补建、6 条保留。15 项组合回归和 8 条逐条复测通过。独立评审拒绝放宽版。限单文件、两条文案分别独占一行、1 改 1 补，未接入普通工单或写回 |
| 跨文件覆盖关系 | [三模块实测](../examples/task-graph/gallery-modules/README.md)、[逐对核对](../tests/test_coverage_relations.py)、[反例验证](../tests/test_coverage_trial.py)。4 份测试中 1 对重复、6 对独立。3 改、2 补、9 留，31 项回归通过。精确版获批，放宽版退回 | 本地实验，单个 TypeScript 包、固定渠道和前缀、直接调用一个纯函数。没有开放自动删测试、多包工程或普通工单写回 |
| 五层调用 | [对照与复现](../examples/task-graph/gallery-layers/README.md)、[解析及停机](../tests/test_layer_trial.py)、[聊天摘要](../tests/test_vitest_handoff.py) | 普通单同号返工后 18 项通过。独立迁移实验 3 改、5 补、10 留，59 项全过。7 个错误均被检出。动态反例未产生修改。限单包、有限域和唯一静态路径 |
| 普通聊天测试影响预览（两个 P0） | [实单与复现](../examples/task-graph/gallery-layers/README.md#普通聊天只预览)、[建议核对与写入保护](../tests/test_impact_preview.py)、[静态解析](../tests/test_typescript_history.py)、[聊天模式](../tests/test_skill_install.py) | 本地候选，单包 Vitest。两张同题实单分别得到 3 改、5 补、10 留和 Service 路径不明时停止。结果与历史实验逐项一致。尚未在团队项目、分支调用图和运行时依赖注入上证明可用。不自动迁移 |
| 明确确认后按原预览执行 | [五层退票复现](../examples/task-graph/gallery-layers/README.md#确认预览后原单开发)、[断言清单校验](../tests/test_impact_suite.py)、[确认和证据回放](../tests/test_impact_execution.py)、[聊天隔离](../tests/test_chat_preview.py) | 本地候选。可更新已确认的精确字符串期望、向现有直接测试文件补建用例。已测单包 Vitest 合成示例。开发确认不会自动写回。多轮续修和团队项目仍待验证 |
| 终审后确认写回副本 | [展馆实测](../examples/task-graph/gallery-layers/README.md#终审后确认写回副本)、[拒绝与重放](../tests/test_impact_writeback.py)、[回归核验](../tests/test_copy_regression.py) | 本地单包 Vitest 合成示例。原项目和副本漂移分别被拦截。副本重新执行 11 项全过。未覆盖直接写原项目、回归失败自动重试、发布与归档 |
| 已写入副本的回归续跑 | [失败与恢复实测](../examples/task-graph/gallery-layers/README.md#写回后继续副本回归)、[同号重试与中断](../tests/test_copy_retry.py)、[真实报告复核](../tests/test_copy_regression.py) | 本地维护版，限上行已登记的副本。注入一次故障后 10/11，撤销故障后同单 11/11。手改副本会拒绝，未改动文件。重复请求不再发起回归。直接写原项目和自动修改失败代码不在此流程内 |
| 代码导致副本回归失败 | [展馆退票对照](../examples/task-graph/gallery-layers/README.md#写回后自动返工)、[诊断反例](../tests/test_copy_repair.py)、[同单重测与增量确认](../tests/test_copy_repair_integration.py) | 合成首版和真实返工岗位，macOS 单包 Vitest 加受限的严格编译。只验证本次变更的一个生产文件。普通断言失败、手工重试或多处诊断不自动改代码 |
| 编译通过但副本业务输出错误 | [三单实测](../examples/task-graph/gallery-layers/README.md#区分代码测试和环境问题)、[真实 Vitest 回执](../tests/test_copy_business.py)、[归因条件](../tests/test_business_diagnosis.py)、[集成验证](../tests/test_copy_business_integration.py) | macOS 单包、单一共享函数、一个预登记的缺参调用、明确保留的原行为。首版固定回复，后续真实模型。环境对照仅覆盖 Vitest 项目配置，普通单测失败不会据此自动修改源码 |
| 写回前主动补建兼容用例 | [展馆退票示例](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)。对照旧源码、候选与不同 Vitest 配置，核对补建、返工和独立终审 | 限单包 Vitest 影响预览。一个字符串枚举参数为 `null`，其余参数对应至少两组变更。须明确保留唯一文案，已有覆盖不重复补建。已登记 `polyflowCopyCase` 的项目仍走上行的写回后检查 |
| 普通功能与缺陷 | [先复现再派开发](../tests/test_workflow_modes.py)，覆盖未复现、用例缺失、运行错误、候选失败和退回补测 | 此次实跑为 Python 隔离测试，岗位使用替身。Android 仍走专用入口 |
| 依赖调度 | [真实模型同题对照](../examples/task-graph/observed.md)、[计划校验](../tests/test_graph_plan.py)、[同单恢复与冲突](../tests/test_graph_recovery.py)、[实际回归与清理](../tests/test_task_graph.py) | 限 Git 项目、内置 Python unittest 和固定集成测试。三项开发加整体终审，最多并行两项。真实模型仅验证一组配送示例，中断及冲突使用替身。默认并行的实际收益仍待多题验证 |
| 测试岗按漏检行为补测 | [配送实验](../examples/task-graph/mutation-results.md)使用两组原测试和同一份代码，各调用一次真实测试岗。固定 8 个样本，串行组 6→8，并行组 5→8。[计分回归](../tests/test_mutation_testing.py) | 限源码检出的 macOS Python unittest 配对示例，手动指定样本。未接入默认派单，未改变原批准。其他项目和未见场景的收益待验证 |
| 自动生成与盲测 | [程序与真实风险岗对照](../examples/task-graph/blind-results.md)中，首轮 13 份样本未暴露漏检。单列的完整原测试分析另找到四份漏检，补测后两组隐藏检出均达 7/8。[规则](../tests/test_ast_mutants.py)与[盲测回归](../tests/test_blind_mutations.py) | 本地实验，生成与判分分离。正确改写共 30 次无误报。行为判据只针对配送示例，未覆盖其他项目与语言 |
