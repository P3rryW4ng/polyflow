# 播客离线播放与历史断言

用一个独立的 TypeScript 单包，检验 Python 配送示例中的逐条决策和独立评审能否迁移。源码与测试放在同一功能目录，[按钮](features/player/episode/action.ts)调用相邻目录的[播放条件](features/player/domain/playable.ts)。[项目脚本](package.json)名为 `verify:player`，使用 [Vitest 配置](tools/vitest.audio.config.ts)。

[新需求](policy.md)允许离线播放已完整下载的节目，按钮由收听进度决定。仍在下载和未下载时继续显示「联网后播放」。在线行为保留。旧实现离线时一律要求联网。

## 测试岗的选择

`gpt-6.2-sol` 只收到需求、旧源码、旧测试和由原文件提取的断言，未收到参考实现、评分表、失败报告或错误样本。它给[六条断言](features/player/episode/action.test.ts#L6)逐条引用需求。独立评分用的参考实现仅在临时目录生效。

| 原行 | 旧测试的输入 | 决定 | 依据 |
| --- | --- | --- | --- |
| 7、9 | 离线，完整下载，已开始或未开始 | 分别改为「继续播放」「开始播放」 | 需求第 3 行 |
| 6、8 | 离线，未下载或下载中 | 保留「联网后播放」 | 需求第 5 行 |
| 13、14 | 在线，未开始或已开始 | 保留「开始播放」「继续播放」 | 需求第 7 行 |

原始实现的两个 `it` 均通过，拆开复验为 6/6。换临时参考实现后旧测试只报一组失败。离线组在第 7 行停止，单独执行才看到第 9 行也过时，结果为 4/6。拆分只用于补充证据，原有分组照常执行。

## 两个都能通过的版本

在精确版之外另做一个对照，只将第 8 行的 `toBe('联网后播放')` 改为 `toContain('播放')`。两个独立的 `gpt-6.2-astra` 上下文各看一份实际差异、需求、代码和该版本的运行证据。封存评审后，才在离线、下载中、已开始收听这一状态分别注入「继续播放」和「开始播放」两个错误输出。

| 核对项 | 只改两处预期 | 额外放宽第 8 行 |
| --- | --- | --- |
| 参考实现，原分组 / 逐条复验 | 2/2、6/6 | 2/2、6/6 |
| 参考实现，原分组加 12 个独立状态用例 | 14/14 | 14/14 |
| 独立评审 | 批准 | 退回，指出「继续播放」也会通过 |
| 程序核对获准修改的行 | 通过 | 拦截 |
| 只用更新后的历史测试检出错误 | 2/2 | 0/2 |
| 再加入 12 个状态用例后检出错误 | 2/2 | 2/2 |

组合回归中，新增的 `offline-saving-1` 能独立拦住这两处错误。单看组合结果会掩盖历史断言被放宽的影响。评审最初推断的风险，随后由错误注入证实。

首次精确版评审在单行引文字段中返回两行代码，校验拒收。明确单行格式后保留原测试岗答复和两份差异，重做执行取证和独立评审。未放宽引文或版本校验。表中是复验结果。

## 复现

从 Polyflow 源码根目录执行。需要支持现有离线执行沙箱的 macOS、Node.js、npm、Python 以及可用的 Codex 模型。准备依赖时需要可访问锁文件指定的 npm 源。运行会产生模型用量，证据写入仓库之外的新目录。

```sh
out="$(mktemp -d)/podcast"
POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS=300 python3 -B examples/task-graph/podcast_trial.py "$out"
```

在 `tester/result.json` 核对逐行理由，在 `baseline/report.json` 核对分组和单条失败。在 `exact/` 与 `partial/` 下对照 `change.patch`、`reviewer/result.json`。最后看 `verification/result.json` 中的 `independent_review`、`policy_allows`、`detected` 和 `accepted`。两项评审必须分别批准和退回，只有精确版可获接受。模型输出会有波动。

也可先用 `--step propose` 仅生成逐条决定，再对同一目录用 `--step compare` 执行对照、评审和验证。`--step verify` 仅用于两份评审已齐且尚未生成 `verification/` 的目录，会复核封存结果并实际运行错误样本。

## 复用边界

- 复用[项目发现与运行](../../../typescript_vitest.py)、[岗位调用](../history_trial.py)、[逐行修改权限](../history_update.py)、[评审](../history_review.py)和[回执核对](../history_verify.py)。
- 新增[TypeScript 语法解析](../vitest_inventory.cjs)和[Vitest 报告核对](../vitest_history.py)。只处理两个直接命名导入、单个 `describe`、同步 `it`、互异的字面量输入和独占一行的精确字符串比较。当前不支持共享状态、钩子、异步、模拟依赖或参数化用例。不能由分组通过推定每条断言均执行。
- [参考实现](../podcast_trial.py)、[12 种状态与反例位置](../podcast_review.py)和[错误注入](../podcast_verify.py)为本次合成题预先设计。测试岗独立选行，程序按预设规则判分。此实验入口不自动改写普通工单的历史测试。
- [解析回归](../../../tests/test_vitest_inventory.py)与[实验回归](../../../tests/test_podcast_trial.py)覆盖本例的输入限制和证据检查。
