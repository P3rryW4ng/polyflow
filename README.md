# Polyflow

**中文** · [English](README.en.md)

在一个 Codex 窗口提需求，由协调者、开发者、测试者和评审者分工完成。Polyflow 在本机调度 Codex 或 Claude Code，运行项目测试，交回实际 diff 和评审意见。你确认后才把补丁写回项目。

## 安装与使用

需要 macOS、Python 3.11+、Git、Codex 和已登录的 Codex CLI。从与[发行包](https://github.com/P3rryW4ng/polyflow/releases)相同的标签安装完整的 [Skill 目录](skills/polyflow)，在普通聊天发送 `$polyflow on`，按 Codex 提示批准安装。升级请先替换匹配版本的完整 Skill，再在原聊天用同一条命令更新运行时。[安装 Skill 与首次开启](docs/guide.md#从普通-codex-聊天开启)

**v0.2.3 发布候选**　以正式 v0.2.2 为基线，新增初次协调超时后同号恢复、同模块多文件草稿接续、开发前预检和项目原生 Gradle 单测。真实 Android 试验覆盖钱包配置映射和门禁的局部补丁，设备和整单集成仍待验证。[本地候选安装、升级与验证范围](docs/guide.md#验证-v023-候选的安装与升级)

**文档自动模式**　在展馆示例根目录开启新聊天，发送 `$polyflow on`，核对项目后把一份或多份需求资料放在同一条消息里发出。Polyflow 在原聊天报告工单号、测试和终审结果。若有业务歧义，它会先提问。[自动模式与限制](docs/guide.md#文档自动模式)

先试配送文案，可以从发行包复制 TypeScript 示例，用 Node.js 和 npm 跑一张「今天发货」工单。[TypeScript 示例与回执](docs/guide.md#试跑-typescript-配送示例)

想先看影响范围，用 `$polyflow on 只读预览`。[展馆退票](docs/guide.md#展馆退票示例)演示如何确认开发、检查补丁和单独批准写入副本。随时可用 `$polyflow status` 查询。

以下命令从 `main` 源码生成项目控制台。克隆源码不会升级普通聊天的运行时。[能力对照](docs/roadmap.md) · [维护与复测](docs/refactoring-v0.2.md#从干净检出复测)

```sh
git clone https://github.com/P3rryW4ng/polyflow.git
cd polyflow
python3 manage.py init --workspace "/绝对路径/你的项目" --state ../polyflow-state
```

在 Codex 中打开并信任命令输出的 **console** 目录。发送 `$polyflow on` 开启当前聊天，再提开发需求。也可以换一个聊天，直接用工单号查询。

| 你可以这样说 | 你会看到什么 |
| --- | --- |
| “识别项目，列出四个岗位和模型。” | 工程类型、可用的测试方式和岗位配置 |
| “首页新增收藏 Tab，按数据源顺序显示当前用户的收藏；无收藏时列表为空。” | 工单号、验收条件；有歧义时会收到需澄清的问题 |
| “给我看这单的改动、测试和评审。” | 通过验收的版本、实际 diff、测试结果和评审依据 |
| 在该控制台的新聊天中只发工单号 | 直接查 Polyflow。已验收的候选会显示提交号、测试、终审和写回状态，暂停的工单会显示失败用例和下一步。[按工单号接手](docs/guide.md#按工单号接手) |
| “先预览这单会改哪些文件。” | 目标目录和实际文件清单。确认后可把已批准的版本写回登记的目标。[在副本验证写回](docs/guide.md#在副本验证写回) |

支持聊天、Markdown、文本、XLSX 和带文字层的 PDF。读取 PDF 需要 Poppler。想先试用内置示例，或从 Finder 打开项目，可看[示例与配置](docs/guide.md)和[图形启动器](macos/README.md)。

## Token、耗时与开发速度

在主窗口说 **“这张工单每个岗位用了多少 token、多久、调用几次？列出失败和返工。”** 也可以在终端把 `RUN_ID` 换成工单号：

```sh
python3 manage.py --state ../polyflow-state usage RUN_ID
```

新工单按岗位记录调用、耗时和提供方实际返回的 token，包含返工。回执不全时显示已知小计和缺失情况。整单用时包含构建和测试，主窗口聊天在工单统计范围之外。归档后仍可按工单号查询汇总。[指标口径和排查方法](docs/architecture.md#工单用量)

在这一次收藏 Tab 实测中，直接 Codex 用了 **87.1 秒、106,002 token**。Polyflow 首次卡在需求引用校验；修正后达到同一验收标准，用了 **371.3 秒、168,266 token**。计入首轮失败，两次 Polyflow 运行合计 **571.7 秒、252,807 token**，不含中间的人工修正时间。[逐岗数据与复现命令](examples/favorites-benchmark/README.md)

## 深入使用

[配置模型、私有岗位说明、分次提交与归档](docs/guide.md) · [三条短需求的协调者对照](examples/brief-coordinators/README.md) · [真实工单全流程](examples/favorites-lifecycle/README.md) · [架构图](docs/architecture.md) · [近期目标](docs/roadmap.md)
