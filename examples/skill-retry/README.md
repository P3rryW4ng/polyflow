# 在普通 Codex 聊天复跑请求 UUID 重试

在仓库根目录构建配送示例所用的运行时发行包，然后用一个全新的输出目录执行验收。本机 Codex CLI 需要已登录。输出目录使用本地文件系统，保留调用和验收回执。

```sh
python3 build_release.py 0.1.2 /tmp/polyflow-retry-assets
python3 examples/skill-retry/run.py \
  --release-dir /tmp/polyflow-retry-assets \
  --output /tmp/polyflow-retry-run \
  --auth-file ~/.codex/auth.json
```

脚本在同一个普通聊天通过已安装的 Skill 传入大写 UUID，再原样传入同一 UUID 的小写形式。客户端逐次响应 Codex 的实际审批请求，接受本轮预设的安装和派单命令。它核对两笔命令的原始参数、退出码和实际返回的工单号，并单独记录后台工单目录和执行器进程。两种错误输入也通过同一入口送达。工单完成后核对候选测试和独立终审，示例停在待确认写回。

- `approvals.jsonl` 记录宿主审批
- `dispatch.jsonl` 记录每笔派单的原始 UUID、CLI 回执和后台状态
- `workers.jsonl` 记录观测到的执行器进程
- `dialogue.jsonl` 记录同一聊天中的命令及状态查询
- `verification.json` 汇总真实测试、终审和示例工作区核对

离线回归使用实际安装器与 CLI 和一套测试岗位，覆盖已建单后的重试、执行器次数、非法 UUID、不同需求冲突及聊天隔离。

```sh
python3 -m unittest discover -s tests -p test_skill_install.py
```
