# 同一张配送单，串行和并行各跑一遍

在支持 Polyflow 的 macOS 本机环境中，从仓库根目录运行以下命令。需安装 Git 和 Python，并允许测试执行器启动自己的隔离沙箱。无需配置模型。

```sh
python3 -B examples/task-graph/demo.py --report /tmp/polyflow-graph.json
```

报告只写入新文件。再次运行时可以换一个文件名，或省略 `--report` 只看控制台摘要。

```mermaid
flowchart LR
    A["A 公共函数 · 零天显示今天发货"] --> B["B 订单列表 · 保留前缀"]
    A --> C["C 订单详情 · 保留前缀"]
    B --> D["D 合并、完整回归、终审"]
    C --> D
```

协调者替身给出前三个任务，系统追加 D。并发度为 1 时依次执行 A、B、C。并发度为 2 时 B、C 可同时执行。两次的 B、C 都从 A 的提交出发，各用自己的开发、测试上下文和工作树。

每个子任务先在基线上观察到新增断言失败，再在候选上通过，才生成临时 Git 提交。最终回归包括原有用例、三个子任务用例和一条同时核对列表与详情的固定集成用例。终审替身核对回归状态和提交号，控制器再次核对批准、证据和实际差异。

报告中的 `base`、`plan_digest`、`tree` 和 `diff_sha256` 应在两次运行中一致。每次运行的 `commit` 应与本次的 `regression.commit` 和 `review.commit` 一致。两次提交号可以不同。每单结束后脚本调用资源接口预览并回收四棵工作树，随后临时仓库退出。真实项目和历史工单均不参与。

`elapsed_ns` 记录调度入口到终审返回的时间，不含创建样例和事后清理。逐岗时间、调用、等待及返工见 `usage`。四个岗位使用固定替身，真实执行 Git 及 Python 测试。模型 token 为未知，单次速度比只代表当前主机和此示例。查看[配套回归](../../tests/test_task_graph.py)了解集成失败、并发重叠、人工创建的工作树和预览后新增文件等反例。

## 用真实 Codex 模型做一组配对实验

[查看一次实测的时间、用量和测试反例](observed.md)

此选项消耗模型额度。需要能使用计划脚本列出的两个模型，并允许本地 Git 和 macOS 隔离测试。输出目录必须是自己新建的实验位置，保留在源码仓库外。请用同一份 Polyflow 检出完成以下步骤。

```sh
run="$(mktemp -d)/pair"
export POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS=300
python3 -B examples/task-graph/live_plan.py "$run"
python3 -B examples/task-graph/live_replay.py "$run" --baseline-only
python3 -B examples/task-graph/live_pair.py "$run" --first serial
python3 -B examples/task-graph/live_metrics.py "$run"
python3 -B examples/task-graph/live_replay.py "$run"
```

1. [先拆单](live_plan.py)。只用合成代码和题面，协调者真实拆单一次。若没有形成 A 先行、B 与 C 独立的计划，保留原始结果并停止。核对 `plan.json` 中的逐字引文和验收项。
2. [分别执行](live_pair.py)。仅在实验进程内复用已核对的拆单结果，两组独立调用真实开发者、测试者和终审者。两个工单依次运行，以免互相竞争。每个子任务先在父提交上观察到对应失败，再通过候选测试并生成临时提交。各自最终回归和评审必须对应各自的分支提交。
3. [核对用量](live_metrics.py)。在 `metrics.json` 查 `execution_ms`、`comparable_ms` 和 `actual_known_tokens`。第一项是直接测量的执行时间，第二项加上同一份协调耗时。实际合计只计算一次协调。岗位耗时含模型接入开销，并行时可以重叠。首次通过按初次分支记录和最终验收分别判断，另列冲突或依赖返工与技术重试。
4. [交叉验证](live_replay.py)。在沙箱中对基线和两个获批候选运行同一份[预先固定的检查](postcheck.py)，再互换两边独立编写的测试。核对 `replay/matrix.json`。六项验收检查零天输出、已有三天输出以及列表与详情实际使用公共函数的返回值。另两项观察负天数与字符串输入，单列兼容性。补充检查不计入原工单耗时或终审。

两份生产代码完全相同时，回放脚本另在临时快照中分别模拟列表、详情丢弃公共函数返回值，结果写入 `replay/diagnostics.json`。这些事后反例仅衡量测试的检错能力，保留初次验收结论。

一组只有两张单。两组的模型响应时长、缓存命中和实际测试代码都可能不同。若要判断是否适合默认并行，再用新目录交替执行 `--first parallel` 和 `--first serial`，保留全部失败与超时记录。

## 只补测已验收的配送示例

使用上面已跑完交叉验证的 `$run`。保留原项目、原单和回执。只在源码检出中运行，依赖 macOS 隔离运行器。两组必须与已验收的示例实现匹配，生产代码一致，两个已知的丢弃返回值样本须与原回放的摘要一致。实现不匹配时应重新设计样本。

