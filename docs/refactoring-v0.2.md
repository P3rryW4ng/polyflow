# Polyflow v0.2 重构计划与验收

从[当前架构](architecture.md)和[已发布能力](roadmap.md)了解可用范围。本页的图描述目标，表格记录每一步实际通过的验证。设计取舍见[决策记录](decisions.md)。

**维护基线 · 2026-12-21**　`main` 收录了六阶段重构和展馆退票 P0–P6 的实现、测试和公开示例。v0.2.0 是这轮重构对应的发行版本，发布情况以 [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases) 为准。普通聊天的功能取决于安装的 Skill 和运行时，详见[能力表](roadmap.md)。

| 需要做什么 | 从哪里开始 | 如何判断完成 |
| --- | --- | --- |
| 维护当前实现 | 从 `main` 检出，记录 `git rev-parse HEAD`，阅读[实际架构](architecture.md) | 用[干净检出复测步骤](#从干净检出复测)验证目标提交，记录跳过项 |
| 复核展馆退票 | [需求与结果](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)和[集成测试](../tests/test_compatibility_integration.py) | 缺失的兼容断言在旧源码通过、在错误首版失败。冻结测试后原单修复一次，通过完整回归和独立终审才交付补丁 |
| 排查正式安装 | [正式版能力](roadmap.md#v014-已发布能力)和[安装指南](guide.md#从普通-codex-聊天开启) | 核对标签、Skill、运行时及工单回执，单独验证升级和兼容性 |

普通聊天的[影响与历史测试预览](../examples/task-graph/gallery-layers/README.md#普通聊天只预览)已延伸到同号确认开发、写回前补测、独立终审和另行确认副本写回。[展馆退票](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)已验证一种超出类型声明的旧调用。下一步在另一份真实结构中复核误判、漏判与无法确认的比例，不将单一示例的结果推广到任意业务调用。

## 从哪里接手

重构前的正式基线为 `v0.1.4`，提交 `173bfacd2478cde4a6c00eb59cd2f303f2b10847`，源码树 `a406e1041b809afb887cbd3098f240806216e09b`。维护时先查 `git status --short --branch`，保护已有改动。用 `git diff --stat v0.1.4..HEAD` 核对源码与正式版的差异。复现某次结果时固定对应提交号。

```mermaid
flowchart LR
    A["1 基线与文档"] --> B["2 工单与轮次"]
    B --> C["3 有效交付与需求"]
    C --> D["4 岗位策略"]
    D --> E["5 流程编排"]
    E --> F["6 依赖调度"]
```

| 阶段 | 状态 | 通过条件与验证依据 |
| --- | --- | --- |
| 1 基线与文档 | 已验收 | 比对发布树和旧目录，保留差异，记录基线回归。新会话能从文档独立找到入口、目标和下一步。 |
| 2 工单与轮次 | 已验收 | 三轮、重试、并发、中断、重新接手及旧记录。各轮只计一次，缺失用量可辨认。 |
| 3 有效交付与需求 | 已验收 | 退回、通过、候选变化、错误批准和归档预览。答复缺失或与验收含义相反时阻止交付。 |
| 4 岗位策略 | 已验收 | 保持模型、项目、需求与验收相同，单独替换开发策略。验证契约、错误归因和岗位隔离。 |
| 5 流程编排 | 已验收 | 功能开发和缺陷修复共享执行机制。验证原版复现、测试失败、退回续修和已有设备门槛。 |
| 6 依赖调度 | 已验收 | 合成项目四项任务串并行对照。核对依赖调整、冲突、失败恢复、计量、资源及最终提交。 |

每阶段按输入、实际结果、剩余边界和证据位置更新本表。运行定向与必要的全量回归，保存本地可恢复检查点。标清实单、回放、合成测试、替身及跳过原因。确认行为后再更新架构与能力表。

## 长期原则

用户在一个普通聊天提出需求，可以从另一个会话凭工单号在同一项目接手。四岗各有独立上下文、模型、策略和私有说明，共用团队标准。程序确定身份、权限、版本、调度与实际执行结果。模型判断需求含义、技术选择和风险。

- 协调者保留原文和出处，发现会改变行为的歧义就先提问。每个有效的业务决定应能追溯到验收条件与验证方式。
- 开发者沿调用关系判断影响范围，自主决定复用还是扩展。遵循[职责、健壮性、扩展性和设计适度](../standards.md)，清楚解释本次选择。
- 测试者根据公开行为独立设计断言。执行器运行项目自己的测试，记录真实结果。评审者核对原文、实际差异、调用方和同一版本的证据，区分实测与推断。
- 多个岗位实例可并发，依赖和冲突需要证据。用户决定业务取舍、写回、合并、发布和归档。归档仅处理本单受管资源，保留可按编号查找的精简索引。

## 目标架构

一个本地 Python 程序内按职责划分模块。接口与实现可以逐步迁移，目录名服从实际依赖。

```mermaid
flowchart TD
    I["用户入口 · Skill / MCP / CLI"] --> C["调度核心 · 工单、依赖、执行与授权"]
    C --> R["岗位 · 协调、开发、测试、评审"]
    R --> P["模型接入 · Codex / Claude Code"]
    C --> E["工程能力 · 发现项目、构建、Git、设备、回收"]
    C --> S["持久化 · 需求、轮次、证据、用量、索引"]
    P -->|结果及调用回执| R
    R -->|受约束的产物| C
    E -->|实际运行记录| C
```

各入口调用相同的应用操作。岗位通过契约交换材料，模型后端提供隔离调用和用量。项目适配器掌握具体技术栈，统一核心依据真实证据决定能否继续。私有岗位正文只投递给本岗，公共记录只保留必要的标识、版本及摘要。

## 工单如何推进

工单保存原始需求、用户决定与有效规格，子任务保存自己的执行轮次。工作进程结束后，工单仍可能等答复或待返工。查询应说明当前执行到哪里、为什么停下、下一步可做什么、哪些证据可沿用。

```mermaid
flowchart TD
    A["已创建"] --> B["需求分析"]
    B -->|有歧义| C["等待澄清"]
    C -->|同单答复| B
    B -->|明确| D["待执行"]
    D --> E["开发与测试"]
    E -->|暂停或受阻| F["记录停点和恢复条件"]
    F -->|核验后续办| D
    E -->|通过| G["独立终审"]
    E -->|测试失败| H["待返工"]
    G -->|退回| H
    H -->|新轮次| D
    G -->|批准| J["已验收，待用户确认"]
    J -->|确认目标与版本| K["已写回或已合并"]
    K -->|核验发布版本| L["已发布"]
    L -->|预览并确认| M["归档中"]
    M --> N["已归档"]
```

图中写回、分支合并和归档按工单支持范围提供。一次操作的确认仅适用于该操作及其目标版本。

## 轮次、版本和用量

```mermaid
flowchart LR
    J["同一工单"] --> A["首轮 · 候选 A"]
    A --> B["证据 A · 退回"]
    B --> C["返工 · 候选 B"]
    C --> D["证据 B · 批准"]
    D --> V["有效交付 B"]
    A --> U["累计用量"]
    C --> U
    V --> Q["状态、写回及归档校验"]
```

每次实质执行产生独立记录。相同请求的重复传输复用结果。候选可由补丁快照或 Git 提交标识。需求、基线或候选变化后重新判断批准是否有效。处于新一轮的工单应能解释历史批准为何不可用于本轮。

计量反例取自同一张 Android 工单的两份历史回执。首轮 6 次、180,519 token、985,501 毫秒，返工 4 次、132,624 token、929,981 毫秒。合计应为 10 次、313,143 token、1,915,482 毫秒运行时间。等待用户的时间单列。并行时整单耗时按实际时间区间计算。缺回执时显示未知或已知下限。

验收反例使用“首页显示收藏数量和消息数量，零条时隐藏”。答复“只隐藏收藏数，消息数仍按原规则显示”须能关联到可执行断言。核对只挂在术语中、含义相反、后续替代决定和纯术语解释四种边界。

## 串行和并行怎样共用同一计划

```mermaid
flowchart TB
    subgraph S["串行 · 并发度 1"]
        direction LR
        SA["A 公共能力"] --> SB["B 订单列表"] --> SC["C 订单详情"] --> SD["D 集成验收"]
    end
    subgraph P["并行 · 并发度 2"]
        direction LR
        PA["A 公共能力"] --> PB["B 订单列表"] --> PD["D 集成验收"]
        PA --> PC["C 订单详情"] --> PD
    end
```

两组依赖关系相同。串行图表示实际执行次序，详情对列表没有业务依赖。B、C 各用独立开发、测试上下文和隔离工作区。启动时拒绝环依赖。执行中发现新依赖时凭运行证据重排，只重跑受影响的步骤。冲突由开发者按既定需求处理，缺少业务优先级时交需求方决定。最终合并版本重跑完整回归并终审。

对照时冻结题面、项目、模型和验收条件。记录整体及逐岗耗时、Token、等待和返工、资源回收与最终版本。单个样本的结论仅适用于本次试验。

### 阶段 1 的本地验证

核对 v0.1.4 提交和源码树后，在固定检出建立基线。旧目录 24 项差异连同 Git 历史已独立保存并校验。原生环境启用离线 Gradle 合成工程，233 项中 232 通过，1 项因可选 pypdf 跳过。安装和升级定向 4 项通过。独立上下文只读维护文档，正确识别维护入口、目标和下一阶段。

### 阶段 2 的本地验证

三轮 Android 模拟返工、双线程重复续修、进程中断、旧格式和安装入口回归通过。40 项入口与流程定向通过，另跑 17 项轮次和计量用例（含重叠）。只读回放两份真实用量导出，合计 10 次、313,143 token、1,915,482 毫秒，原记录未提供等待时间。应用项目未运行。证据见本地审计目录 usage-replay.json、s2.log、s2b.log。

### 阶段 3 的本地验证

有效交付统一选择，增加普通单答复语义复核。真实 gpt-6.2-astra 在两个独立上下文分别接受“仅隐藏收藏数”、拒绝“同时隐藏消息数”，仅代表两个合成样例。相同问题答复已关联验收编号。受管三轮合成工单通过 Git 写回和归档演练，Android 构建与岗位采用替身。82 项定向及更新后的 56 项交叉回归通过。见 s3_live.json、s3b.log、s3c.log。

### 阶段 4 的本地验证

岗位策略已从模型选择与工程权限中拆出。相同合成输入、模型与验收契约的四岗对照只有开发投递不同。新派单固定私有说明摘要。49 项入口、归档等回归通过。修正定向测试的 PYTHONPATH 后，39 项交叉测试通过。见 s4a.log、s4c.log。真实开发者补充对照另记。

同一套三页面 TypeScript 配送示例交给真实 gpt-6.2-sol 的两种开发策略。原版 Vitest 10 项中 2 项失败，两版候选均 10/10。两版都新增订单专用函数，保留物流原文案。impact-v1 明确解释调用方选择和误用风险。首次 impact-v1 等待超时，保留原版交付，只重试失败的一侧。模型自述未纳入测试计数。本次仅比较开发者与执行器，未做双份真实四岗终审。

### 阶段 5 的本地验证

普通工单的 feature 和 bugfix 共用执行器、证据与终审。10 个真实隔离 Python 用例用岗位替身验证执行顺序，另有补测覆盖契约。定向 65 项及 55 项交叉回归均通过。设备与 Android 模块继续使用专用门槛。见 s5a.log、s5b.log。

### 阶段 6 的本地验证

交付 [依赖拆单](../graph_plan.py)、[调度和恢复](../task_graph.py)及[可复现的对照](../examples/task-graph/README.md)。仅对显式启用的内置 Python unittest Git 项目开放。开发节点支持 1 至 11 项，另有一个系统集成步骤。通过计划验收的规模与实际并发数分开记录。

| 同题对照 | 整单执行 | 岗位调用 | 返工 | 最终回归 | 清理 |
| --- | --- | --- | --- | --- | --- |
| 串行 | 4.161 秒 | 8 | 0 | 5/5 | 本单 4 棵工作树 |
| 最多并行两项 | 3.390 秒 | 8 | 0 | 5/5 | 本单 4 棵工作树 |

两次基线、计划、最终文件树和 diff 一致。各自的测试、终审及分支指向同一提交。真实执行 Git 与隔离单测，岗位使用固定替身，模型 token 为未知。一次测量不能预测真实团队的提速。另测同段冲突、运行时依赖、业务优先级澄清、集成失败、中断后只补未完成任务、答复不重复消费、终审完成后恢复、保护用户工作树和未保存内容。见 graph/verified.json 和 s6_final.log。

## 从干净检出复测

在 macOS 上从仓库根目录运行。需要 Git、Python 3.11+、Node.js、npm 和系统 `sandbox-exec`。将锁定的 TypeScript 与 Vitest 装进同一个临时目录，避免把依赖放进示例源码。

```sh
git rev-parse HEAD
kit="$(mktemp -d)"
cp examples/task-graph/gallery/package.json examples/task-graph/gallery/package-lock.json "$kit/"
(cd "$kit" && npm ci --ignore-scripts --no-audit --no-fund)
export POLYFLOW_TYPESCRIPT_PATH="$kit/node_modules/typescript"
PYTHONPATH=tests python3 -B -m unittest -v test_compatibility test_compatibility_integration
```

定向集成测试使用固定岗位回复，实际执行 Vitest。核对错误首版、正确首版、配置干扰、未获准代码和返工后仍失败五种路径。只看到跳过时先检查平台和依赖。真实模型的历史结果与脚本模拟的部分见下方 P6 记录。

如果多个已知静态调用同时报告“无法确认唯一静态调用”，先检查宿主是否允许子进程启动 `sandbox-exec`。出现 `sandbox_apply: Operation not permitted` 时，在允许该命令的 macOS 环境复测，保留 Polyflow 的隔离检查。解析未完成时不能据此判定业务代码使用了动态调用。

在同一终端继续全量回归。完整覆盖需要可选 PDF 工具和 `pypdf`，以及可离线使用的 Gradle 8.13 和 JDK。下列开关启用合成复合构建测试，不需要团队 Android 工程。

```sh
POLYFLOW_RUN_REAL_GRADLE_TESTS=1 python3 -B -m unittest discover -s tests -v
```

**2026-12-18 入库复核**　94 个测试模块分组执行，共 592 项通过，无失败、无跳过。从 Git 暂存区导出源码后，另跑兼容检查、影响预览、历史断言和边界实验等 41 项，全部通过。首次导出复测受宿主嵌套沙箱限制，换到允许启动隔离进程的环境后，同一批用例通过。另核对本地打包的 100 个文件及版本标记。未重复调用真实岗位，未发布新版。

## 本地验收结论与接手顺序

下列数字记录各阶段当时的实测范围。日志、模型原始回执和阶段备份保存在仓库外，文中的本地文件名只供溯源。公开复测使用本仓库的源码、示例和测试。

六阶段本地候选均已完成，当时的正式发布基线为 v0.1.4。阶段六全量回归启用了合成 Gradle 工程，300 项中 299 通过，1 项因缺少可选 pypdf 跳过。另在一次性环境装入该依赖，文档读取 8 项通过，含跳过的空白与加密 PDF 用例。测试包解压后 8 个新模块均可独立导入。见 final.log、optional-pdf.log 和 packaging-check/check.json。

后续[测试岗变异实验](../examples/task-graph/mutation-results.md)沿用已批准的合成配送示例。两个独立测试上下文分别补 2 和 3 条，原测试检出 6/8 和 5/8，补测后各 8/8。主实验 108 次隔离执行，额外离线回放结论一致。新增用例未并入原交付。工具定向 28 项通过，全量启用合成 Gradle 与临时 pypdf，306 项通过、0 跳过。证据见 mut-targeted.log、mut-full.log 和 mutation-shipping/independent-verification.json。下一步在其他需求上预留未知反例，单列误报与模型增量开销，再判断是否值得接入常规验收。

本地[自动生成与盲测](../examples/task-graph/blind-results.md)已完成。程序生成 8 份，风险分析员再提 5 份，原测试都能发现。单列的完整测试分析各复现 2 份漏检，补测后隐藏检出均为 7/8。30 次正确版本核对未见误报。定向 23 项、全量 317 项均通过，全量含合成 Gradle 和临时 pypdf。见 blind-targeted.log、blind-full.log、blind-mutation/evaluation/scores.json 和 blind-mutation/integrity-metrics.json。下一题优先核对共享规则在不同调用方和输入上的一致性，另选未见过的反例。仍按需启用。

本地[测试岗归纳策略](../examples/task-graph/transfer-results.md)已在同一条漏检上做两组配对。默认策略各检出新盲题 1/12，新策略分别为 10/12 和 6/12。两种策略各 10 次正确对照无误报。定向 35 项和全量 322 项全部通过。见 transfer-targeted.log、transfer-full.log 和 rule-generalization/verification.json。注册表保持默认策略。下一步用不同任务验证如何根据已有输入约束选择近边界和较远输入，同时控制生成成本，不把盲题数值写成通用要求。

本地[属性补测](../examples/task-graph/property-results.md)沿用上述归纳策略，在两套原测试上各做一次模型选数和程序供数。新题中原判据能复现 11 个错误。两组共检出 15/22 和 20/22 次，各 10 次正确对照无误报。补充空文案判据仅复现第 12 题，两种策略均漏检该题。主批和两次换种子均漏掉仅第 60 天触发的错误。逐页输入校验收紧后，离线回放 588 次执行结果一致。全量 333 项通过，含合成 Gradle 和临时 pypdf。最终定向 47 项通过，含新增一项逐页输入检查，去重覆盖当前全部 334 项。见 props-full.log、props-targeted-verified.log、property-suite/verification.json、property-suite/replay-verified.json 和 property-suite/test-coverage.json。下一步在新题上比较同预算选样和契约中明示的特殊值，保留按需启用。

[测试岗主动识别业务边界](../examples/task-graph/boundary-results.md)已完成本地实验。原例只识别出零天。扩展配送示例的两份独立回答都依据原文、同版代码和旧测试识别预售起点及排产上限。每个入口同样使用 96 个输入，各组主批检出从 7/12 提升到 11/12。交换断言和数据确认收益来自选数。正确对照每种方案各 14 次，均无误报。测试岗时间与用量上升，保留按需运行。全量 345 项和定向 58 项通过，无跳过。离线回放 800 次执行的结果和首次一致。见 boundary-full.log、boundary-targeted.log、boundary-suite/verification.json、boundary-suite/replay-verified.json。下一步用新题检查需求引文与代码不一致时的处理，避免把错误的旧逻辑当成验收依据。

[需求和旧行为冲突预检](../examples/task-graph/schedule-conflict/README.md)已完成本地双单对照。两张合成排产单只改需求第 5 行，测试岗和协调者分别使用真实独立上下文。A 引用原文直接确定第 91 天切换，旧实现按新要求实测第 85 至 90 天失败，临时参考实现通过 13 项新测试并保留 1 条过时断言的失败。B 首轮只问首次切换日，答复前没有生成目标数据。定向 56 项及全量 360 项通过，无跳过。证据在 `conflict-targeted.log`、`conflict-full.log`、`requirement-conflict/paired-verified.json` 和 `requirement-conflict/check-A/verification.json`。下一步在更多表达和需求内部冲突上验证拒绝与澄清，再决定是否接入普通派单和历史断言迁移。

[A 单历史测试更新](../examples/task-graph/schedule-conflict/history-update.md)完成本地专项核对。真实测试岗保留 10 个历史用例，仅替换第 85 天的过时期望。真实评审在独立上下文批准精确比较、退回只查前缀的反例。正确参考实现均通过 24 项，单跑历史用例分别检出 2/2 和 0/2 个天数偏差。原工单未变。定向 54 项、全量 371 项均通过，无跳过。见 `history-targeted.log`、`history-full.log`、`history-migration/experiment/verification/result.json`、`history-migration/probe-controls/report.json`，本轮源码备份在 `history-migration/polyflow-history-source.tgz`。接入常规流程前，先验证同一方法内多处断言、保护非目标输入及跨场景复用。

[同一方法多条断言](../examples/task-graph/schedule-conflict/multiple-assertions.md)在 A 单的隔离合成副本中完成。真实测试岗按行识别 2 改 3 留。程序拆开运行发现方法级首错遮住的第 90 天旧预期。两份候选均通过 23 项组合回归，独立评审准确退回额外放宽第 84 天断言的版本。只跑历史测试时对两种天数错误分别检出 2/2 和 0/2。定向 62 项、全量 379 项均通过，无跳过。见 `multi-targeted.log`、`multi-full.log`、`multiple-assertions/experiment/verification/assertions.json`、`multiple-assertions/probe-controls/report.json` 和备份 `multiple-assertions/polyflow-multiple-assertions-source.tgz`。原单未变。涉及共享状态的测试应先验证执行顺序和独立性，再考虑自动迁移。

[播客跨业务验证](../examples/task-graph/podcast/README.md)已使用新的 TypeScript 目录结构与 Vitest 脚本完成合成对照。真实测试岗选对 2 改 4 留。精确版首次评审因单行引文包含两条断言被拒收。明确格式后沿用原决定，重新实测并独立评审。两版均通过 14 项组合回归，评审仅批准精确版。只用历史测试时，精确版检出 2/2 个错误，放宽版检出 0/2。定向 74 项、全量 386 项均通过，无跳过。见 `podcast-targeted.log`、`podcast-full.log`、`vitest-transfer/verified/verification/result.json`、`vitest-transfer/independent.json` 和备份 `vitest-transfer/polyflow-vitest-transfer-source.tgz`。下一步用未预设业务答案的第二个项目验证需求引文和修改范围，保留无法确认时停止的条件。普通单的历史测试更新仍未开放。

[展馆票规则提取](../examples/task-graph/gallery/README.md)在新的 TypeScript 单包完成真实模型实验，程序未预设业务预期表或参考实现。明确版的测试岗归纳 4 条规则，旧断言 3 改 4 留，协调者逐项独立核对 12 种输入。两个候选均通过 14 项组合回归，独立评审与程序都只接受精确版。评审后实测误显示「已过期」时，放宽版历史测试漏检。歧义版两岗均引用第 9 行，开发前暂停。共 7 个独立上下文、79,077 token，含对照组。初测后加强了否定表达与引号内疑问文案的核对，复用原回执重放通过。定向 67 项及全量 407 项均通过，无跳过。见 `rule-extraction/targeted.log`、`rule-extraction/full.log`、`rule-extraction/trial/result.json`、`rule-extraction/postcheck/checked.json` 和备份 `rule-extraction/polyflow-rule-extraction-source.tgz`。下一步可验证原问题收到答复后重新计算分歧部分，并拒绝与已明确要求冲突的答复。当前入口只负责停问，未开放自动写回。

[展馆 B 原问题续办](../examples/task-graph/gallery/resume.md)完成本地单次接续。旧回执的规则数组为空，仅用 B 旧材料先补建 10 个明确组合和 6 条断言决定。两岗收到实际答复后只重判 2 个输入与 1 条旧断言。副本反例额外改变 4 个组合，在受理前拒绝。原 B 的受测版本通过 7 条断言及 14 项组合测试，独立评审批准精确版并退回放宽版。重复答复前后 113 个文件内容及修改时间一致。定向 83 项、全量 423 项通过，无跳过。见 `rule-resume/independent.json`、`rule-resume/targeted-resume.log`、`rule-resume/full-resume.log`、`rule-resume/polyflow-rule-resume-source.tgz` 与 `rule-extraction/trial/B/status.json`。本次沿用实验目录和问题编号。下一步如需扩展，应先验证多处歧义、连续答复与中断恢复，普通工单的历史断言权限保持原样。

[展馆票第二次澄清](../examples/task-graph/gallery/rounds.md)在 B 单的隔离副本上完成。以已批准的首轮源码与测试为基线，真实协调者先问渠道、文案和替代范围。模拟答复只改线上过期未核销票。1 组失效重算，11 组连同原依据继续使用。7 条历史断言只改 1 条，14 项组合回归及 7 条逐条复验全部通过。独立评审批准精确版，退回放宽版。超范围答复在受理前被拦截。窗口票误改时，历史测试仍通过，全域回归捕获该错误。旧批准无法沿用。定向 90 项、全量 430 项全部通过，无跳过。见 `rule-rounds/independent.json`、`rule-rounds/B/status.json`、`rule-rounds/targeted-round.log`、`rule-rounds/full-round.log` 和 `rule-rounds/polyflow-rule-rounds-source.tgz`。当前仅验证显式开启第二轮且有对应历史断言的局部替代。扩展前优先验证目标缺少历史断言及评审中断时的恢复。

[展馆窗口票补建](../examples/task-graph/gallery/gaps.md)完成本地对照。沿用 B 版既有第二轮问题和首轮基线，模拟答复改为窗口票。旧实现停在没有历史行。新流程的真实测试岗收到 7 条历史断言，自行指出覆盖缺口并提出精确用例。开发前旧源码仅新增方法失败。新源码通过 15 项组合回归和 8 条逐条复测。独立评审批准精确版，退回同样通过回归的放宽版。另用真实错误输出验证只有精确版能检出。对照测试岗只换答复，改回线上票时正确选择更新旧行。旧回执复验与完成后重试通过。定向 97 项、全量 437 项均通过，无跳过。见 `rule-gaps/independent.json`、`rule-gaps/targeted-gap.log`、`rule-gaps/full-gap.log`、`rule-gaps/mutant-checks.json` 和 `rule-gaps/polyflow-rule-gaps-source.tgz`。下一步可验证同一轮兼有更新和补建，或在评审中断后复用完整证据。普通工单权限不变。

[展馆票双渠道同单验证](../examples/task-graph/gallery/mixed.md)从首轮 B 版独立复制。真实协调者提问后提交模拟的双渠道答复。测试岗逐条交付 1 条更新、1 条补建及 6 条保留的依据，2 个组合失效，10 个继续沿用。首轮代码仅第 8 和 19 行在新口径下失败。改后 15 项组合回归、8 条逐条复测及类型检查通过。独立评审批准精确版，退回放宽版。4 个故意改错的合成版本被精确断言逐一检出。单独更新和单独补建旧回执复验通过。本单完成后相同答复重提未改动 216 个文件。定向 107 项、全量 447 项全过，无跳过。见 `rule-mixed/independent.json`、`rule-mixed/mutant-checks.json`、`rule-mixed/targeted-mixed.log`、`rule-mixed/full-mixed.log` 和 `rule-mixed/polyflow-rule-mixed-source.tgz`。本地混合模式限一个文件中更新一条并补建一条。扩大范围前优先核对多文件重复覆盖与评审中断后的证据复用。

[展馆票跨文件覆盖](../examples/task-graph/gallery-modules/README.md)使用单包下 3 个生产模块和 4 个测试文件。测试岗首轮拟补建 13 条，范围检查拒绝。明确只交付本次改变且缺失的用例后，独立复测找出 1 对重复和 6 对独立覆盖，更新 3 条、保留 9 条、补建 2 条。开发前 5 条目标断言失败，开发后实际执行 7 个交付方法及 24 个临时探针，31 项全过，另跑 14 条断言全过。独立评审批准精确版，拦下丢失前缀保护的放宽版。7 个单点错误及 2 个额外渠道错接均由交付断言检出。两岗同时漏掉窗口修订、评审引用无关行的反例均被拒绝。类型检查、补丁重建、证据复验通过，原实验 120 个回执文件不变。定向 135 项、全量 475 项均通过，无跳过。见 `rule-coverage/trial/status.json`、`rule-coverage/trial/witnesses.json`、`rule-coverage/channel-errors.json`、`rule-coverage/independent.json`、`rule-coverage/patch-verification.json`、`rule-coverage/targeted-final.log`、`rule-coverage/full-final.log` 和 `rule-coverage/polyflow-rule-coverage-source.tgz`。实验未接入普通工单。下一步优先验证中间转发层存在时的入口识别，以及无法证明调用链时能否停止自动迁移。

[五层转发验证](../examples/task-graph/gallery-layers/README.md)已完成。独立实验由真实测试岗追踪 5 层，更新 3 条、补建 5 条、保留 10 条。交付方法 11 项和临时探针 48 项全部通过。独立评审接受精确版，退回同样全绿的放宽版。7 个单点错误均被检出。动态注入时在修改前停止。另一张普通工单从本地候选包运行，返工后 18 项通过。状态能展示基线函数链和关联验收项的新增用例。两条路径的需求和批准分别记录，普通单权限不变。定向 153 项、全量 493 项均通过，无跳过。见 `rule-layers/report.html`、`rule-layers/verification.json`、`rule-layers/handoff-compare/`、`rule-layers/full-layers.log` 和 `rule-layers/polyflow-rule-layers-source.tgz`。

[两个 P0 的普通聊天验收](../examples/task-graph/gallery-layers/README.md#普通聊天只预览)已完成。当前 Codex 聊天经 Skill 在两个隔离目录安装相同本地包，派单只传原话和请求编号。真实岗位对明确链给出 3 改、5 补、10 留，13 条历史判断和 5 条补建与上轮验收逐项相同。仅替换 Service 后，预览停止，未列建议。每单追加两次查询，回执及工单材料不变。未运行示例业务测试，未派开发与评审，两份项目副本均无改动。定向 63 项、全量 513 项均通过，无跳过。见 `p0-preview/trial-02/`、`p0-preview/comparison.json`、`p0-preview/preview.html`、`p0-preview/targeted.log`、`p0-preview/full.log` 和 `p0-preview/polyflow-impact-preview-source.tgz`。

[P1 确认预览后原单开发](../examples/task-graph/gallery-layers/README.md#确认预览后原单开发)已在本地候选完成。保留原单和预览材料，仅新增一次执行轮次。当前聊天的隔离 Skill 实测，脚本模拟确认，真实测试岗、开发岗和独立评审分别执行。3 改、5 补、10 留逐项一致。候选完整回归 11 个方法通过，拆分验证 18 条断言、逐层对照 48 种可达输入也全部通过。源码变化的旧确认被拒，原确认重复发送只回放。两项检查均未新增岗位调用。

首轮完成后补强了 Git 隐藏改动、签名和返回值、缺少直接测试文件、终审回放证据校验及状态展示。最终包在 `p1-confirm/trial-02/`，核对见 `p1-confirm/verified.json`，可读对照见 `p1-confirm/index.html`。定向 68 项、全量 535 项通过，无跳过。日志为 `p1-confirm/targeted.log`、`p1-confirm/full.log`。备份 `p1-confirm/polyflow-confirmed-source.tgz`。未发布，未写回。下一步优先在不同项目验证无法续办时能否给出可操作的具体原因，再单独决策写回、返工或支持其他调用结构。

[P2 终审后确认写回副本](../examples/task-graph/gallery-layers/README.md#终审后确认写回副本)在本地维护版验证。以当前聊天身份经隔离 Skill 派同一份合成需求，脚本模拟确认，四岗真实执行。批准前旧源码配新测试 11 项中 8 项失败，候选 11 项通过。独立评审通过后查看实际补丁和测试，原项目与副本分别改变源码，旧批准均被拒，保留手工改动。实验脚本还原自己改动的那一行并重新预览，确认后只写副本 6 个文件。从磁盘重读副本，用新目录和报告跑相同 11 个方法，全过。重复确认只回放。未暂存或提交，未发布。

查看 `p2-writeback/index.html`、`p2-writeback/trial-01/apply-results.json` 与 `p2-writeback/trial-01/regression-cases.json`。期间另修复了旧状态可能覆盖回归失败的问题，并以中断反例验证。最终维护包用同单状态与重复确认复验，见 `p2-writeback/recheck/verified.json`。定向 62 项、全量 548 项通过，无跳过。日志 `p2-writeback/targeted.log`、`p2-writeback/full.log`，增量备份 `p2-writeback/polyflow-copy-writeback-source.tgz`。下一步优先验证其他项目的独立副本及回归中断后如何安全重试，仍不开放原项目自动写回。

[P3 写回后原单继续副本回归](../examples/task-graph/gallery-layers/README.md#写回后继续副本回归)已在本地维护版完成。在当前聊天以隔离 Skill 和脚本模拟确认，真实四岗完成同一合成需求，候选 11 项通过。测试插件只在首次写回后的隔离执行目录生效，页面前缀错误使第 1 轮 10 项通过、1 项失败。同单副本手工改动后续跑被拒，未覆盖文件或使用失败轮号。仅由实验脚本还原该行、关闭故障条件，原单第 2 轮 11 项通过。原回执、首次失败报告和副本文件保留，重复请求未重跑，未新增模型调用。证据见 `p3-regression-retry/index.html`、`trial-01/fail-results.json`、`trial-01/drift-rejection.json`、`trial-01/three-runs.json` 及 `trial-01/retry-results.json`，后四项均在同一实验目录内。

本次同时验证受理前后进程中断。改为先写临时启动回执再整体改名，避免出现没有回执的已编号目录。中断测试采用岗位替身、模拟写入异常和真实 Vitest。最终维护包以同单回放状态、写回确认和续跑请求，核对未再次执行，见 `p3-regression-retry/recheck/verified.json`。定向 67 项，全量 553 项通过，无跳过。对应 `p3-regression-retry/targeted-final.log` 和 `p3-regression-retry/full-final.log`。本轮增量备份 `p3-regression-retry/polyflow-copy-retry-source.tgz`。本项完成，未发布，业务原项目未写回。后续维护沿用[自主收尾约定](../AGENTS.md#在-polyflow-源码仓库维护工具时)，保留用户确认边界。

[P4 写回后识别代码缺陷并原单返工](../examples/task-graph/gallery-layers/README.md#写回后自动返工)已在本地维护版走通。仅在同一聊天的隔离安装中演示，脚本模拟开发和两次写回确认。V1 使用固定岗位回复，让取消活动的过期票按渠道显示正确文案，同时留下一个编译错误。首版写回后 Vitest 11 项全过，严格编译报 TS2366。新目录重现，单独还原共享函数后编译通过。测试岗、开发岗、独立评审岗各一次真实调用，返工用时 113.418 秒，合计 76,980 token。未重复派单。V2 保留五份测试文件，11 个方法、18 条独立断言、48 组输入及严格编译均通过。拒绝首版确认。新确认后仅将一个生产文件的增量写入已登记副本，重新读取后 11 项 Vitest 和严格编译均通过。原项目、两版已保存证据及副本 Git 索引保留。重放不重复写入或重测。

证据从 `p4-code-repair/index.html` 进入。该目录下 `trial-02/` 为完整实验，查看 `fixture-control.json`、`poll-results.json`、`preview-second-copy.patch`、`apply-second-results.json`、`v2-operations.json`。预检发现公开展示信息不应参与批准摘要比较，已改为读取原始凭据。实单后补齐启动失败、旧回执和聊天版本字段兼容，最终包核对见 `recheck/verified.json`。仅对首轮写回时能落实到单一已改源码的严格编译错误自动返工一次，手工重测不调用模型。实际业务项目和其他类型故障不在本次验证范围。

首轮工具回归发现旧版写回回执缺少编译结果时仍加载了返工模块，兼容性测试失败。已按是否有编译证据分流。最终定向 77 项通过，全量 563 项通过，均无跳过。最终包涉及的诊断、编译、确认与旧版兼容另复核 10 项全过，见 `p4-code-repair/targeted-final.log`、`full-final.log` 和 `postfix.log`。本轮文件备份 `p4-code-repair/polyflow-copy-repair-source.tgz` 与摘要 `source-integrity.json`。

[P5 编译通过后的退票业务归因](../examples/task-graph/gallery-layers/README.md#区分代码测试和环境问题)已在本地维护版走通。沿用 P4 的隔离 Skill 安装方式，三张示例工单固定首版岗位回复，脚本模拟开发与副本写回确认。三单写回后均通过 11 项常规测试和严格编译，另行登记的兼容用例均失败。历史订单渠道为 `null`、活动取消且票已过期未核销时，需求保留「申请复核」。在新目录重现，分别换回旧生产文件、换成无插件配置、同时替换两者，逐次保留实际输出。仅换旧文件会使代码组与插件组都恢复。只换配置时，代码组仍显示「窗口复核」，插件组恢复「申请复核」。测试组所有实际输出都符合需求，断言误写为「窗口复核」。三个真实测试岗独立诊断，与程序判据一致。测试和配置两组保留失败现场，未派发开发和评审。

代码组在原单返工一次。真实开发岗只给 `lib/refund.ts` 增加一行缺失渠道判断，五份测试保持不变。V2 的 11 个方法、18 条独立断言、48 组输入、严格编译及同一兼容用例均通过。独立评审绑定同一受测快照。诊断至本轮终审耗时 175.461 秒，三岗合计 174,430 token。拒绝旧确认，模拟新确认只将该增量写入登记副本，重新读取后 11 项测试、编译与兼容用例均通过。重复确认没有再次写入。仅限已登记的单一缺失参数、明确保留原文和单文件返工。证据不一致或原因不清时停止。实单后收紧了预览参数和引文核对，用最终包回读三单并复核同号状态及写回保护，未重复调用岗位。

本地证据从 `p5-business-repair/index.html` 进入。三单摘要见 `verified.json`，每单的对照结果与实际岗位调用见 `business-observations.json`、`post-copy-operations.json`。增量和复测见 `trial-code/preview-second-copy.patch`、`trial-code/apply-second-results.json`，最终包核验见 `recheck/verified.json`。工具定向 91 项通过，最终全量 577 项通过，无跳过或失败，见 `targeted.log` 与 `full-final.log`。本轮文件备份为 `polyflow-business-repair-source.tgz`，摘要见 `source-integrity.json`。

[P6 写回前主动补建兼容用例](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)已在本地维护版验证。相对 P5 的代码组，只从项目清单删除了 `polyflowCopyCase`。同一份需求和错误源码，预览时未提供测试表、补丁或函数名。测试岗独立识别出已有相同文案却未保护缺失渠道。协调者另行推导同一输入。最终预览 3 改、6 补、10 留，包含一条在旧源码上必须通过的兼容断言。

在当前聊天的隔离 Skill 中模拟确认开发，固定第一次开发的错误回复，其余六次真实调用共记录 123,684 token。工单执行 228.720 秒。实际去掉新增方法的单独对照为 11/11。完整首版 11/12，只有新用例失败，两种配置均复现，换回旧源码后恢复。冻结测试补丁，原单自动返工一次。修复版通过严格生产编译、12 个 Vitest 方法、19 条分拆断言和 48 个声明域组合。独立终审核对同一快照后只预览补丁，未写回。终审后另测缺失渠道的六种状态并检查含测试的 TypeScript 源码，未替换正式证据。

本地证据从 `p6-discovery/index.html`、`verified.json` 进入。试验对照见 `without-added-case/verified.json`、`supplement/results.json`，增量见 `repair.patch`。实单后把生产源码静态校验与路径规则移到候选加载之前。最终包只读复核原单结果和证据，见 `recheck/verified.json`。集成回归核对未获准代码不执行、正确首版不返工、持续失败不循环、配置影响不改代码和证据失效保护。最终版按测试模块分组执行 592 项，全过，无跳过，见 `regression/verified.json` 及各组 `tests.log`。本轮变更备份与核对见 `polyflow-prewrite-discovery-source.tgz`、`source-integrity.json`。

### v0.2.0 候选包复核

早期候选在 `2fbeacb` 基础上将五层退票示例、共用锁文件和严格编译配置加入打包清单，新增安装后检查示例的回归。原有 592 项与新增 1 项合计 593 项通过，无跳过。两份指南中的示例命令已在 ZIP 解包目录复测，15 个文件与普通聊天实单基线一致。

[升级、首次安装和写回结果](roadmap.md#v020-候选包验收)分别记录。普通聊天使用隔离测试宿主，确认消息由测试客户端在核对每一步之后发出。四岗共 6 次真实调用，包含预览和执行，合计 98,317 token。实单没有注入错误首版，没有登记 `polyflowCopyCase`。原单的预览、候选和副本确认各自绑定不同的核对信息。副本回归比较实际方法名、锁文件和受测快照，另计 19 条分拆断言与 48 个输入组合。

### 本地自动文档单

基线为 `2fbeacb` 与工作区既有的发行候选整理。自动文档单已纳入重打包的 v0.2.0 候选。以下是开发阶段记录。新包的安装和升级单独列在[候选包验收](roadmap.md#v020-候选包验收)。

- [两条消息复现](guide.md#文档自动模式)使用 Codex app-server 普通聊天和隔离宿主。只开启，再发送桌面格式的 Markdown 文件引用，正文为空。测试宿主只批准本地安装和示例派单。核对同一轮先受理再只读等待，最终回复之后才能运行独立核验。没有预设实现、测试清单或兼容用例。
- 首次试跑在影响分析给出笼统疑问，未派发开发。补充调用方、参数映射、各层可达输入和范围检查后，两岗独立核对要改的业务项、兼容输入及由完整对照保护的保留项。没有查清原因时停止，不退回普通开发。
- 实单中，线上变化可达五层，窗口变化可达三层。共用一个函数，交付一个补丁。历史断言更新 3 条、补建 6 条、保留 10 条。原有方法 6 项通过，旧源码配新用例 12 项中 8 项失败，候选 12 项、拆分断言 19 项、可达组合 48 项分别全过。独立终审通过，项目文件未写回。
- 最终本地测试包的普通聊天只有两次用户输入。受理后同一轮自动等待 4 次，交付消息包含工单号、测试、终审和补丁路径。从发文件到通知 163 秒，工单运行 147.620 秒。四岗 6 个独立上下文，合计 99,980 token，不含主聊天。首版通过，无返工。这是单次观察值。
- [岗位替身配合实际 Vitest](../tests/test_auto_document.py)验证兼容失败、终审退回、二次退回停止、冻结测试、首审材料篡改、只读重试和旧基线。另以合成的渠道澄清答复复验同号续办到终审，重复答复无新增执行，冲突答复拒绝。工具回归启用真实 Gradle 示例、Vitest 和 PDF 依赖，96 个测试模块共 613 项通过，零跳过。

### 默认模式纳入 v0.2.0 候选

从本地发行目录重装并复核 116 个 ZIP 条目。正式 v0.1.4 的安装包与 GitHub 附件摘要一致。更新完整 Skill 后再升级运行时，原聊天工单、补丁、9 项测试及批准未变。反复开启沿用同一份安装。旧的手动候选不再用于发布。

| 隔离普通聊天的两条用户消息 | 发文档到收到答复 | 四岗 token | 返工 |
| --- | --- | --- | --- |
| 新安装开启，再附单份 Markdown | 172.63 秒 | 99,582 | 0 |
| 已安装 v0.1.4，更新 Skill 后开启，再附三份 Markdown | 167.56 秒 | 101,160 | 0 |

两单使用同一套示例代码，需求语句相同，分别存于一份或三份文件。每单 6 次真实岗位调用，未计算主聊天 token。更新 3 条、补建 6 条、保留 10 条。旧源码跑新测试 8 项失败，候选 12 项、分拆断言 19 项、可达输入 48 项全过。审批绑定各自实测补丁和证据。两单都在同轮收到结果，未要求手动推进，未写回项目。次数不足以比较速度。工具回归 96 个模块共 613 项全过，未跳过。附件边界和公开发布前的限制见[本轮实测](roadmap.md#v020-候选包验收)。

### 开始下一轮维护

1. 先复测同一提交，再选择另一份已获授权的项目验证兼容性推断。分别记录需求明确、证据不足和历史已覆盖时的补建、保留或停止决定，统计误判与漏判。保留无法确认时停止修改的约束。
2. 按[能力表](roadmap.md#main-源码与独立实验)选择入口。[真实模型配对实验](../examples/task-graph/observed.md)已完成一题。两组生产补丁相同，并行节省 52.98 秒，独立测试漏掉一个事后反例。继续按需启用。评估默认开启前，应在更多任务上交替执行顺序，比较首次通过率、检错能力、返工、等待、用量和整体耗时。
3. 本次未在真实 Android 项目进行多轮返工、跨模块调度或设备验收。批准发布后应再从公开源复核下载摘要和升级路径。评估通过与用户批准发布分别记录。
