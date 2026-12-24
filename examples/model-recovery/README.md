# 离线验证协调者自动恢复与工单进度

在 Polyflow 仓库根目录用 macOS、Python 3 和 Git 运行。示例需要允许启动 `sandbox-exec` 的环境，嵌套沙箱若拒绝启动，真实单测会失败，脚本也会报错。

```sh
python3 -IB examples/model-recovery/run.py
```

脚本将当前源码打成临时本地包，用仓库里的 Skill 安装，激活一个临时聊天并为协调者登记备用模型。每次运行都生成独立的 HOME、状态目录和配送示例副本。四个岗位的模型均由本地 Codex app-server 协议替身模拟，只有替身会收到请求。脚本不连接远端服务，不读取用户的运行时、账号或工单，不写回示例。

| 触发点 | 预期观察 |
| --- | --- |
| 询问整数零天的文案，收到「今天发货」的答复 | 只建一张工单，提问和生成验收条件各一次 |
| 核对答复时主模型不响应 | 真实调用在约 2 秒后超时，Skill 显示等待约 5 秒后重试主模型 |
| 主模型第二次返回服务器繁忙，模拟附带 `retryAfterSeconds=2` | 约 2 秒后切换已登记的备用模型，三个请求的业务输入摘要相同 |
| 备用模型成功 | 在原执行器内继续，开发、测试和评审各一次。真实 unittest 仅新增断言在原版失败，候选全部通过。模拟评审绑定已测补丁及证据 |
| 重发同一答复 | 仍返回原单，未重启执行 |

启动时打印本次临时目录，成功后输出 `summary.json` 的内容。按编号查看 `status-*.json` 中 Skill 的原始回复，再用 `terminal.json` 对照 CLI 终态。`events.jsonl` 逐次记录模拟调用、模型名、输入摘要及父进程。`answers.json` 保存两次答复的回执。模拟模型没有实际 token 用量。此例验证调用故障的恢复流程，无法证明真实模型的可用性或评审质量。

## 观察普通文字工单

```sh
python3 -IB examples/model-recovery/run.py --progress
```

本例使用独立的临时聊天标识。唯一一次派单直接给出完整文案要求。

> 请把发货天数为整数 0 时的提示改成「今天发货」，其他输入沿用现有行为。

脚本模拟聊天跟进，用真实 Skill 执行 `wait --run-id <工单号> --after 0`。后续跟进沿用同一工单号，将 `--after` 换成上次返回的 `cursor`。通知逐条打印并保存。脚本另行读取两次等待期间的 `status`，验证进度查询不会消费通知。各阶段可从临时目录核对。

| 核对点 | 预期结果 | 回执 |
| --- | --- | --- |
| 协调者恢复 | 超时、主模型重试、服务器繁忙、备用模型接手。三次输入摘要相同 | `wait-*.json`、`status-*.json`、`events.jsonl` |
| 首审 | 首轮候选 5 项通过，模拟评审发现缺少字符串 `"0"` 的异常断言，原单退回补测 | `summary.json` 中的 `review_returned` |
| 返工和终审 | 开发、测试、评审各执行两轮。旧版 5/6，候选 6/6。字符串 `"0"` 在两版都抛出 `TypeError`，只有整数零天的文案发生变化 | `terminal.json` 和 `status.json` |
| 去重 | 结束后再次跟进，保留原工单和同一进度编号，新增通知为空。只有一张工单，示例文件没有变化 | `replay.json` 和 `summary.json` |

此命令验证 Skill 与执行器之间的事件传递。岗位回答和聊天跟进由本地脚本模拟，单元测试与交付校验实际执行。桌面聊天是否转述通知需另行实测。

## 发布前核验默认配置

从仓库根目录运行。先构建到新的空目录，然后核对 ZIP 与同一版本的 Skill。

```sh
python3 -B build_release.py "$VERSION" "$RELEASE_DIR"
python3 -IB examples/model-recovery/installed_defaults.py "$RELEASE_DIR"
```

实单使用独立安装目录，通过 Skill 的 check、activate 和正常授权运行。启动前将最终子进程环境交给脚本的 `require_defaults(env)`。保留安装包摘要、安装路径、实际调用命令、工单号和回合结果。超时、推理强度、模型程序或演示事件有覆盖时不能算作默认安装验收。故障注入和真实调用分开记录。不得复制个人工单到示例。

```sh
python3 -IB examples/model-recovery/installed_defaults.py "$RELEASE_DIR" --report "$REPORT"
```

第二条检查读取真实工单的 `artifacts/report.json`，也支持有相邻 `calls.json` 的 Android 阶段报告。检查成功回执中的模型、推理设置来源、空闲和总时限。缺少成功回执时失败。脚本只验证交付材料中记录的配置，模型身份和进程来源还需结合安装与运行记录核对。