```sh
experiment="$(mktemp -d)/shipping"
python3 -B examples/task-graph/mutations.py "$run" "$experiment"
python3 -B examples/task-graph/strengthen.py "$run" "$experiment"
python3 -B examples/task-graph/score_supplements.py "$run" "$experiment" "$experiment/after"
```

1. [离线扫描](mutations.py)在 `protocol.json` 固定版本、测试及样本，先用独立检查验证每个错误，再以原用例运行三次，查看 `before.json` 的 `missed`。一次扫描包括正确对照和全部错误版本。
2. [申请补测](strengthen.py)是唯一调用模型的步骤。每个有漏检的组各调用一次真实测试岗。查看该组 `tester/supplement.patch` 和 `tester/receipt.json`。若仅有一组尚未开始，可指定 `--mode serial` 或 `--mode parallel`。已有测试岗目录会阻止重复调用。
3. [离线复测](score_supplements.py)原样保留旧测试并加上该组新测试。查看 `after/comparison.json` 的 `recovered`、`measures` 和 `tester`。复查时只需重复第三条命令并更换最后一个路径。对照不通过、测试异常或断言记录不完整时停止计分。若仍有漏项，报告 `remaining_gaps`，不会自动继续消耗模型额度。

[查看一次真实补测的检出明细和用量](mutation-results.md)。新增测试只保存在实验目录。原工单的测试证据和批准不变。

## 自动生成错误并盲测

从同一 `$run` 和已完成的 `$experiment` 开始。保持上轮控制组与新实验物理分目录。只有最后一步读取上轮的参考集和补测。需要 macOS 的隔离运行器、已登录的 Codex 和可用模型。[查看实测与边界](blind-results.md)

```sh
base="$(mktemp -d)"
blind="$base/run"
python3 -B examples/task-graph/blind_generate.py "$run" "$blind" prepare
python3 -B examples/task-graph/blind_generate.py "$run" "$blind" syntax
python3 -B examples/task-graph/blind_generate.py "$run" "$blind" risk
python3 -B examples/task-graph/blind_scan.py "$run" "$blind"
python3 -B examples/task-graph/blind_generate.py "$run" "$blind" challenge
python3 -B examples/task-graph/blind_supplement.py "$run" "$blind"
python3 -B examples/task-graph/blind_reveal.py "$run" "$blind" "$experiment" "$base/evaluation"
```

- `prepare` 核对原单，`syntax` 离线生成，`risk` 调用一个独立风险分析员。核对 `public.json`、各自的 `proposals.json` 和 `receipt.json`。扫描后看 `scan/primary.json`。
- `challenge` 单列两次真实分析，每位分析员只看到本组完整原测试。补测步骤只为有漏检的组别与测试组合调用真实测试岗，每个组合最多一次。查看 `supplements` 下的 `frozen.json` 和新增补丁。所有派单结束后生成 `sealed.json`。
- 离线揭盲核对原 8 例、各自动样本和正确改写，结果见 `evaluation/scores.json`。重复评分只需换一个全新评分路径，保留原封存目录及各自上游记录。全程无需改动原项目或更新终审。

## 从单个漏项归纳共同规则

沿用配对实验的 `$run`。将独立命题准备的 JSON 绝对路径放在 `$exam`。题目保存在实验检出之外。先固定摘要，四次真实调用仅收到本组的原测试、公开契约、同一条已确认漏检和本岗说明。原策略和新策略按相反顺序各在两套原测试上执行一次。

```sh
pair="$(mktemp -d)"
exam_hash="$(shasum -a 256 "$exam" | cut -d ' ' -f 1)"
python3 -B examples/task-graph/transfer.py "$run" "$pair/run" "$exam_hash"
python3 -B examples/task-graph/transfer_score.py "$run" "$pair/run" "$exam" "$pair/score"
```

题目结构为 `faults` 和 `controls` 两个数组。分别准备 12 个单故障样本和 4 个等价改写。每项有唯一编号 `key`（例如 `f01` 或 `c01`）、`path`、完整 Python 文件正文 `content` 和说明 `description`，错误样本还要给出可独立验证的非负整数输入 `witness`。只改一个页面的 `render(days)` 正文，保留原导入与接口。两页各 6 个错误，避开已知的列表三天问题及过往样本。命题者不要看模型回答。重测能力时更换未见过的题目。

检查 `run/design.json`、各组的 `request.json` 和 `supplement.patch`。评分程序先核对 `seal.json` 和题目摘要，再离线验证各个见证输入、正确对照与每条新增检出。查看 `score/comparison.json`。重放时仅运行最后一行，换一个新的评分目录。[本次盲测数据与限制](transfer-results.md)

## 让程序为属性生成输入

