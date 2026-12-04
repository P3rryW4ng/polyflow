# 收藏 Tab 的同题实测 / Favorites Tab paired trial

一次对照比较两条真实交付路径。第一组由单个 Codex 直接编辑 Android 项目，第二组由 Codex 窗口调用 Polyflow 并交给四个岗位。每条路径从同一份已提交的源码开始，在各自的全新工作区运行。输入文档、基线 Git 树、预留测试与评审规则在发单前冻结。[业务题面](../favorites-lifecycle/request.txt) · [代码职责](../favorites/project/QUALITY.md) · [独立验收用例](HoldoutFavoritesTest.java) · [评审规则](review.txt) · [实测数据](observed.json)

This is one matched trial on the same Android source tree. The direct Codex arm edits a fresh clone. The Polyflow arm starts one real job through the Codex MCP console. Both arms use the same acceptance runner, independent reviewer model and public role-quality requirements. The fixture, held-out tests and rubric are fixed before dispatch.

| 条件 / Condition | 做法 / Protocol |
| --- | --- |
| 模型 / Models | Direct、派单窗口及 Polyflow 四岗均选择 `gpt-6.2-sol`。两组的公共评审均选择 `gpt-6.2-astra`。Polyflow 用 `extract-check-v1` 分析需求。 |
| 测试 / Tests | 把各自提交的测试加到旧版源码，要求至少一个作者测试真实失败。候选在干净目录用同一个 `:app:testDebugUnitTest` 执行原回归、作者测试和四个共同的预留用例，全部通过且无跳过。Gradle 使用离线依赖、全新项目构建目录，禁用构建缓存。 |
| 评审 / Review | 公共评审读取同一题面和规则、各自真实的 diff、候选版本的生产调用方及测试结果；要求行为、归属、测试、修改范围四项均通过。评审材料不标注组名，也不提供另一组结果。CLI 的工作目录按组组织，因此这次没有严格双盲。 |
| 计时 / Time | 每组的单调时钟从启动 Codex 发单起，到收到共同评审结果为止。包含主窗口、模型、测试和校验开销。Polyflow 的内建测试及评审也在这里面。派单窗口返回时后台可能已开始工作，因此窗口耗时与工单耗时可能重叠，端到端总数由外层时钟直接测量。应用补丁到用户项目、发布、人工验收以及两组之间的等待均排除在计时之外。 |
| 用量 / Tokens | 总数为直接 Codex 或派单窗口、Polyflow 岗位以及公共评审各自提供的实际用量之和。输入中的缓存命中、输出中的推理开销都不再额外相加。缺少任一部分时，整单用量为 `null`。CLI 操作数与岗位调用次数分别列出。 |

## 本次首轮结果 / First attempt

直接开发通过共同测试与独立评审，用时 87.057 秒，合计 106,002 token。Polyflow 的第一张工单耗时 200.398 秒，合计 84,541 token，停在协调者检查引用出处，尚未进入开发和共同验收。两次合同检查均被退回，其中一次是自动返工。该单的统计清楚地区分了“模型已返回”与“业务合同通过”。首轮没有两份均通过的交付，因此这组的提速比为 `null`。

The direct arm passed. Polyflow's first attempt stopped at contract validation after one automatic retry. The reviewer and development roles had no operations on that ticket. Its cost remains in the published results and cannot serve as the duration of a successful delivery.

修正协调者后，另开了第二张工单。修正把每条需求映射所需的非空来源引用直接写入输出约束，并把缺失或无效引用的具体字段反馈给协调者。首轮的记录只说明引用无效，无法从它确定模型究竟返回了空数组还是其他无效值。

### 修正后的交付 / Accepted delivery after the repair

| 路径 / Path | 端到端耗时 / Elapsed | 总 token | 共同预留用例 / Held-out | 含作者自测及原回归 / All candidate tests | 独立评审 / Review |
| --- | ---: | ---: | --- | --- | --- |
| 直接 Codex | 87.057 s | 106,002 | 4/4 | 9/9 | 4 项通过 |
| Polyflow 首轮 | 200.398 s | 84,541 | 未进入 | 未进入 | 未进入 |
| 修正后的 Polyflow | 371.263 s | 168,266 | 4/4 | 12/12 | 4 项通过 |

