# macOS 图形启动器

在仓库根目录构建一次。

```sh
python3 macos/build_launcher.py
```

在 Finder 中打开 `dist/Polyflow.app`，选择“试用示例”或“选择我的项目”。首次运行会检查本机的 Python 3.11+、Git、Codex CLI 及已登录账号的可用模型，然后用 Codex 打开该项目的控制台。运行完整示例的环境要求见[仓库首页](../README.md)。

应用在本机构建并作临时签名。构建脚本需要 macOS 自带的 `osacompile` 与 `codesign`。重复构建可用 `--output /绝对路径/新名称.app` 指定新的输出。

控制台、任务记录和示例副本存放在 `~/Library/Application Support/Polyflow/`。已有项目继续使用首次绑定的工具版本，更新仓库和重新构建会让新项目使用新版。需要用新版处理已有项目时，按[命令行登记步骤](../README.md)为该项目指定新的 `--state`，旧任务记录仍保存在原目录。
