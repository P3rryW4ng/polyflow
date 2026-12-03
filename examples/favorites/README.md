# 新增收藏 Tab

这个 Android 示例有一个能打开的首页。第一个子任务实现收藏列表，第二个在首页加入收藏按钮，点击后打开同一个列表。两个子任务都调用 Polyflow 的实际任务执行程序，每次通过 Gradle 测试后创建一个 Git 提交，评审者根据该提交的实际差异给出意见。两步全部通过后，程序从最终提交创建全新快照，再执行 `:app:testDebugUnitTest`。

在仓库根目录运行，下方的输出目录需要尚未创建。

```sh
python3 examples/favorites/run.py --output ../favorites-demo
```

默认的四个角色读取本示例附带的固定答复，便于重复观察同一需求。要用本机已登录的 Codex 对每个实际提交进行独立评审，可指定本机可用的模型。

```sh
python3 examples/favorites/run.py --output ../favorites-live --live-reviewer gpt-6.2-astra
```

示例在两种模式下都需要 Polyflow Android 适配器支持的 macOS Gradle 运行环境。这个项目使用 Android SDK 35、Gradle 8.13、Android Gradle Plugin 8.13.2 和 JUnit 4.13.2。运行器从本机只读缓存离线解析依赖。详细配置见[仓库 README](../../README.md)。

打开输出目录里的 `walkthrough.md` 查看实际提交号、评审意见及测试报告。示例项目在 `project/`，两个提交保存在同一个本地 `polyflow/<任务号>` 分支，初始首页保存在 `main`。用 `git -C project log --all --oneline --graph` 查看两个分支。