本地源码实验使用上面的 `$run`、一份新的独立盲题 `$exam` 和 macOS 隔离运行器。输入域为非负整数。生成范围 0 至 1023 是实验预算。模型自行从可见契约归纳属性、选择入口、编写断言。程序填入数据，测试文件可以单独运行。示例不改变默认派单，也不写回原项目。

```sh
trial="$(mktemp -d)"
exam_hash="$(shasum -a 256 "$exam" | cut -d ' ' -f 1)"
python3 -B examples/task-graph/properties.py "$run" "$trial/run" "$exam_hash"
python3 -B examples/task-graph/properties_score.py "$run" "$trial/run" "$exam" "$trial/score"
```

1. 第一个脚本会调用四次真实测试岗。每套原测试对应一次模型自行选数和一次程序供数。盲题文件不传给该脚本。核对 `run/design.json`、`template.json`、`supplement.patch` 和 `run/seal.json`。第二个脚本离线运行。若需重放，仅执行第二个脚本并换用新的输出目录。
2. 在 `score/comparison.json` 查看 `generalize-v1` 与 `generated-v1`。先看 `primary` 下原判据可复现的结果。外层 `detected` 和 `count` 包含仅由空文案替换判据复现的补充题，编号列在 `supplemental_only`。正确改写另计，干净代码必须通过。若独立判据无法复现、测试运行异常或同一套测试三次结果不同，停止评分。
3. 其余两个种子仅验证敏感性。`model-days` 保留属性断言，改用本组对照测试在干净页面实际传入的天数并集。这三份复验均不额外调用模型。程序逐页检查属性测试，任一页面缺少输入或多用其他天数都会中止比较。用 `score/observation` 核对调用范围，用 `score/<组>/<方案>/exam/1/<编号>/check.log` 查看失败原文。

[本轮数据与限制](property-results.md) · [生成与绑定](../../property_testing.py) · [派单](properties.py) · [评分](properties_score.py)

## 从业务材料发现边界

在前面的配对实验目录 `$run` 上运行。原版只有当天和其他天两条路径。为考查远离零的条件，控制器仅在内存中将[合成规则](boundary-fixture/policy.md)、[公共函数](boundary-fixture/label.py)和[旧测试](boundary-fixture/test_policy.py)加入实验副本。原有两个页面及各自的测试保持原样。两组都能阅读同一组需求、源码和旧测试，不发送上次的漏检提示、历史补测、盲题或待测天数。只有边界组额外返回有出处的条件，生成器据此等量换入相邻整数。

请让独立命题者在源码目录之外准备一份新题 `$paper`，沿用上文的 JSON 格式。这一轮 `label.py`、`listing.py` 和 `detail.py` 各准备 4 个单错误和 2 个等价改写，只改对应模块的 `render` 函数体。12 个错误的 `category` 按 `boundary` 与 `other` 各 6 个。每个错误须在其 `witness` 上直接产生错误输出。程序先用与模型隔离的独立判据验证样本。输入范围限非负整数 0 到 1023。

```sh
trial="$(mktemp -d)"
paper_hash="$(shasum -a 256 "$paper" | cut -d ' ' -f 1)"
python3 -B examples/task-graph/boundary_trial.py "$run" "$trial/run" "$paper_hash"
python3 -B examples/task-graph/boundary_score.py "$run" "$trial/run" "$paper" "$trial/score"
```

- 第一个脚本执行四次真实测试岗对照和一次原版核查。查看 `run/design.json` 和每组的 `delivery.json`、`sampling.json`、`supplement.patch`。后两者来自程序校验和填入数据。不要手改这些记录。脚本只接收题目摘要。
- 第二个脚本只做离线验证。复跑时换一个新的评分目录。查看 `score/comparison.json`，每行名称依次是断言来源、输入来源和种子。以 `design.json` 中的 `primary` 为准，交叉换数和其他种子不重复计入模型成本。用各行目录下的 `observation/coverage.json` 核对三个入口的实际输入。
- 这是按需运行的本地实验。不会改变项目的默认策略、原单状态或正式批准。示例的 `boundary-v1` 是实验分组名。参考[核验源码](../../business_boundaries.py)、[结果与范围](boundary-results.md)。

## 当需求改变旧边界

[排产变更预检](schedule-conflict/README.md)复用配对实验的 `$run`，先让测试岗报告旧行为，再由协调者根据本次原文裁决或提问。此入口在独立目录保留证据，不更新已验收的示例。

[播客离线播放](podcast/README.md)提供独立的 TypeScript 与 Vitest 示例。可直接从源码运行，无需先创建配送工单。它对照两份同样能通过的测试改法，分别核对评审意见与历史断言实际检出的错误。

[展馆票退票规则实验](gallery/README.md)从 TypeScript 参数自动生成输入，测试岗和协调者独立提取目标。示例对照引文明确与文案缺失两种情况，按实际差异检查独立评审能否拒绝额外放宽的断言。
