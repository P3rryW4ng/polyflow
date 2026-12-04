# Polyflow

**中文** · [English](README.en.md)

在一个 Codex 聊天窗口里提出需求，由协调者、开发者、测试者、评审者分工交付。你可以先看代码差异、测试结果和评审意见，再决定是否将同一个版本写回项目。

Polyflow 是一套本地 Python 调度程序。它通过 MCP 接入 Codex，按岗位选择 Codex 或 Claude Code 后端，并控制每个岗位收到的资料。需求可以来自聊天、Markdown、文本、带文字层的 PDF 和 XLSX。

[安装并跑第一个需求](#在-macos-上跑第一个需求) · [接入自己的项目](#换成自己的项目) · [查看用量与耗时](#token耗时与开发速度) · [架构与资料边界](docs/architecture.md) · [近期目标](docs/roadmap.md)

![从主窗口派发配送提示需求，到临时副本验证和确认写回的流程](docs/assets/workflow.png)

## 在 macOS 上跑第一个需求

准备 Python 3.11 或更新版本、Git、Codex 桌面应用及已登录的 Codex CLI。Polyflow 直接从源码运行，内置 Python 示例无需安装 pip 包。配送示例带有 PDF，需要 Poppler 的 `pdfinfo` 和 `pdftotext`，Homebrew 用户可运行 `brew install poppler`。示例测试使用 Python 标准库和 macOS 的 `sandbox-exec`。模型使用本机已登录的提供方账号。

**1. 获取源码。** 在终端运行下面两行。也可以下载 ZIP 并解压，然后在终端进入解压目录。首次登记会记下 Python 解释器和工具的绝对路径，请先把工具放到准备长期使用的位置。[下载源码 ZIP](https://github.com/P3rryW4ng/polyflow/archive/refs/heads/main.zip)

```sh
git clone https://github.com/P3rryW4ng/polyflow.git
cd polyflow
```

想从 Finder 操作，可以在源码根目录运行 `python3 macos/build_launcher.py`，打开生成的 `dist/Polyflow.app` 后选择“试用示例”或“选择我的项目”。[图形启动器说明](macos/README.md)

**2. 建立独立的演示工作区。** 在工具根目录运行一次。下面的命令将示例复制到相邻的全新目录，便于试写补丁和重复查看结果。

```sh
mkdir ../polyflow-demo && cp -R sample-project ../polyflow-demo/project
python3 manage.py init \
  --workspace ../polyflow-demo/project \
  --input-root ./sample-inputs \
  --standards ./standards.md \
  --policy ./sample-policy.json \
  --require-red \
  --state ../polyflow-demo/state
```

**3. 在同一个窗口派单。** 在 Codex 桌面应用中打开并信任上一步输出的 `console` 目录（本例为 `../polyflow-demo/state/console`）。先说“识别当前项目，列出四个岗位和各自的模型”，核对绑定成功。在同一个窗口发送下面的需求，记下返回的工单号 `run_id`。

> 请按《01-配送提示.md》《02-边界验收.xlsx》《03-界面显示.pdf》实现物流发货倒计时。完成后给我看源码 diff、实际测试结果和评审意见。

三份示例资料约定整数工作日的显示方式。负数显示“已过期”，0 显示“今天”，1 显示“明天”，2 或更多显示实际天数和“ 天后”。初始源码保留旧的非负天数显示方式，便于观察本次需求应产生的改动。启用 `--require-red` 后，至少一条新增测试要在旧版上真实失败，候选版须通过验证。

**4. 查看和写回。** 在同一个窗口说“列出修改了哪些文件，以及哪条测试在旧版失败、在候选版通过”。你明确说“确认把这次通过验收的补丁写回”后，Polyflow 再核对项目基线与补丁版本，写入演示工作区。已生成的作业在 `../polyflow-demo/state/jobs/<run_id>/artifacts/` 下保存 `change.patch`、`evidence.json`、`review.json` 和 `report.json`。你可以自行决定何时把业务改动提交到 Git。

在终端也可以随时核对项目和工单。把最后一行中的 `RUN_ID` 换成本次返回的编号。

```sh
python3 manage.py --state ../polyflow-demo/state inspect
python3 manage.py --state ../polyflow-demo/state roles
python3 manage.py --state ../polyflow-demo/state status RUN_ID
```

## Token、耗时与开发速度

| 想知道什么 | 当前如何查看 |
| --- | --- |
| 哪些岗位用了什么模型、调用几次？ | 在窗口说“列出这张工单各岗位实际使用的模型和调用次数”。归档前，普通工单的 `artifacts/report.json` 有 `model_calls` 调用记录。收藏示例记录了协调者 2 次、开发者 1 次、测试者 1 次、评审者 2 次。[公开实测结果](examples/favorites-lifecycle/observed.json) |
| 这张工单用了多少 token？ | 当前岗位回执没有保存输入、输出和缓存 token。仅凭调用次数或主窗口的上下文用量，无法计算整单总量。要精确统计，需要在调用发生时按工单、岗位和回合保存提供方返回的实际用量，计入返工；将主窗口另计，缺失计数标为未知。[Codex 回执](provider_codex.py) · [Claude Code 回执](provider_claude.py) |
| 到验收通过用了多久？ | 当前工单没有内置的起止计时。日常可在发单前开始计时，到同一工单首次报告“测试、评审均通过”时停止。`run` 会先返回工单号，`status RUN_ID --wait 15` 一次最多等待 15 秒。普通工单成功时返回 `state=finished` 且 `result.status=passed`；提前停止或需要澄清时，单独记录结果及返工时间。 |

**为下一次真实运行计时。** 在 macOS 的 zsh 或 bash 中，从 Git 克隆根目录执行下面的命令。每次用新目录；先准备好示例所需的 Android 离线构建环境。计时从 Codex 接收派单指令前开始，涵盖模型调用、Gradle、评审和等待。命令成功后读 zsh 的 `total` 或 bash 的 `real`；准备、写回和发布在这个计时区间之外。[收藏示例的环境和流程](examples/favorites-lifecycle/README.md)

```sh
demo=$(mktemp -d)
case_dir=examples/favorites-lifecycle
python3 -B "$case_dir/run.py" --output "$demo" prepare
time (python3 -B "$case_dir/codex_window.py" --output "$demo" &&
      python3 -B "$case_dir/run.py" --output "$demo" wait)
```

**比较是否更快。** 例如比较“直接用 Codex 开发”和“用 Polyflow 开发”：两边从同一 Git 提交开始，使用同一份需求、可比的模型和构建缓存，用相同的测试和评审条件验收。如果你的基准是人工开发，把它单列一组。分别记录从发单到验收的总耗时、人工实际投入、返工和未通过的任务。对几项有代表性的需求成对重复，报告通过率和每对耗时比的中位数。

- 速度倍数 = 对照组用时 ÷ Polyflow 用时。
- 节时比例 =（对照组用时 − Polyflow 用时）÷ 对照组用时 × 100%。

公开的收藏示例验证了交付流程，尚无同条件的直接 Codex 或人工开发用时，因此目前没有实测提速百分比。[示例与实测证据](examples/favorites-lifecycle/README.md)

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

**用自带 Android 项目复现。** 准备示例所需的 Android SDK、JDK 和离线 Gradle 环境后运行下列命令。输出目录须为全新目录。示例固定前三个岗位的交付，以便重复比较；Git 提交和 Gradle 测试均在本机执行。添加 `--live-reviewer 你的Codex模型名` 可以让已登录的评审模型按真实提交评审。[复现环境和命令](examples/favorites/README.md) · [示例入口](examples/favorites/run.py)

```sh
python3 examples/favorites/run.py --output ../favorites-run
```

## 两种写法都通过测试，评审怎样判断

「首页和个人页都显示收藏数量」有两份可以运行的实现。用同一组测试验证两个页面，再让评审者看实际 diff，按需补读同一版本的调用方。示例把每份补丁、评审意见和改动计数规则的影响放在一起。[收藏数量对照实验](examples/favorite-count/README.md) · [四条团队质量标准](standards.md#代码质量)

## 发布后归档一单

可以用「新增收藏 Tab」在独立 Android 仓库里复现一张完整工单，从 Codex 发送需求，经历 Gradle 测试、模型评审、确认写回、Git 发布标签，再预览并确认归档。示例记录了归档后的任务目录和 Git 工作树。[同一张工单的复现步骤与结果](examples/favorites-lifecycle/README.md)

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

确认后，程序清理这单的受管资源。归档完成时会删去需求副本、补丁、测试报告和评审意见，留下一条可按任务编号查询的发布记录。如果清理中断，使用同一个完整提交号再次确认即可继续。[归档流程](docs/architecture.md#发布后如何归档)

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

### 在主窗口切换协调者

| 在 Codex 项目控制台说 | Polyflow 做什么 |
| --- | --- |
| 查看当前协调者的分析方式和可选版本 | 显示本项目配置，旧配置默认使用 `classic-v1` |
| 把协调者切到「先提取需求、再检查冲突」 | 后续新单使用 `extract-check-v1`。同一岗位、同一模型先按原文摘录，再对照原文检查遗漏与冲突，交回验收条件和问题 |
| 把协调者切回原版 | 后续新单恢复 `classic-v1`，直接从原文生成规格 |

派单时会记下所选版本；运行中的单、同一单的子任务和重试沿用该单的选择。已有控制台需使用包含这两个工具的 Polyflow 服务。通过 macOS 启动器登记的项目会固定工具包，升级步骤见[启动器说明](macos/README.md)。

```sh
python3 manage.py --state ../polyflow-state strategy
python3 manage.py --state ../polyflow-state set-strategy extract-check-v1
python3 manage.py --state ../polyflow-state set-strategy classic-v1
```

两种协调者都产出同一格式的规格；有待澄清的问题时，主窗口先收到问题。[三组收藏需求的实测对照](examples/coordinator-strategies/README.md)

- **岗位和模型。** 在窗口说“列出可用的模型和当前四个岗位的配置”，再指定要换的岗位、后端和具体模型。目录反映可选模型，每次作业的回执记录实际使用的模型。
- **岗位说明。** 仓库中 `private-roles/` 保存四份可公开分发的默认模板。团队内部文档保存在工具及业务仓库之外，用 `--private-root` 绑定包含 `coordinator.md`、`developer.md`、`tester.md`、`reviewer.md` 的独立目录。各角色收到自己的说明和公共标准。
- **技术栈。** 支持已有测试的无外部依赖 Python `unittest` 与 Node.js `node:test` 项目。Android 适配器处理可静态识别的 Kotlin、Java、布局 XML 与 Gradle 单元测试，需要本机 JDK、Android SDK、匹配的 Gradle 和离线依赖。标准 Go 单模块通过 `--adapter "$PWD/adapters/go_standard.py"` 登记。工具会说明无法执行的项目类型或阶段。

## 维护与验证

Android 的同一模块可以同时使用 XML 和 Compose。已登记项目可以直接派发「新增收藏 Tab」。两个可运行示例分别以 XML 和 Compose 实现首页，记录开发者实际收到的源码、选择的入口和最终改动。[XML 首页实验](examples/mixed-tabs/README.md) · [Compose 首页实验与两次结果对照](examples/compose-home/README.md)

![Codex 主窗口、调度器、四个岗位和项目工作区的关系](docs/assets/architecture.png)

每次迭代先选定一个可观察的结果。用真实入口或能说明边界的测试验证它，再同步架构图、使用说明和近期目标。协调者现在可以按项目切换分析流程。四个岗位仍可分别选择模型、后端和岗位说明。[当前架构](docs/architecture.md) · [近期目标](docs/roadmap.md)

在仓库根目录运行回归：

```sh
python3 -m unittest discover -s tests -v
```

完整回归在 macOS 上运行，部分用例需要支持 JUnit 用例位置的 Node.js、Go 和 Poppler。测试覆盖需求解析、岗位资料投递、工程检测、真实命令执行、评审与写回校验。部分测试用固定的模型回复和 Gradle 结果验证程序的交接逻辑。真实模型端到端体验请按上面的配送示例操作。