两份通过交付的时间比为 `87.057 / 371.263 = 0.2345×`。在这道小题上，Polyflow 耗时为直接 Codex 的 **4.26 倍**，多用了 **62,264 token**。包含首次失败时，Polyflow 两次运行时间相加为 **571.661 秒、252,807 token**。这个累计数排除了两次运行间修改工具和人工排查的时间。单个样本不能推算其他规模需求的性能。

The corrected Polyflow attempt took 4.26 times as long as direct Codex in this trial. Both passed the identical four held-out cases and all four independent review checks. Total candidate test counts also include each development path's own tests. The two Polyflow attempts together consumed 252,807 tokens and 571.661 seconds of active run time. The time between attempts, including diagnosis and tool repair, is outside that figure.

| 成功工单组成 / Successful Polyflow ticket | 调用 / Calls | 岗位用时 / Role time | Token |
| --- | ---: | ---: | ---: |
| 协调者 / Coordinator | 2 | 107.597 s | 25,718 |
| 开发者 / Developer | 1 | 54.059 s | 42,972 |
| 测试者 / Tester | 1 | 54.145 s | 14,675 |
| 评审者 / Reviewer | 1 | 81.858 s | 20,481 |

这张工单本身用时 322.247 秒，岗位合计 103,846 token。派单窗口 46,183 token、基准测试的公共评审 18,237 token 单独计入端到端总量。两张合成工单的 `run_id` 均在 `observed.json` 的 `native_outcome` 中。对自己的复现运行，可以在项目控制台说“查看这张工单的各岗位用量和返工”，或用终端执行 `python3 manage.py --state "$trial/flow/state" usage RUN_ID`。

## 复现 / Reproduce

从 Polyflow Git 克隆根目录运行。需要 macOS、当前可用的上述 Codex 模型和本机离线 Android 构建环境。每个阶段使用同一个全新输出目录。直接开发和 Polyflow 顺序执行，以免争用主机。预定对照中每条路径各发一张真实需求。若首轮 Polyflow 在交付前失败，先保留结果，可在修正实际阻塞原因后用下方显式复核命令另开一单。[Android 环境](../favorites/README.md)

Start at the root of a Git clone on macOS with authenticated Codex access and the Android toolchain. Use a fresh output directory. Run the commands sequentially. A failed Polyflow delivery still leaves an inspectable result.

```sh
trial=$(mktemp -d)
runner=examples/favorites-benchmark/benchmark.py
python3 -B "$runner" prepare --output "$trial"
python3 -B "$runner" direct --output "$trial"
python3 -B "$runner" polyflow --output "$trial"
python3 -B "$runner" report --output "$trial"
```

只有首轮 Polyflow 工单未通过、并已查明阻塞原因时才使用 `retry-polyflow`。同一份题面、代码、模型、预留测试和评审规则继续生效。原对照记录保留，跟进试验独立列出。相邻命令从同一输出目录接续。

```sh
python3 -B "$runner" retry-polyflow --output "$trial"
python3 -B "$runner" report --output "$trial"
```

`direct/result.json` 和 `polyflow/result.json` 是本地阶段收据。各组的 `submitted.patch`、`gradle-red/` 和 `gradle-green/` 可复核代码及 JUnit XML。Polyflow 额外保留真实工单的 `native-usage.json`，能逐次定位岗位操作和返工。公开摘要选取数值、相对文件名、验收布尔值与 Git/内容摘要。

The speed ratio is direct elapsed time divided by Polyflow elapsed time. Values below 1 mean Polyflow took longer. An acceptance failure leaves the speed ratio undefined, and incomplete token coverage leaves the total unknown. One sample in a fixed order cannot establish a general speedup, effects of sequential warm-up or a change in hands-on human time. No human-only baseline was measured.
