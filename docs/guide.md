# 项目配置与交付

[返回快速入门](../README.md) · [English](guide.en.md)

## 验证 v0.2.3 候选的安装与升级

正式基线为 v0.2.2。试用本地候选时，在独立的安装目录使用候选 ZIP 和对应清单。首次安装先放入候选源码中的完整 `skills/polyflow/`。从 v0.2.2 升级时，先替换整份 Skill，再在同一普通 Codex 聊天发送 `$polyflow on`。核对宿主提示中的发行来源、版本和 SHA-256 后按提示授权。正式发布后，使用对应标签的 Skill 和 GitHub Latest 发行源。

## 多文件 Android 草稿与项目原生测试

本地 v0.2.3 候选可从同一工单继续验收同一模块多个源码文件。原聊天开启 Polyflow 后明确要求继续已有单，`$polyflow status` 显示草稿文件、测试路线、Gradle 单测任务和受阻原因。候选以补丁摘要和测试证据号识别。先核对原有历史测试，再用同一套验收用例测试原版、候选和可编译的错误对照。

单测使用项目已登记的离线参数和锁定依赖。若变体无法确定或依赖缺失，请核对构建登记。实单局部通过覆盖钱包配置映射、门禁事件、两个场景的模板隔离与提示回退，以及原有门禁恢复断言。设备实际渲染、外部协议和整单其余范围仍待验证。见[原生路线](architecture.md#本地候选的原生测试路线)。

## 版本与使用范围

先核对[正式安装与升级步骤](#从普通-codex-聊天开启)。以下文档自动模式、只读预览、原单确认和副本回归需要 v0.2.0 的完整 Skill 和运行时。本次维护基线为 v0.2.2。下文另列本地候选的协调者超时恢复。

验证源码时，取同一提交的 [Skill 目录](../skills/polyflow/SKILL.md)和运行时。在仓库根目录运行 `python3 build_release.py 版本 输出目录`，版本用三段数字，输出到新的空目录。在独立测试聊天的执行环境中设置 `POLYFLOW_RELEASE_DIR` 指向该目录，`POLYFLOW_SKILL_HOME` 指向独立的安装目录。开启时核对包来源和项目路径。

## 文档自动模式

**使用 v0.2.0 配套的 Skill 和运行时。** 在下方展馆示例的准备命令中，复制完文件后即可使用普通目录，无需初始化 Git 或准备写回副本。将以下原文存为该目录里的 `requirements.md`。有 Git 的项目请使用已纳入干净基线的文档，或把文件放在登记的需求目录中。

> 展馆退票，活动取消时，已过期且未核销的票，线上购买的显示「线上复核」，窗口购买的显示「窗口复核」。其他情况和页面原有的前缀、分隔符都保持不变。历史订单渠道为 null 时沿用原有规则，活动取消且过期未核销仍显示「申请复核」。

1. 在项目根目录新开普通 Codex 聊天，发送 `$polyflow on`。核对回复中的项目目录。已有聊天沿用原绑定和只读偏好。新聊天在当前目录找 Git 或根构建文件，无匹配时仍绑定内置示例。
2. 在原聊天仅附上 `requirements.md`，正文留空。不要附加命令或确认语。宿主仍可能请求授权安装或启动工单。
3. 聊天会先显示工单号，再在同一轮报告结果。业务条件不明确时，直接回答问题，原单续办。证据不一致、环境异常或无法定位调用时，查看停止原因。原聊天被中断后可用 `$polyflow status` 查进度，没有离线推送。

本例按两个可核对的业务输入拆分，因共用同一函数，合并为一个隔离补丁。查看调用方、测试、终审和补丁位置后再验收。兼容回归被确认为代码问题，或首审退回时，最多自动返工一次。自动模式不授权写回、提交或发布。想先只看影响时，用 `$polyflow on 只读预览`。原聊天改回开发用 `$polyflow on 恢复默认派单`。

上述验证限单包 TypeScript + Vitest 的可解析静态链和单个共享函数。其他项目按现有适配器处理。文档须是聊天引用的项目或登记资料目录内独立文件，不能是符号链接或多重硬链接。仅发送文字时仍沿用原文字工单流程。

### 多份资料怎样发

同一条消息可附 1–12 份文件。例如把上面第一句放入 `requirements.md`，历史渠道约定放入 `backend.md`，页面格式放入 `ui.md`，三份一起发。后续消息不会自动并入已派的工单。埋点表也可以作为 XLSX 附上。协调者能引用行号、PDF 页码和表格单元格，仍需核实每个关键事件和字段都有验收依据。

- 支持 UTF-8 Markdown、TXT、有文字层的 PDF（需 Poppler）和 XLSX。每份最多 8 MiB，提取文字、引文定位等来源数据合计最多 190,000 字节。表格公式不会重新计算。
- 接口 JSON 或 YAML 可将相关字段、示例和约束整理到 Markdown。Figma 地址仅作文字记录。请把关键 UI 状态、文案和交互规则写入支持的文档。图片、设计节点与像素效果不在自动验收范围内。
- 自动分析会合并多份来源。当前示例需要一条可唯一核对的历史 `null` 规则。多处独立的 `null` 示例可能令分析停止。遇到这种情况请检查工单原因。

## 展馆退票示例

用 macOS、Node.js 和 npm，在解压的 v0.2.0 ZIP 或同版本源码根目录执行以下命令。将五层示例和共用的锁文件、配置放在一起，建立临时基线和独立副本。命令只在新建的临时目录生成 Git 历史。首次解析和回归需要能访问 npm 官方源，并允许启动 `sandbox-exec`。

```sh
demo="$(mktemp -d)"
mkdir "$demo/gallery"
cp -R examples/task-graph/gallery-layers/lib examples/task-graph/gallery-layers/specs "$demo/gallery/"
cp examples/task-graph/gallery-layers/package.json examples/task-graph/gallery-layers/tsconfig.copy.json "$demo/gallery/"
cp examples/task-graph/gallery/package-lock.json examples/task-graph/gallery/tsconfig.json examples/task-graph/gallery/vitest.config.ts "$demo/gallery/"
git -C "$demo/gallery" init -q --template=
git -C "$demo/gallery" add -f -- .
git -C "$demo/gallery" -c user.name=Demo -c user.email=demo@example.invalid -c core.hooksPath=/dev/null commit -qm baseline --no-gpg-sign
git clone -q --template= --no-local --no-hardlinks "$demo/gallery" "$demo/copy"
printf '%s\n' "$demo/gallery" "$demo/copy"
```

把打印的两条路径依次填入下方开启消息。若只想预览，省略副本参数。项目开关只对当前聊天生效。请在测试项目中运行，避免占用已绑定其他项目的聊天。

**先看影响，暂不开发**。在普通 Codex 聊天中指定项目并说 `$polyflow on 只读预览`。绑定后只发业务需求，再查 `$polyflow status`。例如以下三条消息。

```text
$polyflow on 只读预览，项目为 /第一条路径，写回副本为 /第二条路径
展馆退票，活动取消时，已过期且未核销的票，线上购买的显示「线上复核」，窗口购买的显示「窗口复核」。其他情况和页面原有的前缀、分隔符都保持不变。
$polyflow status
```

[五层示例](../examples/task-graph/gallery-layers/README.md#普通聊天只预览)的结果是 3 条更新、5 条补建、10 条保留。按调用方核对变更条件、断言行号、旧值与目标值。动态调用无法定位时只给出停止原因。结果依据派单时的静态快照，查询不会刷新项目，不运行 Vitest。源码或需求变化后重新预览。确认前没有交付补丁。

**项目没登记兼容用例时**，可以在上面的退票需求末尾直接补一句。

> 历史订单渠道为 null 时沿用原有规则，活动取消且过期未核销仍显示「申请复核」。

无需在 `package.json` 添加 `polyflowCopyCase`。用 `$polyflow status` 查看「兼容保护」中的[实参、预期与补建依据](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例)。测试岗根据需求、共享函数和历史断言判断是否漏测。已有相同覆盖就保留，结果已计入上方统计。

当前限一个字符串枚举参数为 `null`，其余参数与至少两组变更相符。请在聊天需求的同一句中写出 `null`、保留要求和引号内的唯一文案。依据不清或两岗判断冲突时停止。

**按这份计划开发**。核对计划后，在显示该计划的原聊天发送以下两条消息。

```text
确认按这份预览继续开发
$polyflow status
```

Skill 自动沿用展示时的工单号和预览标识。只说“继续”会再次展示计划。重复确认不会再启动。项目基线、测试或标准已变化时，需要重新预览并确认。没有可确认提示时，请先检查调用关系和补建目标是否有直接测试文件。

[本地实测](../examples/task-graph/gallery-layers/README.md#确认预览后原单开发)只在临时副本修改共享函数和计划内的测试。结果按完整测试方法、逐条断言、可达输入分别计数，不能相加。独立终审通过后，开发确认的权限到此为止。后续新单仍遵循原聊天模式。

确认补建后，兼容断言会加入原有测试文件。它必须先在旧代码上通过。如果新代码只错在这条断言，Polyflow 会对照源码和运行配置。确认是代码问题后，在同一工单保留测试、自动返工一次，重新回归并独立终审。写回仍需单独确认。

模式只作用于本聊天的后续新单。关闭再开、升级都保留选择。要让后续新单默认直接开发，说 `$polyflow on 恢复默认派单`，然后另发开发需求。在普通开发模式也可对单次需求说“本单只预览影响”。Skill 会为这一单使用 `--workflow impact-preview`。CLI 的 `run`、`chat start` 及 MCP 的 `start_job` 也支持该流程。当前限 macOS 单包 TypeScript + Vitest 和可静态核对的单链。请用引号标明目标文案。首次解析会在临时目录按锁文件安装依赖，禁用安装脚本。

**查看终审过的补丁，确认写回副本**

先准备一份独立、干净、与原项目基线文件树相同的 Git 克隆。开启时一并指定，也可以在原聊天再次开启时登记。示例消息如下。

```text
$polyflow on 只读预览，项目为 /项目绝对路径，写回副本为 /独立Git副本绝对路径
```

目标按项目登记，项目内聊天共享，不能在确认时换路径。工单仍须由已开启且绑定该单的聊天操作。按上面的步骤完成开发和终审后，先发「查看实际改动和测试结果」。核对完整差异、文件清单、副本路径、测试和终审意见，确认要写入这份副本时再发送下一条。

```text
确认将这份改动写回示例副本
$polyflow status
```

原项目或副本偏离基线时拒绝，保留现场，请针对变更重新验收。写入后会从副本重新读取项目，在隔离目录运行原 Vitest 完整套件，核对实测方法清单。若回归未通过或中断，界面会分开说明已写入和回归问题，保留副本供排查。重复确认不会再次写入或自动重试。该流程不写原项目、不暂存、不提交。[展馆退票实测和反例](../examples/task-graph/gallery-layers/README.md#终审后确认写回副本)

**写回成功，回归失败或中断**

先看 `$polyflow status`。已写入的文件和失败现场会保留。状态区分终审时通过的测试与写回后的实测，列出回归轮次和有记录的失败用例。排除运行环境故障、确认副本文件未变后，在同一聊天逐条发送。

```text
继续副本回归
$polyflow status
```

Skill 沿用已展示的工单号、写回确认标识和失败轮号。只重新运行完整测试，不重新应用补丁或调用模型。重复发送同一轮的请求只返回现有结果。若新一轮仍失败，先核对这次失败，再决定是否继续。副本已有手工编辑时停止并保留改动，请基于新版本重新验收。不要为通过校验而丢弃自己的修改。

**副本回归确认是代码错误时**

v0.2.0 的[展馆示例](../examples/task-graph/gallery-layers/README.md#写回后自动返工)可以选择启用严格编译。第一次写回后，若 Vitest 全过、严格编译只报一处本次改动的源码错误，Polyflow 会在原单复现并做对照。测试岗确认是代码问题后，开发者在隔离环境返工一次。原测试全部保留，重新测试、编译、独立评审。证据不足时保留现场，不派开发。

用 `$polyflow status` 查看归因和进度。V2 通过后，发送「查看实际改动和测试结果」，核对相对 V1 的增量。只有再回复「确认将这份改动写回示例副本」，才会更新副本并重新回归。旧确认失效。若副本有手工改动，写回会停止。普通的「继续副本回归」始终只重测。

若希望在写回后单独核对旧调用，可在已启用严格编译的单包项目中登记[副本业务用例](../examples/task-graph/gallery-layers/README.md#区分代码测试和环境问题)。派单前把 `polyflowCopyCase` 放在 `package.json` 顶层，主窗口需求仍须明确哪个旧行为应保留。确认前会展示实参和用例预期。登记后沿用这条写回后检查流程，预览不再主动补建兼容用例。

查看 `$polyflow status` 时，常规 Vitest、严格编译和独立业务用例分别显示。只有首轮写回时后者单独失败，才做源码和配置对照。若确认是代码问题，就在原单返工。测试预期不符、配置影响结果或无法确定时，保留失败副本和证据，不自动改生产代码或断言。未登记独立用例时，常规单测失败仍按原规则处理。

**开发单的交付摘要**

普通 TypeScript + Vitest 工单终审通过后，用 `$polyflow status` 查基线静态调用链，以及明确关联验收项的新增用例数、基线失败数和候选通过数。总回归另计。暂时不能确认唯一转发路径时显示“基线调用链未能确认”。这里不会自动改写旧测试。要复验原断言的同步更新、补建、保留和动态调用停止，使用[独立的五层示例](../examples/task-graph/gallery-layers/README.md#复现)。

普通 Android 单模块终审退回后允许多轮续修。先查询 `status.next_review_attempt`，再由 Skill 传入 `repair-android --expected-attempt N`。同一操作重试时沿用 N。后续再次被退回或执行中断时，用新查询的轮号明确续修。查询用量时，`active_ms` 统计执行，`user_wait_ms` 统计等待，`wall_ms` 统计总历时。缺失的时间或 token 显示未知，已知部分单列。

在 v0.2.0 的普通聊天中说“查看岗位策略”，或让 Skill 执行 `roles`。用 `set-role-strategy developer impact-v1` 开启调用方与维护成本核对，用 `set-role-strategy developer default-v1` 恢复默认策略。选择作用于同一登记项目后续新单。旧单保留原模型与策略。若派单时固定的岗位说明已改变，先恢复原文再继续。多轮返工单写回时需给回预览中的 `candidate_id` 和 `evidence_id`。

用 `set-role-strategy tester generalize-v1` 让测试者从一个具体问题归纳共同规则，自行选择有相同职责的调用方和输入范围。用 `set-role-strategy tester default-v1` 恢复。只影响该登记项目后续新单。模型只能依据本岗已获准的材料推导。策略不会自动执行变异测试。[查看盲测结果和成本](../examples/task-graph/transfer-results.md)

在源码检出中可选用[属性补测示例](../examples/task-graph/README.md#让程序为属性生成输入)。测试岗归纳规则，程序按固定种子生成非负整数。默认派单和正式安装命令保持原样。

[业务边界实验](../examples/task-graph/README.md#从业务材料发现边界)让测试岗标明导致文案变化的条件和原文依据。控制器核对条件后，在同一预算内补入边界及相邻整数。仅限本地合成配送示例，按需运行。

[需求变更冲突示例](../examples/task-graph/schedule-conflict/README.md)把本次要求、当前实现与历史断言分开核对。明确变更可直接引用，缺少会改变结果的条件时先问用户。只在独立的源码示例里启用。参考实现不代表已交付的代码。

[历史测试更新对照](../examples/task-graph/schedule-conflict/history-update.md)让测试岗按原文逐项判断，评审者独立检查实际差异。分别运行更新后的历史用例和新增边界用例，可以识别被其他测试掩盖的断言弱化。仅供源码检出中的配送示例使用。

[同一方法内的多条断言](../examples/task-graph/schedule-conflict/multiple-assertions.md)示例演示首次失败如何遮住后面的错误。程序保留原方法，同时单独运行每条独立断言。需要查看测试岗的逐条选择、独立评审意见和反例实测。

[播客离线播放实验](../examples/task-graph/podcast/README.md)演示如何在 TypeScript 与 Vitest 中核对旧断言。先看测试岗逐行引用的需求，再看两份独立评审和错误注入结果。此本地实验使用合成项目和预设的状态表。纯文字功能单保留历史测试。本地文档自动单仅在计划核验通过后更新受影响的断言。

[展馆票实验](../examples/task-graph/gallery/README.md)从参数类型确定输入范围，按需求逐条核对历史测试。先看测试岗和协调者各自的依据，再读两份评审和待澄清问题。此入口在仓库外保存实验结果。缺少业务决定时暂停。在[原目录提交答复](../examples/task-graph/gallery/resume.md#复现)可续办一次。只为待答组合重新推导目标，全部输入重新测试。此实验不写回。

如需修改已确认决定，可在该实验中[开第二轮问题](../examples/task-graph/gallery/rounds.md#复现)。用首轮问题编号和 `--revise` 提出修改意向。读取新问题后，用新编号和 `--answer` 提交局部替代的范围和文案。重交旧编号不能覆盖原决定。规则只重算受影响的组合，测试重跑全部组合，旧批准保留在历史记录中。

若目标没有历史断言，可按[窗口票示例](../examples/task-graph/gallery/gaps.md#复现)在第二轮提交答复。查看测试岗的 `additions`、开发前的失败记录和交付补丁中的新用例。程序要求旧版仅补建用例失败，新版完整回归通过。

若两个渠道同时变化，可按[双渠道示例](../examples/task-graph/gallery/mixed.md#复现)在同一答复中把两个新文案各写一行。查看每条历史断言的决定和补建依据，再核对开发前仅变更的两条断言失败。当前仅验证一次更新一条和补建一条。

要核对不同文件是否保护同一行为，按[跨模块示例](../examples/task-graph/gallery-modules/README.md#复现)运行。先看 `decision.json` 的逐条决定，再看 `witnesses.json`。同一业务输入下，`both` 记录两个断言一起失败的错误样本，`split` 记录只有一侧失败的样本。页面前缀出错时核心规则仍可通过，因此页面测试需要保留。此实验只支持一个包内的直接调用。

v0.2.0 普通工单默认按功能开发。明确要求先复现再修复时，让 Skill 在派单时加 `--workflow bugfix`，MCP 的 `start_job` 也接受 `workflow="bugfix"`。已跑的原版用例全部通过时返回 `not_reproduced`，没有开发补丁。用例未执行、跳过或遇到运行错误时需要排查测试环境。仅通用适配器支持此选项。Android 模块、设备维护和分次提交沿用各自入口。

需要按依赖拆单时，先准备干净的 Git 基线、内置 Python unittest 项目和受跟踪的 `integration/test_delivery.py`。在普通聊天明确要求按依赖串行或最多两项并行。Skill 给 `start` 加 `--graph-concurrency 1` 或 `--graph-concurrency 2`，MCP 传 `graph_concurrency`，两者均省略 `workflow`。仅当状态返回 `can_resume_graph=true` 时，按当前 `graph_attempt` 执行 `resume-graph --expected-attempt N`。重发同一请求时沿用原轮号。成功后查看本地功能分支的最终回归与终审提交，合并需另行决定。[运行串并行示例](../examples/task-graph/README.md)

源码检出可在已完成的配送对照上[按漏检行为补测](../examples/task-graph/README.md#只补测已验收的配送示例)。先离线扫描，只有补测步骤调用真实测试岗。结果保存在独立目录，原工单和批准不变。

另可[比较自动生成的错误](../examples/task-graph/README.md#自动生成错误并盲测)。此实验会额外调用真实风险分析员。完成补测并封存后，离线运行上轮的隐藏样本与正确改写。检出率和误报率仅代表配送示例。

## 从普通 Codex 聊天开启

从 [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases) 选定标签。把该标签下完整的 [skills/polyflow](../skills/polyflow) 目录安装到 Codex 的技能目录。打开普通聊天，发送 `$polyflow on`。首次使用会显示发行包来源、版本、安装位置和将绑定的项目。通过 Codex 的命令审批后，Skill 核对运行时返回的版本、聊天 ID 和项目。v0.1.4 首次默认绑定发行包内置样例的独立副本。v0.2.0 在新聊天优先识别当前项目，原聊天保留已有绑定。需要指定其他获准项目时，在开启前告诉 Skill 它的绝对路径。

开启后，在原聊天直接提开发需求。Polyflow 返回工单号，`$polyflow status` 显示同一工单的交付摘要和在岗角色。再次发送 `$polyflow on` 会检查发行清单。同版复用已装运行时，新版经批准及验证后才成为当前版本。更新失败时保留先前版本。

运行时来自 [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases)，默认安装到 `~/.local/share/polyflow`。公开安装使用同一 Release 的清单和 ZIP。本地构建测试只验证本地包。

### 从 v0.2.0 升级到 v0.2.1

**发布前仅使用隔离候选包。** 正式发布后，先备份旧 Skill 到技能目录之外，再用对应标签的完整 `skills/polyflow` 替换，包含 `SKILL.md` 和 `scripts/polyflow.py`。仅更新运行时，旧 Skill 仍会在文字派单后结束回合。

在原聊天发送 `$polyflow on`，确认目标版本为 0.2.1 再授权。核对升级前后的聊天、项目和工单号。升级不重派任务，也不会补造历史事件。已有执行器继续使用启动时的运行时。新单的提醒见[聊天跟进](#在聊天里跟进工单)。若当前聊天仍在运行，先等该回合结束再更换 Skill。

### 从 v0.1.4 升级到 v0.2.0

先将整个旧 Skill 备份到技能目录以外，用 v0.2.0 同一来源的完整目录替换，包含 `SKILL.md` 和 `scripts/polyflow.py`。普通聊天默认检查 Latest，待发布时只在隔离目录使用同一候选包。回到原聊天发送 `$polyflow on`，核对来源、目标版本和安装位置再授权。用 `$polyflow status` 比较原工单号和交付状态。重复开启应复用运行时。升级不会替你重跑受阻工单或确认写回。要切换项目，请另开聊天。

### 从 v0.1.3 升级

`$polyflow on` 会更新已安装的运行时，并保留原聊天绑定和工单。Skill 目录由 Codex 单独管理。从 v0.1.3 启用澄清答复和 Android 返工命令时，还须更新 Skill。

1. 从同一版本的已核对源码取完整的 `skills/polyflow/`。备份已装 Skill 到技能目录之外，再用同名目录替换，确保 `SKILL.md` 和 `scripts/polyflow.py` 一起更新。
2. 留在原聊天，下一回合使用更新后的 Skill，发送 `$polyflow on`。按提示批准运行时升级。用 `$polyflow status` 核对原工单号。若运行时已先升级，再次开启会复用该版本。

本地候选使用本地候选源码和发行 ZIP。公开使用正式标签时，从与运行时同版本的标签安装整份 Skill。[v0.1.4 已发布能力](roadmap.md#v014-已发布能力)

### 在原工单回答澄清问题

v0.1.4 支持普通工单在同一聊天答复。派单时可附上已登记项目目录或需求资料目录里的 Markdown。收到工单号后，用 `$polyflow status` 查看协调者的问题，再在原聊天直接回答。Skill 从当前工单读取问题号并提交原话。协调者重新核对需求和答复后才开始开发。重试同一句只返回原单，已经受理的问题不能换成另一句答复。此入口需要工单返回问题号，正式 v0.1.3 的普通待澄清回执尚无该字段。[实测和适用范围](roadmap.md)

### 在普通聊天继续 Android 离线工单

此入口自 v0.2.2 提供。升级时先更换对应版本的完整 `skills/polyflow/`，再留在原聊天发送 `$polyflow on`，核对来源、SHA-256 和目标版本后按宿主提示授权。临时验证使用单独的 `POLYFLOW_SKILL_HOME` 和候选发行目录。原聊天、已有工单和运行中执行器继续使用原登记或原版本。全新安装从相同候选的 Skill 开始，按同样的开启步骤安装运行时。

在已登记项目的普通聊天明确要求续办，并说明原工单号。运行时核对原需求、答复、固定 Git 基线、前置候选与实测证据。它自动尝试从已登记的开发草稿、已批准的离线单项或已批准的批次继续。原单如果停在大型项目首次模块发现，仍先使用下方维护入口核对检查点。没有旧工单资料时，从普通需求正常派单。

聊天内查看 `$polyflow status`，跟进当前岗位、已完成的任务、外部依赖及当前候选。通知发生在跟进工单的聊天回合。处理范围为 macOS 上已登记的 Android Git 基线、锁定的本地 Kotlin/JVM 与 JUnit、可分离的同模块逻辑及一个可从源码追踪的直接跨模块调用。报告保留后端协议、其余调用方和设备等未验范围。该入口只交付隔离补丁与离线证据，写回入口会拒绝部分交付。

历史 Android 离线回执的状态查询会在系统临时目录重建 Git 索引。宿主须允许写入临时目录。完全只读的沙箱可能显示「待重新验收」，需要在允许写临时目录的聊天环境中复查；查询不写入业务工作区。

跨模块入口受阻后，新的明确续办指令可以从已批准的批次重验该入口。聊天自行读取当前轮号。同一次请求重传只返回已有轮次，保留首次阻塞材料和后续证据。

### 从模块发现继续

**本地候选，仅限源码检出的 CLI。** 适用于已停在 `discovery` 的普通 Android 工单。需要可读的原 Git 提交、原验收合同、历次答复（如有）、已查询的离线 Gradle 模型和原始报告。在 Polyflow 源码目录执行以下命令，将 `DIR` 和 `RUN_ID` 换为对应项目状态目录和工单号。

```sh
python3 manage.py --state DIR resume-android-discovery RUN_ID
```

第一步只预览。核对验收条数、澄清次数与原提交。即使当前分支已前进，也只会基于原提交开发。决定沿用这一版后，将 `ID` 和 `SHA` 换成预览返回的完整 `checkpoint_id` 和 `base_commit`。

```sh
python3 manage.py --state DIR resume-android-discovery RUN_ID --checkpoint-id ID --base-commit SHA
```

续办时复核原材料，按需读取源码，跳过重新分析需求和运行 Gradle。用 `python3 manage.py --state DIR status RUN_ID` 查进度。看到 `development_draft` 表示首步草稿 `draft.patch` 已保存在本轮工单目录中。还没有测试或评审批准，业务工作区保持原状。

重复确认同一轮会返回原状态。若本轮执行受阻，先排除原因，再重新预览并使用新的检查点编号。输入超限时，按回执中的实际字符数和上限缩小单次读取范围。

### 从开发草稿验收一个子任务

**本地源码候选，仅限维护 CLI。** 在 `development_draft` 状态下，从原工单选一条无需 Android 环境或后端协议的规则。该入口支持同一个模块中的一份纯 Kotlin 草稿、一个新函数和一个 JVM 测试文件。需 macOS、`sandbox-exec`、Android Studio 自带的 JBR 21，以及本机 Gradle 缓存中[列出的校验版本](../android_kotlin_runner.py)，包括 Kotlin 2.2.21 和 JUnit 4.13.2。

第一行只预览。把 `AC_ID` 换成原验收编号。核对原提交、模块、草稿摘要与澄清数量，决定继续后将预览的 `pin_id` 和 `base_commit` 分别填入第二行的 `PIN`、`SHA`。第三行查询原单。

```sh
python3 manage.py --state DIR resume-android-slice RUN_ID --focus-id AC_ID
python3 manage.py --state DIR resume-android-slice RUN_ID --focus-id AC_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

`slice_passed` 仅批准本次范围。按 `result.iteration` 找到 `artifacts_dir` 下的 `round-N`，查看 `slice.patch`、`evidence.json` 与 `review.json`。对照是测试岗编写的故障样本。重复确认返回当前状态。若出现 `needs_revalidation`，原批准已失效，应核实变化并重新预览。整个流程都不能写回或代替 App 验收。

### 在原单连续验收多个离线任务

**本地维护 CLI，未发布。** 从 `slice_passed` 继续，沿用原有岗位和已核验的 Kotlin/JVM 环境。在 Polyflow 源码根目录运行第一行，只读取原单。核对原提交、原批准快照、验收与答复数量。确认在这个基线上继续后，把返回的完整 `pin_id` 和 `base_commit` 代入第二行的 `PIN` 和 `SHA`。不需要逐条指定编号、函数或测试。

```sh
python3 manage.py --state DIR resume-android-batch RUN_ID
python3 manage.py --state DIR resume-android-batch RUN_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

确认一次后，协调者逐条核对原文。程序按依赖顺序派发新增规则或独立补测，完成单项对照后统一运行新旧测试，再交给独立评审。用第三行查看进度、分工和最终结果。重复确认返回当前状态。遇到无法安全执行的步骤会保留现场并停止。

- `result.coverage` 中的 `reason` 说明分类依据，`remaining` 列出该条件还缺什么。一个条目可同时包含已验的纯逻辑和未接入的协议或页面。
- `artifacts_dir/plan.json` 保存原文引文和计划。按 `result.iteration` 进入 `round-N`，查看 `batch.patch`、`regression/result.json` 和 `review.json`。每项的 `selected.json` 指向本轮实际使用的测试尝试。
- `batch_passed` 只批准这批离线任务。证据失效时返回 `needs_revalidation`，核对变更后须重新预览并明确确认。该入口没有整单写回权限，不构建 APK。

### 在原单验证一个跨模块页面入口

**本地维护命令，未发布。** 从 `batch_passed` 继续，沿用原单状态目录、岗位和离线 Kotlin/JVM 工具链。在 Polyflow 检出中先执行第一行只读预览，核对 `integration_count`、上一批的候选标识及证据号。确认继续时，将预览返回的完整 `pin_id` 和 `base_commit` 代入第二行。第三行随时复查进度和结论。

```sh
python3 manage.py --state DIR resume-android-entry RUN_ID
python3 manage.py --state DIR resume-android-entry RUN_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

确认后，Polyflow 从剩余 `integration` 条件点名的 ViewModel 查找同目录、同名前缀的 `*Screen.kt`。页面所在模块须直接依赖共享模块。无需指定验收编号或文件。当前只支持能从 Kotlin 源码单独提取并编译的状态类，以及用 `takeIf` 取值的可空字符串参数。

`entry_passed` 仅表示该入口的取参逻辑、原批次测试和新增测试在离线回归后通过独立终审。查看 `result.focus_id`、`target_module`、`caller`、`tests` 和 `limits`。重复确认不会重启。证据失效时，先核对原因再重新预览。未运行完整页面、Gradle 构建、设备或后端联调，不能预览写回或应用补丁。

### 普通 Android 工单终审退回后继续修复

v0.1.4 在 macOS 上验证了已登记构建环境、一个直接变更模块的 Gradle Debug 单测，以及原聊天、原工单的一轮返工。先准备匹配项目 Wrapper 的 Gradle、JDK、Android SDK 和本机离线依赖。需要固定项目属性和本地锁定 Git 依赖时，在项目状态目录执行 `python3 manage.py --state STATE register-android-gradle PROFILE.json`。依赖提交按业务基线的锁文件校验。

单测通过、终审退回后，在原聊天发送「按终审意见继续修复」。重复发送沿用同一轮返工。独立测试者先在原版和退回候选执行同一个新反例，确认行为差异后才派开发。修正候选重新执行模块单测，包括首轮全部用例和新增反例。用 `$polyflow status` 查看首轮意见、修复说明和重新绑定的终审证据。实测范围为模块 JUnit 单测。设备验证有独立的维护流程。[实测范围](roadmap.md#v014-已发布能力) · [构建环境与测试绑定](architecture.md#哪些判断由程序做)

## 在聊天里跟进工单

**本地候选，需搭配同一份源码的 Skill 和运行时。** 正式 v0.2.0 不含本节的逐步通知。

在普通聊天开启 `$polyflow on`，然后发送需求或文档。例如「请把发货天数为整数 0 时的提示改成『今天发货』，其他输入沿用现有行为。」聊天先显示工单号，随后在本轮主动报告岗位交接、断流重连、等待重试、测试结果、评审退回和最终交付状态。连续变化可能合并成一条消息。没有变化时不会反复提醒。需要业务决定时直接回答问题。

随时发 `$polyflow status` 可看在岗人员、模型、本次用时、下一步及重试与返工次数。等待时看原因和倒计时。多岗并行时分别列出。测试结果只引用已收集的实际计数。终审通过后仍需另外确认写回。

- 主聊天短时重连期间，已启动的工单可以继续。聊天恢复跟进后，从上次已报序号补读。手动查状态不会吃掉消息。
- 关掉聊天、停止当前回合或发 `$polyflow off` 后，不会继续在窗口里提醒。原单不因此取消。回到原聊天用 `$polyflow status` 查看。宿主本身过载时，Polyflow 无法替它选择主聊天模型或保证消息即时送达。
- [本地验证](../examples/model-recovery/README.md#观察普通文字工单)使用 `python3 -IB examples/model-recovery/run.py --progress`。Skill 内部的 `wait --run-id <工单号> --after <已报序号>` 只读取新增事件，普通使用无需输入该命令。

## 协调者超时或服务器繁忙

已受理工单的 Codex 岗位会自行等待。输入 `$polyflow status` 可以查看失败原因、当前尝试次数、下一次调用的模型和剩余秒数。无需再次发需求。没有备用授权时，只重试主模型一次。已授权时，主模型两次失败后可以再用备用模型一次。下一项任务仍从主模型开始。

要给协调者配置备用模型，先将 `STATE` 设为已登记项目的状态目录。用第一条命令查目录，选两个不同的 Codex 具体模型编号，分别设为 `PRIMARY`、`BACKUP`，再运行后两条命令。

```sh
python3 manage.py --state "$STATE" models
python3 manage.py --state "$STATE" set coordinator codex "$PRIMARY" --fallback-model "$BACKUP"
python3 manage.py --state "$STATE" roles
```

可用 `python3 manage.py --state "$STATE" set coordinator codex "$PRIMARY" --clear-fallback` 取消授权。MCP 对应 `set_roles` 指定岗位的 `fallback_model`，传 `null` 清除。只影响新工单。更换主模型或后端会清除旧授权。

有明确等待秒数或毫秒数时按提示等待，至少 1 秒。没有提示时依次等待 5 秒、10 秒。单次岗位调用累计计划等待上限为 600 秒，超出即停止。鉴权、配额、限流、协议或交付错误不会触发模型切换。查看 `get_usage` 中的 `technical_retry_calls` 和 `retry_wait_ms`，可区分模型重试与业务返工。

收到明确的响应流中断通知时，先允许 Codex 在原回合重连。重复断流不会延长岗位期限。重连未成功时保留仍有效的等待要求，再按次数和等待上限处理。

[离线复现](../examples/model-recovery/README.md)覆盖同一执行器内的恢复。执行器结束后不会自动重启。下节说明可由用户确认恢复的情形。

### 首次需求分析超时后继续原单

以下为 v0.2.2 之后的本地候选功能，需要配套 Skill 和运行时。在已开启的原聊天输入 `$polyflow status`。自动重试用尽后，若出现恢复提示，回复「确认在原单重试协调者」。Skill 读取本单轮号，重复发送同一轮只返回已有状态。首次合同未形成的普通 Android 功能单支持该操作，限 classic-v1。已进入澄清、发现或评审的任务应使用各自的续办入口。

管理员可通过已安装的 CLI 查询并按显示的 `coordinator_attempt` 续办。仅在 `can_resume_coordinator` 为真且用户确认时执行第二条命令。

```sh
python3 -I manage.py --state "$STATE" status "$RUN_ID"
python3 -I manage.py --state "$STATE" resume-coordinator "$RUN_ID" --expected-attempt "$ATTEMPT"
```

默认每次回合在连续 150 秒无有效输出或累计 900 秒时结束。初始化单独限时 150 秒。心跳、空白和重连通知不会刷新空闲时钟。显式设置 `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS` 仍表示固定总时限。恢复不会自动写回。

自动模式下，若续办后发现多个直接变更模块，Polyflow 会核对首次选定的源码、验收依据及首步范围。核对通过后在同一工单生成首步开发草稿。看到 `development_draft` 说明尚未测试、终审或写回。验收条件有歧义时先停下提问。记录或基线有变时停止交接，保留已取得的证据。

## 试跑 TypeScript 配送示例

1. 解压发行 ZIP，把 `examples/typescript-shipping` 复制到临时目录。也可以从同版本源码复制该目录。打开普通 Codex 聊天，发送 `$polyflow on` 并指定副本的绝对路径。
2. 在同一聊天发送「订单列表和订单详情里，剩余配送天数为 0 时都显示『今天发货』。物流页保留原文案，其他情况沿用现在的行为。」记下工单号，用 `$polyflow status` 查看运行中的岗位和终审状态。
3. 请在聊天中查看工单的实际 diff、测试和终审。也可读取该工单的状态 JSON。`delivery.diff` 显示补丁，`delivery.actual_tests` 汇总原版、带新测试的基线及候选结果，`delivery.material_files` 列出完整证据。示例从 `package.json` 找到 `check:unit`，沿用 `vitest.unit.config.ts` 和 `package-lock.json`。同一批新增测试在基线与候选上各跑一次。

本版验证范围包括 macOS、Node.js 和 npm 的单包 TypeScript 项目。项目需有源码、既有 Vitest 测试、可唯一识别的 `vitest run` npm 脚本及对应配置。适配器使用现有的 npm v2 或 v3 锁文件，只从 npm 官方 registry 安装具备完整性摘要的锁定依赖，禁用生命周期脚本，并通过 `sandbox-exec` 在禁止外网访问的沙箱中运行测试。脚本或配置无法唯一确定、安装失败或没有实际执行用例时，查看回执中的具体原因。

项目识别会列出实际导入的库，例如示例对 Zod 的导入，也会从相对导入和直接调用处提取文件、行号和目标。开发者根据需求范围判断是否修改共享规则或增加一层。评审者沿同一候选的调用关系核对这个判断。

`delivery.review.approved` 表示业务裁决，`delivery.review.maintenance_cost` 单独记录开发说明和依据。两者可以同时显示「业务通过」和「有遗漏」。例如，说明可以讲清为何保留物流旧文案，却漏掉以后新增订单入口时要选对函数。`observed` 记录现有入口的实际测试输出，`inferred` 记录从代码推断的后果，例如未来入口误用函数时的文案。旧回执缺少该项时，查询显示「维护成本：未采集」。

## 用自带项目试跑

在 Polyflow 根目录运行以下命令，选择一个全新的示例目录。这个 Python 示例只使用标准库。PDF 附件需要 Poppler 的 `pdfinfo` 和 `pdftotext`，可以用 `brew install poppler` 安装。

```sh
mkdir ../polyflow-demo && cp -R sample-project ../polyflow-demo/project
python3 manage.py init --workspace ../polyflow-demo/project --input-root ./sample-inputs \
  --standards ./standards.md --policy ./sample-policy.json --require-red --state ../polyflow-demo/state
```

在 Codex 中打开并信任输出的 `console` 目录。先发 `$polyflow on` 开启当前聊天，再发送“请按《01-配送提示.md》《02-边界验收.xlsx》《03-界面显示.pdf》实现配送倒计时，给我看测试和评审”。`--require-red` 要求新增测试先在旧代码上失败。用 `$polyflow status` 查看当前聊天绑定的工单。`$polyflow off` 关闭自动派单，已派发的工单继续运行，仍可查询。验收后再确认写回。[指标与排查](architecture.md#工单用量)

## 按工单号接手

在绑定该工单的 `console` 项目里开一个新聊天，把完整工单号作为唯一一条消息发出。首轮直接调用 `polyflow.status` 查询当前版本，无需查阅历史聊天。发送编号只会查询状态。

普通聊天用 `$polyflow status` 查看同一份交付摘要。收到「终审通过，待确认写回」后，先核对验收对象和写回目标。补丁工单显示「补丁快照」、候选标识和测试证据号，可在 `delivery.review_sources.binding` 核对同一份补丁。按 Git 提交交付的工单显示候选和终审提交，测试也须引用同一提交。

「测试岗实测」来自执行器保存的测试回执，例如「执行 25 项，全部通过」来自已验收的 Gradle/JUnit 记录。「开发者自述」是开发交付时提供的说明。历史材料缺少实测计数时，摘要显示未知。

在终端查看同一份回执时，将命令里的 `RUN_ID` 换成实际工单号。

```sh
python3 manage.py --state ../polyflow-state status RUN_ID
```

一次干净安装恢复了一张已有三个版本的 Python 维护单。新聊天首轮只调用一次 `status`，查到 V3 的定向测试 41 项全过、全量 186 项中 185 项通过和 1 项跳过。终审批准同一提交，当时的写回状态为 `not_applied`。这些数字来自原工单的验收记录。

## 在副本验证写回

这条流程适用于已有候选提交和独立终审的多版本 Python 维护单（`polyflow-native-unittest`）。准备一个独立 Git 克隆，将它检出到工单的 **base_commit**，保持工作区干净。在新的状态目录恢复原 `config.json` 和完整的 `jobs/<工单号>`，让 `init` 生成新控制台。沿用原来的 `--workspace`、资料目录及其他登记参数，在同一条 `init` 命令追加 `--writeback-copy "/绝对路径/业务副本"`。副本须有独立的 `.git` 目录和对象库。

1. 在新控制台说“预览这张工单会改哪些文件”。`preview_change` 对副本试验完整补丁，返回目标目录、文件清单、候选提交、测试证据号和终审提交。
2. 核对目标后说“确认把预览中的版本写回这个副本”。控制台将预览中的三个标识交给 `apply_change`。批准过期时会在写入前拒绝；成功时改动留在副本工作区，待你查看和暂存。
3. 在同一控制台的新聊天只发工单号。`status` 返回 `writeback_target.kind=copy` 及该目标的写回状态。重复确认同一版本返回 `already_applied`。

在一次 V3 实测中，V2 的测试证据和批准被拒；保留 V3 测试证据、只换成 V2 批准也被拒。使用 V3 批准后，实际修改 3 个源码文件、新增 3 个测试文件，与预览完全一致。新聊天只查询一次便看到副本已写回，原仓仍在基线。

## 接手并续修 Android 设备工单

这条流程支持 macOS 上单个 Android library 模块的 Debug 变体。先启动一台测试模拟器，准备工程所需的 JDK、Android SDK、与 Wrapper 匹配的 Gradle 发行版和离线依赖。设备测试使用 AndroidX Test 和 JUnit 4，Compose 测试还需要项目对应的 Compose 测试依赖。随 Polyflow 安装的 Gradle 脚本会配置测试包和 runner。

1. 在生成的控制台描述缺陷，要求“先用设备复现，开发前暂停”。为本单指定允许修改的、已在 Git 跟踪的产品文件。Polyflow 据此识别模块。也可提供只读调用方，或用 `--android-module` 指明模块。下面是等价的终端操作，请替换成自己项目中的文件路径。

   ```sh
   python3 manage.py --state ../polyflow-state run \
     --title '评论数为零时只显示图标，正数仍显示计数' \
     --android-source feature/feed/src/main/java/example/ActionBar.kt
   ```

2. 独立测试者编写设备用例。原版本实际触发业务断言失败后，状态变为 `paused_before_development`。在**同一个 console 项目**新开聊天，首条只发工单号。它调用 `status` 找回原需求、基线、模块、失败断言和下一步。此时开发者尚未启动。
3. 回复“继续原单，停在待确认写回”。`resume_android_repair` 派发开发者，保留原测试文件，在干净候选提交上跑模块 Gradle 回归和冻结的设备用例。独立评审核对实际 Git 差异、测试证据和同一提交号。
4. 用 `status` 查看批准的提交、补丁及写回状态。若一轮受阻或被退回，先看原因，再用当前失败轮次重试。正常续修使用 `python3 manage.py --state ../polyflow-state resume-android RUN_ID`，失败重试在末尾追加 `--retry-of N`。只有另行确认才会写回业务工作区。

一次干净安装用真实帖子操作栏的历史缺陷做了回放。原版本 4 项设备用例中 3 项失败、1 项通过。新聊天首轮只调用了公开 `status`。首个候选因重复实现零值判断被退回，最终提交重新通过模块单测 865 项和设备用例 4 项，独立评审批准该提交。两轮使用随安装分发的同一份设备配置。

## 一个需求按子任务提交

把控制台绑定到一个有干净基线的 Git 项目后，可以直接在同一个 Codex 窗口说：

> 新增收藏 Tab，请分两次提交。第一步按数据源顺序展示我的收藏标题，无收藏时显示空列表。第二步在首页原有 Tab 后追加「收藏」，点击进入上一步的列表。每步测试通过再提交，逐笔评审，最后跑整体回归。

主窗口用一次 `start_job` 派单，`subtasks` 数组的顺序就是交付顺序。也可以从终端派同一单。将下方的 `../android-state` 换成绑定该 Git 项目时使用的状态目录。

```sh
python3 manage.py --state ../android-state run --title '新增收藏 Tab' \
  --subtask '按数据源顺序展示我的收藏标题，无收藏时显示空列表' \
  --subtask '保留原首页，在原有 Tab 后追加收藏，点击打开收藏列表'
```

每步的源码和测试放进同一笔提交。评审通过后下一步从这笔提交开始。最后，Polyflow 对完整版本重新运行项目适配器支持的测试，并检查各步声明的新增用例都实际通过。在窗口说“列出每笔提交的测试、改动和评审意见”，或用 `manage.py status` 查看 `result.steps` 和 `result.final_regression`。在同一个窗口说“打开第 2 笔提交的实际改动”，主窗口会调用 `status(run_id, step=2)`。终端等价命令是 `python3 manage.py --state ../android-state status <任务编号> --step 2`。完整差异也可在业务仓库用 `git show <提交号>` 查看。

交付在业务仓库的本地 `polyflow/<任务编号>` 分支上，由你决定何时合并。子任务测试失败会在提交前停止；评审退回会保留对应提交和原因；最终回归失败时，整单仍待处理。发布后可用包含完整提交链和交付内容的发布版本预览归档。整单补丁模式仍按上面的“查看和写回”操作。

**用自带 Android 项目复现。** 准备示例所需的 Android SDK、JDK 和离线 Gradle 环境后运行下列命令。输出目录须为全新目录。示例固定前三个岗位的交付，以便重复比较；Git 提交和 Gradle 测试均在本机执行。添加 `--live-reviewer 你的Codex模型名` 可以让已登录的评审模型按真实提交评审。[复现环境和命令](../examples/favorites/README.md) · [示例入口](../examples/favorites/run.py)

```sh
python3 examples/favorites/run.py --output ../favorites-run
```

## 自动拆分两个独立子任务

在已登记的 Python `unittest` Git 项目中，把跨分支的整体验收保存为 `integration/test_delivery.py` 并提交到业务基线。这个文件使用 `unittest.TestCase`。调度程序只在合并候选的隔离快照中把它放进测试发现目录。

在控制台发送原始需求，并指定使用自动双子任务模式。调用 `start_job` 时用 `title` 传原话，`subtask_concurrency` 传 `2`，由协调者拆单。用 `1` 可以按同一门槛串行执行两个从共同基线开始的子任务。

```sh
python3 manage.py --state ../polyflow-state run --title "$request" --subtask-concurrency 2
python3 manage.py --state ../polyflow-state status "$run_id" --wait 10
python3 manage.py --state ../polyflow-state usage "$run_id"
```

`status` 返回实际拆单、原尝试、重排或冲突依据、最终提交、整体验收和终审。`--step 1` 或 `--step 2` 可查看子提交差异。`usage` 展开各岗位尝试和用量。成功后 `polyflow/<run_id>` 指向获准的最终提交，业务分支由你决定何时集成。程序可自动尝试一次技术恢复，失败时保留原因和证据。发布归档暂未接入。[冲突实测与复现命令](../examples/dual-conflicts/README.md)

如果状态是 `needs_clarification`，在主窗口逐字转述协调者的问题。收到答复后，调用 `answer_job`，传同一个 `run_id`、当前状态中的 `question_id` 和用户答复原话 `answer`。网络重试沿用同样的编号和原话。

```sh
python3 manage.py --state ../polyflow-state answer "$run_id" "$question_id" "$answer"
```

## 两种写法都通过测试，评审怎样判断

「首页和个人页都显示收藏数量」有两份可以运行的实现。用同一组测试验证两个页面，再让评审者看实际 diff，按需补读同一版本的调用方。示例把每份补丁、评审意见和改动计数规则的影响放在一起。[收藏数量对照实验](../examples/favorite-count/README.md) · [四条团队质量标准](../standards.md#代码质量)

## 发布后归档一单

可以用「新增收藏 Tab」在独立 Android 仓库里复现一张完整工单，从 Codex 发送需求，经历 Gradle 测试、模型评审、确认写回、Git 发布标签，再预览并确认归档。示例记录了归档后的任务目录和 Git 工作树。[同一张工单的复现步骤与结果](../examples/favorites-lifecycle/README.md)

写回后可继续保留验收材料，直到你确认已发布。届时可在主窗口说“预览归档这单，发布标签是 v1.4.0”。Polyflow 会逐个核对本次改动的文件，要求指定 Git 提交中的源码和测试与已验收的内容完全一致。如果发布前又改过同一个文件，程序会保留这单的材料。发布情况由你确认。使用普通文件夹体验示例时，需要先把交付内容纳入 Git 版本才能归档。

也可在终端操作。将任务编号和版本换成实际值，先预览。

```sh
run_id='替换为本次任务编号'
python3 manage.py --state ../polyflow-demo/state archive "$run_id" --revision v1.4.0
```

核对后，使用预览中的完整提交号确认归档。

```sh
release_commit='替换为预览返回的完整提交号'
python3 manage.py --state ../polyflow-demo/state archive "$run_id" --revision "$release_commit" --confirmed
python3 manage.py --state ../polyflow-demo/state status "$run_id"
```

确认后，程序清理这单的受管资源。归档完成时会删去需求副本、补丁、测试报告和评审意见，留下一条可按任务编号查询的发布记录。如果清理中断，使用同一个完整提交号再次确认即可继续。[归档流程](../docs/architecture.md#发布后如何归档)

### 归档已写回业务副本的 Python 版本单

在业务副本中提交获批的源码和测试，然后从绑定该副本的控制台调用 `archive_job`。预览时可把本地发布标签作为 `revision`。Polyflow 核对最新版本的测试和批准、该副本的写回回执，以及发布提交的 Git 树。核对预览中的发布提交、待删清单和保留项。

确认时使用预览返回的完整 `release_commit` 作为 `revision`，原样传入 `cleanup_manifest_sha256`，并设置 `confirmed=true`。如果用标签预览，一并传入 `release_tag` 以核对标签仍指向获批提交。Polyflow 在同一把工单锁内重新计算清单摘要。摘要或发布身份有变化时，确认会被拒绝，文件和归档索引保持原状。请重新预览并核对变化。

```sh
python3 manage.py --state "$copy_state" archive "$run_id" --revision "$release_tag"
python3 manage.py --state "$copy_state" archive "$run_id" \
  --revision "$release_commit" --cleanup-manifest-sha256 "$cleanup_manifest_sha256" \
  --release-tag "$release_tag" --confirmed
```

归档只清理清单中的工单文件和副本写回回执。业务副本的源码、测试、发布提交、标签、全部工作树，以及预览列出的保留项都保留。若清理中断，用同一个完整发布提交和已批准的摘要继续。归档后，在该副本控制台的新会话中只发送工单号。`status` 从归档索引返回 `archived`、版本号、发布提交和副本写回状态 `applied`。

### 让主窗口代管临时 worktree

在 Git 项目的任务中，可以说“给这单创建一个临时工作树，用来做收藏列表，名称用 favorites-list”。主窗口会调用 `create_worktree`，返回路径和起始提交。也可以用同一个任务编号在终端申请：

```sh
python3 manage.py --state ../polyflow-demo/state worktree "$run_id" --key favorites-list
```

同一任务用相同名称再次申请，会得到已登记的工作树。发布后预览归档时，可以看到每棵登记工作树的路径、是否可回收及原因。确认时会重新检查。比如本单有两棵，其中一棵有未提交的布局 XML，Polyflow 可以先移除干净的那棵，保留有改动的那棵和本单资料。处理完改动后，用同一发布提交再次确认即可。

新工作树以 detached HEAD 创建。若你在其中提交了子任务，先用本地功能分支保存该提交。即使目录干净，只要仍有提交仅靠这棵工作树保留，Polyflow 也会保留它。锁定的工作树、有未跟踪或被忽略文件的工作树，同样会在预览中说明原因。登记项目需要是 Git 工作区根目录；配置了本地外部内容过滤器时，工具会提示无法安全检查。

只有经此入口创建的工作树能追溯到任务。直接用 `git worktree add` 创建的、你自行维护的以及其他任务的工作树，都由各自的创建者管理。普通文件夹和四个内置岗位仍然可以沿用原有的临时副本流程。

## 换成自己的项目

```sh
python3 manage.py init --workspace "/绝对路径/你的项目" --state ../polyflow-state
python3 manage.py --state ../polyflow-state inspect
python3 manage.py --state ../polyflow-state models
```

把示例路径换成你的项目根目录，状态目录须位于源码和共享资料目录之外。初始化一次，日常在它生成的控制台派单。需要时用 `--input-root` 登记需求资料目录、用 `--standards` 指定团队标准。Git 工程使用干净的已提交基线，普通文件夹使用临时 Git 快照。若要分配 Claude Code 岗位，还需本机安装 Claude Code，并在模型列表中核对隔离运行环境的登录状态。

v0.2.2 的 Codex 岗位默认使用 150 秒固定时限。本地候选改用[空闲与总时限](#首次需求分析超时后继续原单)。如需固定时限，可在启动 Polyflow 的环境中设置 `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS`（1 至 900 秒的整数）。自定义时限从完成隔离检查、正式开始模型回合时起算，模型目录查询沿用原有时限。

### 在主窗口切换协调者

对已通过、尚未归档的工单，可以在主窗口说“把每条验收条件、原文出处和验证方法并排列出来”。新工单的 `delivery.acceptance` 保留来源片段和逐字引文。若某项仅在项目的 `QUALITY.md` 出现，先检查它对本次改动的约束；新增用户可见行为应能追溯到题面或附件。

| 在 Codex 项目控制台说 | Polyflow 做什么 |
| --- | --- |
| 查看当前协调者的分析方式和可选版本 | 显示本项目配置，旧配置默认使用 `classic-v1` |
| 把协调者切到「先提取需求、再检查冲突」 | 后续新单使用 `extract-check-v1`。同一岗位、同一模型先按原文摘录，再对照原文检查遗漏与冲突，交回验收条件和问题 |
| 把协调者切到「按 Markdown 章节分析」 | 后续新单使用 `markdown-sections-v1`。按 `##` 分章，结合段落、行号和完整标题路径合并跨章要求，或对仍有多种解释的规则提问 |
| 把协调者切回原版 | 后续新单恢复 `classic-v1`，直接从原文生成规格 |

派单时会记下所选版本；运行中的单、同一单的子任务和重试沿用该单的选择。已有控制台需使用包含这两个工具的 Polyflow 服务。通过 macOS 启动器登记的项目会固定工具包，升级步骤见[启动器说明](../macos/README.md)。

```sh
python3 manage.py --state ../polyflow-state strategy
python3 manage.py --state ../polyflow-state set-strategy extract-check-v1
python3 manage.py --state ../polyflow-state set-strategy markdown-sections-v1
python3 manage.py --state ../polyflow-state set-strategy classic-v1
```

所有策略都交回同一格式的验收条件和澄清问题。有待澄清的问题时，工单在派发开发前暂停。Markdown 策略处理 `.md` 和 `.markdown` 的 `#` 至 `######` 标题。分章后仍受单次 190,000 字节的来源 JSON 上限约束。没有 Markdown 附件时沿用直接分析。[Markdown 标题对照](../examples/markdown-sections/README.md) · [原有两种策略对照](../examples/coordinator-strategies/README.md)

- **岗位和模型。** 在窗口说“列出可用的模型和当前四个岗位的配置”，再指定要换的岗位、后端和具体模型。目录反映可选模型，每次作业的回执记录实际使用的模型。
- **岗位说明。** 仓库中 `private-roles/` 保存四份可公开分发的默认模板。团队内部文档保存在工具及业务仓库之外，用 `--private-root` 绑定包含 `coordinator.md`、`developer.md`、`tester.md`、`reviewer.md` 的独立目录。各角色收到自己的说明和公共标准。
- **技术栈。** 支持已有测试的无外部依赖 Python `unittest` 与 Node.js `node:test` 项目。单包 TypeScript 需要 macOS、Node.js、npm、`sandbox-exec`、既有 Vitest 测试、唯一可识别的 `vitest run` 脚本及配置。锁文件使用 npm 官方 registry 的完整性摘要，测试在禁止外网的沙箱中运行。[TypeScript 示例与完整条件](#试跑-typescript-配送示例) Android 适配器处理可静态识别的 Kotlin、Java、布局 XML 和 Gradle 单元测试，需要本机 JDK、Android SDK、匹配的 Gradle 和离线依赖。v0.1.4 还验证了复合构建发现、已登记环境下的离线锁定依赖，以及单模块同号返工。[普通 Android 返工范围](#普通-android-工单终审退回后继续修复)标准 Go 单模块通过 `--adapter "$PWD/adapters/go_standard.py"` 登记。执行器会报告不能执行的条件。
