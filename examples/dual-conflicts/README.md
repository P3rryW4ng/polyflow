# 双子任务的四种物流冲突

以下工单经过同一个 Polyflow 双子任务入口、后台调度、真实 Git 工作树和 macOS 隔离测试。用合成岗位固定可复现的分支交付。第三例解冲突的开发者由 Codex `gpt-6.2-sol` 实际执行，协调者、分支开发与测试、终审及其他场景均使用替身。替身用量在统计中标记为缺失。[工单、用量与提交绑定证据](observed.json)

| 场景 | 实际判断依据 | 谁处理 | 关键提交与测试结果 | 最终状态 |
| --- | --- | --- | --- | --- |
| 1 · 同一测试文件的不同位置 | A、B 的差异均改了 `tests/test_labels.py`，Git 试合并退出码为 0。 | 两位替身测试者分别追加现有测试类。Polyflow 自动合并。 | 子提交 `8a1cda7`、`ce10620` → `ddcc819`。8 项全过，包括 `test_labels.ShippingLabelTests.test_integer_zero_ships_today` 和 `test_labels.PackageLabelTests.test_package_for_counts`。 | `dual_subtasks_passed`。无需解冲突或提问。 |
| 2 · 运行时发现依赖 | 两组从 `ee3e9f6` 实际并行。B 调用 `dispatch.text.render_label`，首次候选因 `ModuleNotFoundError: No module named 'dispatch.text'` 失败。A 的已验收提交提供该符号，同一 B 补丁和测试在 A 上通过。 | Polyflow 保留原补丁、用例和失败输出并重排。B 的替身测试者保留原用例并在 A 上重测。 | `0629d34` → `bcaa582`，新 B 的父提交是 A。整体回归 7 项全过。反例在 A 上仍将 3 个包裹显示为 4 个。 | 正例 `dual_subtasks_passed`。反例 `dependency_failed`，未送审或交付。 |
| 3 · 同一字典行的内容冲突 | Git 退出码 1，原始输出为 `CONFLICT (content): Merge conflict in src/dispatch/text.py`。两个独立接口的要求可以并存。 | 同一开发者岗位开新上下文，真实 Codex 模型返回解决补丁。替身测试者独立追加整体用例，替身评审者核对最终差异。 | `10e3b96`、`21f6c51` → 双父合并提交 `d5d2817`。8 项全过，同一订单获得「今天发货」「待打包」「共 3 个包裹」。 | `dual_subtasks_passed`。分别漏掉任一文案的负例均为 `regression_failed`，未送审。 |
| 4 · 卡片两条规则同时命中 | 附件要求只能显示一条，协调者首次就询问两者的优先级。当时只有协调者调用，未创建工作树，用写回工具也无法交付。 | 替身协调者提问。两张演练工单分别收到「今天发货优先」和「待打包优先」两份模拟答复。答复原话成为对应原工单的 `answer-1`。 | 原工单分别续跑到 `d05e8c6`、`a403842`，各 9 项全过。双命中按答复显示，单命中与两个独立接口通过原验收。终审材料包含答复出处。 | 两单均由 `needs_clarification` → `dual_subtasks_passed`。 |

第三例的真实开发者回执记录 11,733 token。解决补丁只修改冲突字典，保留「已过期」，同时加入 `shipping_today` 和 `package_waiting`。验收覆盖既有 `False`、`0.0` 兼容结果。每个成功工单的实际 Git 差异、隔离回归及评审都绑定对应的最终提交。失败工单的集成分支停在业务基线。[解决补丁、固定用例结果与终审绑定](observed.json)

## 复现

使用 macOS，从 Polyflow 仓库运行。每条命令使用不同的全新目录。带 `--live-resolution` 的命令需要已登录的 Codex CLI 和 `gpt-6.2-sol`。其余命令由替身提供模型回复。

```sh
python3 -B examples/dual-conflicts/run.py --output /tmp/polyflow-shared --case shared-tests
python3 -B examples/dual-conflicts/run.py --output /tmp/polyflow-dependency --case dependency --case dependency-fails
python3 -B examples/dual-conflicts/run.py --output /tmp/polyflow-content --case content-conflict --live-resolution
python3 -B examples/dual-conflicts/run.py --output /tmp/polyflow-priority --case priority-shipping --case priority-package
```

第三例的漏规则反例可选 `--case conflict-loses-shipping --case conflict-loses-package`。省略 `--case` 会运行全部正反场景。输出目录保留实际业务 Git 对象、原始 Git 试合并输出、补丁以及各轮测试和用量。真实模型的措辞、提交号和转义细节可能随执行变化。[测试夹具与调度入口](run.py)
