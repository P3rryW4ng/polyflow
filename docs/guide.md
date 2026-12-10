# 项目配置与交付

[返回快速入门](../README.md) · [English](guide.en.md)

## 从普通 Codex 聊天开启

把 [Polyflow Skill](../skills/polyflow/SKILL.md) 所在的整个 `polyflow` 目录安装到 Codex 的技能目录。打开普通聊天，发送 `$polyflow on`。首次使用会显示发行包来源、版本、安装位置和将绑定的项目。通过 Codex 的命令审批后，Skill 核对运行时返回的版本、聊天 ID 和项目。默认绑定发行包内置样例的一份独立副本。要使用已经获准访问的项目，请在开启前告诉 Skill 它的绝对路径。

开启后，在原聊天直接提开发需求。Polyflow 返回工单号，`$polyflow status` 显示同一工单的交付摘要和在岗角色。再次发送 `$polyflow on` 会检查发行清单。同版复用已装运行时，新版经批准及验证后才成为当前版本。更新失败时保留先前版本。

运行时来自 [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases)，默认安装到 `~/.local/share/polyflow`。维护者可用 `python3 build_release.py 版本 输出目录` 生成清单和 ZIP。公开版本需要把两个文件一起附到对应的 `v版本` Release。验证待审代码时可设置 `POLYFLOW_RELEASE_DIR` 指向可信的本地发行目录，设置 `POLYFLOW_SKILL_HOME` 使用独立安装目录。本地包实测只验证该发行包。

### 从 v0.1.3 升级

`$polyflow on` 会更新已安装的运行时，并保留原聊天绑定和工单。Skill 目录由 Codex 单独管理。从 v0.1.3 启用澄清答复和 Android 返工命令时，还须更新 Skill。

1. 从同一版本的已核对源码取完整的 `skills/polyflow/`。备份已装 Skill 到技能目录之外，再用同名目录替换，确保 `SKILL.md` 和 `scripts/polyflow.py` 一起更新。
2. 留在原聊天，下一回合使用更新后的 Skill，发送 `$polyflow on`。按提示批准运行时升级。用 `$polyflow status` 核对原工单号。若运行时已先升级，再次开启会复用该版本。

本地候选使用本地候选源码和发行 ZIP。公开使用正式标签时，从与运行时同版本的标签安装整份 Skill。[下一版候选清单](roadmap.md#下一版候选清单)

### 在原工单回答澄清问题

v0.1.4 本地候选支持普通工单在同一聊天答复。派单时可附上已登记项目目录或需求资料目录里的 Markdown。收到工单号后，用 `$polyflow status` 查看协调者的问题，再在原聊天直接回答。Skill 从当前工单读取问题号并提交原话。协调者重新核对需求和答复后才开始开发。重试同一句只返回原单，已经受理的问题不能换成另一句答复。此入口需要工单返回问题号，正式 v0.1.3 的普通待澄清回执尚无该字段。[实测和适用范围](roadmap.md)

### 普通 Android 工单终审退回后继续修复

v0.1.4 本地候选在 macOS 上验证了已登记构建环境、一个直接变更模块的 Gradle Debug 单测，以及原聊天、原工单的一轮返工。先准备匹配项目 Wrapper 的 Gradle、JDK、Android SDK 和本机离线依赖。需要固定项目属性和本地锁定 Git 依赖时，在项目状态目录执行 `python3 manage.py --state STATE register-android-gradle PROFILE.json`。依赖提交按业务基线的锁文件校验。

单测通过、终审退回后，在原聊天发送「按终审意见继续修复」。重复发送沿用同一轮返工。独立测试者先在原版和退回候选执行同一个新反例，确认行为差异后才派开发。修正候选重新执行模块单测，包括首轮全部用例和新增反例。用 `$polyflow status` 查看首轮意见、修复说明和重新绑定的终审证据。实测范围为模块 JUnit 单测。设备验证有独立的维护流程。[实测范围](roadmap.md#下一版候选清单) · [构建环境与测试绑定](architecture.md#哪些判断由程序做)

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

运行 Codex 岗位时，默认截止时间为 150 秒。长代码交付可在启动 Polyflow 的环境中设置 `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS`（1 至 900 秒的整数）。自定义时限从完成隔离检查、正式开始模型回合时起算，模型目录查询沿用原有时限。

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
- **技术栈。** 支持已有测试的无外部依赖 Python `unittest` 与 Node.js `node:test` 项目。单包 TypeScript 需要 macOS、Node.js、npm、`sandbox-exec`、既有 Vitest 测试、唯一可识别的 `vitest run` 脚本及配置。锁文件使用 npm 官方 registry 的完整性摘要，测试在禁止外网的沙箱中运行。[TypeScript 示例与完整条件](#试跑-typescript-配送示例) Android 适配器处理可静态识别的 Kotlin、Java、布局 XML 和 Gradle 单元测试，需要本机 JDK、Android SDK、匹配的 Gradle 和离线依赖。本地候选还验证了复合构建发现、已登记环境下的离线锁定依赖，以及单模块同号返工。[普通 Android 返工范围](#普通-android-工单终审退回后继续修复)标准 Go 单模块通过 `--adapter "$PWD/adapters/go_standard.py"` 登记。执行器会报告不能执行的条件。
