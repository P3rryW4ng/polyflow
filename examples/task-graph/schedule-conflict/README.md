# 「今天发货」的排产期限变了，旧测试还能用吗？

[明确版](specified.md)和[含糊版](unspecified.md)只有第 5 行不同。两个测试岗都读取同一份[旧实现](../boundary-fixture/label.py)、旧测试和各自的需求。原示例对预售和待确认只抽查了 35 和 100 天。为模拟旧测试已经明确规定切换点的情况，两组都加上[第 84、85 天的历史断言](test_schedule_history.py)。这两条是本轮的合成材料，原工单文件未变。

| 首轮 | A 明确延长至超过 90 天才待确认 | B 只说延长，备货过长时待确认 |
| --- | --- | --- |
| 测试岗 | 第 85 至 90 天应保留预售文案。第 84 天的断言仍有效，第 85 天的断言过时 | 旧实现从第 85 天切换。缺少新切换点，无法确定哪些预期要更新 |
| 协调者 | 直接引用第 5 行，写明第 90 天仍是预售，第 91 天才待确认。没有提问 | 只问第一次改为待确认的是第几个自然日。停在 `needs_clarification` |
| 程序 | 按引用的完整句子生成输入和预期，检查共享函数、列表和详情 | 答复前拒绝生成目标数据。借用 A 的验收条件也会被拒绝 |

两单各自使用独立的测试岗和协调者上下文，分别调用真实的 `gpt-6.2-sol` 和 `gpt-6.2-astra`。测试岗提供旧行为的证据，只有本单的需求或受理答复能授权新条件。源码预检不派发开发或终审，不改正式工单。

## A 的实际检查

| 代码 | 原样运行历史测试 | 按 A 的要求自动生成的测试 |
| --- | --- | --- |
| 旧实现 | 11/11 | 7/13，第 85 至 90 天分别失败 |
| 临时参考实现 | 10/11，只有第 85 天仍要求待确认的断言失败 | 13/13 |

参考实现只在临时副本调整排产上限。每个新用例同时检查三个入口，覆盖零天、普通发货、预售起点及新旧切换区间。零天仍显示「今天发货」。保留旧测试的失败以便核对后续应迁移的断言，这次没有删改旧测试或批准交付。

[继续核对 A 单的历史测试更新](history-update.md)。两种修改都能通过参考实现，分别评审后再验证哪些断言仍然能发现错一天的文案。

## 复现

在源码根目录，复用[真实配对实验](../README.md#用真实-codex-模型做一组配对实验)已完成回放的 `$run`。macOS 运行器需要独立沙箱。前两步调用模型并消耗额度，第三步只运行本地测试。每次复现使用新目录。

```sh
trial="$(mktemp -d)"
python3 -B examples/task-graph/schedule_trial.py "$run" "$trial/run"
python3 -B examples/task-graph/schedule_resolve.py "$run" "$trial/run"
python3 -B examples/task-graph/schedule_check.py "$run" "$trial/run" "$trial/check-A" A
```

在 `$trial/run/jobs.json` 查两单编号。每单的 `tester/result.json` 保存旧比较式和断言，`round-1/contract.json` 保存逐字引文和问题，两个目录的 `receipt.json` 记录岗位调用。`status.json` 保存当前状态和待答问题编号。核对 `$trial/check-A/verification.json` 中的用例、实测输出及测试摘要。

若 B 正在等答复，只在用户确认后，把该单的 `question_id` 和用户答复原话分别放入同名变量 `question_id` 和 `answer`。下列第一条命令重新调用协调者。核对原单的下一轮验收项引用了 `answer-1`，状态为 `resolved` 后再运行第二条。

```sh
python3 -B examples/task-graph/schedule_resolve.py "$run" "$trial/run" --case B --question "$question_id" --answer "$answer"
python3 -B examples/task-graph/schedule_check.py "$run" "$trial/run" "$trial/check-B" B
```

[核验逻辑](../../../schedule_decision.py)只覆盖这个 Python 示例的排产上限延长。识别直接的 `assertEqual(label.render(...), ...)` 断言，以及「超过 N 天时显示待确认」「从第 N 天起显示待确认」等完整指令。只引数字、相互矛盾的上限、无法核验的句式或错单答复都不能放行。尚未接入普通派单流程。
