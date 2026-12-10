# Polyflow 维护能力表

从这张表判断能否派单、需要准备什么，以及该看哪份回执。版本列标明代码已进入哪个正式版本，或仍处于本地候选。[当前架构](architecture.md) · [中文指南](guide.md) · [English guide](guide.en.md)

| 能力 | 已发布版本或本地候选 | 适用范围 | 已验证与证据 | 尚缺验证 |
| --- | --- | --- | --- | --- |
| 普通 Codex 聊天安装与开关 | v0.1.1 起，v0.1.3 已发布 | 安装 Skill 后在原聊天批准安装。运行时校验发行包 SHA-256。用 `$polyflow on`、`status`、`off` 管理当前聊天，关闭后已派单继续。不同聊天各自绑定工单。 | [普通聊天安装和查询](guide.md#从普通-codex-聊天开启) · [安装与隔离回归](../tests/test_skill_install.py) | 其他宿主的安装与审批流程 |
| Skill 请求 UUID 重试 | v0.1.2 起 | 同一聊天、项目和业务输入的大写或小写请求 UUID 只受理一次。输入冲突会被拒绝。CLI 和 MCP 的普通字符串 `request_id` 仍按原值识别。 | [配送重试回执](../examples/skill-retry/README.md) | 多台宿主共享同一个状态目录 |
| 普通补丁单的测试和终审 | v0.1.3 已发布 | 适配器负责运行可发现的测试。原始需求和实际引文、基线及补丁、测试证据和终审相互绑定。普通补丁可按快照和证据验收。有 Git 候选的流程还核对测试和终审提交。预览后才确认写回。 | [需求出处](../examples/scope-provenance/README.md) · [候选源码绑定](../tests/test_review_context.py) · [新会话查单](guide.md#按工单号接手) | 各适配器之外的构建和集成环境 |
| Markdown 分章和歧义检查 | v0.1.3 已发布 | `markdown-sections-v1` 用二级标题分章，并保留完整标题路径、行号和引文。有歧义时停在开发前。分章后的需求材料仍共享单次 190,000 字节上限，以编码后的来源 JSON 计。 | [同一规则的两份附件](../examples/markdown-sections/README.md) · [原文校验](../coordinator_strategy.py) | 超过单次输入容量的多轮处理 |
| 普通单澄清后在原聊天续办 | 本地候选已验证，列入下一版 | 普通聊天可提交登记目录内的 Markdown 附件。协调者提问后，原聊天用答复原话续办。保留原工单、冻结的来源及已受理答复，同一问题的重复答复不再起跑，冲突答复被拒绝。 | [普通单实测与边界](../examples/markdown-sections/README.md#普通工单在原聊天续办) · [续办回归](../tests/test_ordinary_clarification.py) | 在团队项目中验证续办。v0.1.3 已暂停且未生成问题编号的历史普通单没有兼容入口。 |
| 单包 TypeScript、npm 与 Vitest | v0.1.3 已发布 | macOS 和 `sandbox-exec`。项目有源码、原有测试、唯一可识别的 `vitest run` npm 脚本及配置，以及使用 npm 官方 registry 和完整性摘要的 v2 或 v3 锁文件。程序提取可识别的相对导入、直接调用和外部库，Agent 决定实现。 | [三入口配送示例](guide.md#试跑-typescript-配送示例) · [适配器回归](../tests/test_typescript_vitest.py) | 团队 TypeScript 项目、多包 workspace、其他包管理器或测试运行方式 |
| 维护成本回执 | v0.1.3 已发布 | 评审者依据 diff、实际调用和测试，说明开发者是否交代维护成本。业务批准独立于该项。旧回执显示未采集，实测和推断分字段记录。 | [配送示例中的读法](guide.md#试跑-typescript-配送示例) · [新旧回执回归](../tests/test_handoff_summary.py) | 更多团队调用结构中的判断一致性 |
| 有序子任务提交 | v0.1.3 已发布 | Git 业务基线。用 `subtasks` 按依赖顺序开发、测试、提交和评审，最后跑整体回归。交付本地功能分支。此模式无 `answer_job` 续办入口。 | [有序交付](guide.md#一个需求按子任务提交) · [步骤与整体回归](../tests/test_subtask_flow.py) | 在此模式中处理需求澄清 |
| 自动拆分的 Python 双子任务 | v0.1.3 已发布 | 内置 Python `unittest` 适配器，Git 基线和固定整体验收文件。并发度 1 或 2。明确依赖按证据重排或暂停，需求冲突用 `answer_job` 原单续办。交付本地功能分支，由用户决定合并。普通写回和 `archive_job` 清理不适用。 | [串并行与终审](../examples/dual-subtasks/README.md) · [冲突、重排和澄清](../examples/dual-conflicts/README.md) | 更多子任务、其他技术栈和双子任务归档 |
| Android 设备维护单 | v0.1.3 已发布 | macOS 上单个 Android library 的 Debug 变体。设备测试先复现并暂停，新会话可凭工单号查询，用 `resume_android_repair` 同号续修。设备用例、Gradle 回归和终审绑定同一候选提交。候选写回须确认。归档入口有设备维护证据校验，仍须先写回并发布。 | [单模块设备交接和维护范围](guide.md#接手并续修-android-设备工单) · [生命周期回归](../tests/test_android_maintenance.py) · [归档校验](../archive_job.py) | 设备维护单的发布后归档实跑、整包、多渠道、跨仓联调，以及与普通澄清入口联动 |
| 复合 Gradle 构建的团队 Android 普通单 | v0.1.4 本地候选 | macOS，已登记离线环境。静态发现遇到复合构建时，使用匹配 Wrapper 的 Gradle 查询主构建模块、源码、依赖和任务。 | 团队实单已从需求与模型定位直接受影响模块和 Debug 单测，并在锁定 checkout 上执行原版与候选回归。[模型查询](../adapters/android/gradle_model.py) · [改名模块回归](../tests/test_gradle_model.py) | 多个变体无法唯一确定时的自动选择，以及其他团队构建。 |
| 普通 Android 终审退回后同号返工 | v0.1.4 本地候选 | macOS，已登记离线 Gradle 环境，一个直接变更模块及其模块单测。 | 原聊天同号返工一次。原版和退回候选实测新反例，修正补丁通过首轮 24 项和新增反例，终审绑定同一补丁与证据。[中文指南](guide.md#普通-android-工单终审退回后继续修复) · [English guide](guide.en.md#rework-an-ordinary-android-job-after-review) · [幂等与证据回归](../tests/test_android_review_repair.py) | 普通工单的多模块返工、设备验收及发布后归档。 |
| Python 历史版本接手、写回和归档 | v0.1.3 已发布 | 既有多版本 Python 维护单。只发工单号查当前版本。写回副本前核对候选提交、证据号和批准提交。发布后确认清单摘要再归档，保留发布索引。 | [多版本接手和副本写回](guide.md#在副本验证写回) · [版本校验](../tests/test_version_handoff.py) · [副本归档](guide.md#归档已写回业务副本的-python-版本单) | 通用普通单的多版本登记 |
| 已发布普通单与已登记工作树归档 | v0.1.3 已发布 | 已验收、写回并发布的普通单。先预览归档范围，再按真实发布提交确认。清理只处理核验过的文件和登记的工作树。 | [Android 合成示例全流程](../examples/favorites-lifecycle/README.md) · [工作树与归档回归](../tests/test_managed_worktrees.py) | 本地候选的普通澄清单完成发布后的归档实跑 |
| 工单用量和首次通过 | v0.1.3 已发布 | 按工单列逐岗耗时、模型调用、已知 token、返工和失败。缺失用量保持未知。一张单记 0/1 或 1/1。比较提速需要同题和相同验收条件。 | [统计口径](architecture.md#工单用量) · [同题对比](../examples/favorites-benchmark/README.md) | 历史本地维护笔记中的澄清等待细分字段不在 v0.1.3 公开接口中。 |
| 团队 TypeScript 实单 | 尚待验证 | 优先选已授权、能隔离运行现有测试的单包 TypeScript 项目。只登记项目目录并提交真实待办原话。需求确有歧义时才提问。整单停在待确认写回。 | [已验收的合成 TypeScript 示例](guide.md#试跑-typescript-配送示例) | 若缺明确授权或真实待办，只索取获准的项目目录和需求原话。 |


## 下一版候选清单

v0.1.4 为本地发布候选。老用户升级须核对运行时和 Skill 是否来自同一版本。[从 v0.1.3 升级](guide.md#从-v013-升级) · [Upgrade from v0.1.3](guide.en.md#upgrade-from-v013)

| 候选能力 | 已核验证据 |
| --- | --- |
| 普通 Markdown 工单澄清续办 | 原聊天回答后沿用工单号和原始材料。相同答复只生效一次，冲突答复拒绝。[同号续办实测](../examples/markdown-sections/README.md#普通工单在原聊天续办) · [回归](../tests/test_ordinary_clarification.py) |
| 普通 Android 工单的模块单测与同号返工 | 登记离线构建环境和锁定依赖，定位一个直接变更模块。原聊天同号返工，先实测退回问题，再执行完整模块 Gradle 回归，终审绑定实际受测补丁。[返工入口](guide.md#普通-android-工单终审退回后继续修复) · [回归](../tests/test_android_review_repair.py) |
| 普通聊天的交付摘要 | Android 实单回执回放显示补丁快照、候选标识、证据号和 25 项实测通过。开发说明单独归因。按 Git 提交验收的回归继续核对同一提交。[状态回归](../tests/test_handoff_summary.py) · [版本回归](../tests/test_version_handoff.py) |
