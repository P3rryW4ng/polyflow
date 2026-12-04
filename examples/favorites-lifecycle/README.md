# 一张「新增收藏 Tab」工单怎样走到归档

用户在 Codex 说出需求，四个岗位独立工作。Polyflow 管理交接、运行 Gradle 并保管待写回的补丁。两个动作需要用户确认，分别是把通过验收的改动写回项目，以及按指定发布版本清理工单。

> 在首页现有的「首页」Tab 后新增一个名为「收藏」的 Tab。点击「收藏」后，按数据源原顺序逐条显示当前用户已收藏的标题；没有收藏时列表为零条。初次打开或切回「首页」时，仍显示原来的「首页内容」。

```mermaid
flowchart TD
    U["用户在 Codex 提需求"] -->|"MCP start_job，返回工单号"| C["协调者 · 提取需求并检查冲突"]
    C -->|"验收条件"| D["开发者 · 修改 Android 源码"]
    C -->|"同一份验收条件"| T["测试者 · 独立编写用例"]
    D --> G["Polyflow · 在旧版和候选版本上运行同一组 Gradle 测试"]
    T --> G
    G -->|"实际 diff、测试证据"| R["评审者 · 对照验收条件审查"]
    R -->|"通过"| P["用户确认写回 · Polyflow 应用已验补丁"]
    P --> V["示例发布脚本 · 提交源码和测试，打 Git 标签"]
    V -->|"工单号、标签"| A["Polyflow 预览 · 列出过程文件和登记的工作树"]
    A -->|"用户确认该发布提交"| Z["Polyflow 归档 · 清理后仍可用工单号查到发布提交"]
```

## 这次运行看到了什么

工单号 `bf86ff94-d454-502a-adc0-9c3a0742a42c`。协调者与评审者使用 `gpt-6.2-astra`，开发者与测试者使用 `gpt-6.2-sol`。从准备到归档，这个状态目录一共开出一张工单。[公开实测记录](observed.json)

| 环节 | 实际结果 |
| --- | --- |
| 开发 | `HomePage.java` 添加「收藏」入口并把点击交给 `FavoritesList.rows`。`FavoritesList.java` 返回原顺序的标题，空收藏返回零行。 |
| 测试 | 测试者新增 `HomeFavoritesTest.java` 的 5 个用例，与原有 1 个首页回归一起运行。旧版 6 个中有 4 个失败，候选 6 个全部通过，均无跳过。 |
| 评审 | 评审者核对 9 项验收条件并放行。首页复用列表函数，符合项目的 FAV-01 规则；首次打开与点击 Tab 都经过原有 Activity 和 ListView。示例 Activity 固定传入两条标题，空收藏及其他序列由 JVM 用例验证。 |
| 写回与发布 | 将上述 3 个文件写回，逐文件及整棵 Git 树均与已验版本一致。示例发布提交 `190cdd6` 上的带注释标签为 `examples/favorites-lifecycle/v1`。[查看这 3 个文件的实际 diff](https://github.com/P3rryW4ng/polyflow/commit/190cdd613b4beda60082353562359cfb2a95e295) |
| 预览与归档 | 预览列出 32 个文件，共 130,822 字节，且没有改变文件或工作树。按发布提交确认后，这些文件和 2 棵登记树被清理。用原工单号仍查到 `archived` 和同一个发布提交。 |

发布标签代表这个独立示例的 Git 交付。验证范围是 Android 的 Gradle/JVM 单元测试，没有运行模拟器或上传应用商店。

**只复查已经发布的版本。** 这一步只需要示例的 Git 标签和 Android 构建环境。实测从发布提交导出 11 个文件，在新目录重新执行 Gradle。两份 JUnit XML 分别记录 5 个收藏用例和 1 个首页回归，全部通过。可从 Polyflow 克隆的根目录重做这次独立复查。

```sh
git fetch origin tag examples/favorites-lifecycle/v1
release_dir=$(mktemp -d)
mkdir "$release_dir/source"
git archive examples/favorites-lifecycle/v1 | tar -x -C "$release_dir/source"
PYTHONPATH=adapters/android python3 - "$release_dir" <<'PY'
import sys
from pathlib import Path
from gradle_runner import run_gradle

directory = Path(sys.argv[1])
task = {"gradle_task": ":app:testDebugUnitTest", "module_dir": "app", "gradle_version": "8.13"}
result = run_gradle(directory / "source", task, directory / "results")
print(result["status"], result["executed"], result["failures"], result["skipped"])
raise SystemExit(result["status"] != "passed")
PY
```

## 在自己的机器上复现

需要 macOS、Python 3.11+、Git、已登录的 Codex CLI，以及本机可用的四岗 Codex 模型。Android 示例使用 SDK 35、Gradle 8.13、AGP 8.13.2 和 JUnit 4.13.2，Gradle 从本机缓存离线运行。以下命令从 Polyflow 的 Git 克隆根目录运行，使用同一个 Python 解释器。复现会调用真实模型，代码及提交号随运行变化。[Android 环境说明](../favorites/README.md)

```sh
demo=$(mktemp -d)
case_dir=examples/favorites-lifecycle
stage() { python3 -B "$case_dir/run.py" --output "$demo" "$@"; }
stage prepare
python3 -B "$case_dir/codex_window.py" --output "$demo"
stage start
stage wait
stage capture
```

`prepare` 从仓库中提取 Android 示例，建立独立 Git 仓库，并在 `$demo/state/console` 生成 MCP 配置。示例基线仅补充首页与收藏列表现有公开接口的中文说明。Codex 从标准输入收到题面，真实调用该控制台的 `start_job`。脚本从 Codex 返回的工具事件提取工单号；本次临时客户端只获得派单工具。后面的阶段通过同一份配置查询和操作该单。[需求原文](request.txt) · [基线差异](fixture.patch) · [Codex 客户端](codex_window.py)

想亲自在桌面窗口发单时，可以在 Codex 打开 `$demo/state/console`，把上面的题面发给它，并补充「请用 Polyflow 派单，`request_id` 使用 `favorites-tab-lifecycle-v1`，附件为空」。窗口会返回工单号。用这条方式时可跳过 `codex_window.py`，从 `stage start` 继续。本文公开的那次运行使用 Codex CLI，以便保存真实工具调用事件。

`stage start` 用同一个请求标识接续工单。`wait` 等待测试和评审，通过后再执行 `capture`。这时可以读原始测试、评审和补丁，再决定是否写回。

```sh
job_id=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["run_id"])' "$demo/records/dispatch.json")
job="$demo/state/jobs/$job_id"
cat "$job/artifacts/review.json"
git apply --stat "$job/artifacts/change.patch"
git -C "$demo/project" worktree list

stage apply --confirmed
stage release
stage preview
```

`release` 先核对 Git 待提交的整棵源码树与通过测试的候选完全一致，再在示例项目创建带注释的标签 `examples/favorites-lifecycle/v1`。预览按标签找到发布提交，列出要清理的内容。读完预览，再执行确认。

```sh
stage archive --confirmed
stage verify
ls -A "$job"
git -C "$demo/project" worktree list
git -C "$demo/project" show --stat 'examples/favorites-lifecycle/v1^{}'
python3 -B "$case_dir/public_result.py" --output "$demo"
```

### 归档时如何判断该回收谁

| 工作树 | 在这次演示里做什么 | 归档时的处理 |
| --- | --- | --- |
| `patch-check` | 以本单身份创建，在干净基线上检查已审补丁能否应用 | 清理 |
| `version-check` | 以本单身份创建，从该基线单独重建候选 Git 树并逐个核对文件 | 清理 |
| `manual-worktree` | 模拟用户自己用 Git 创建的工作树，带一份未提交的 `user-note.txt` | 保留工作树和笔记 |
| `project` | 用户确认写回的示例项目，保存提交、测试和发布标签 | 保留 |

前两棵工作树用于验收交付物。开发者、测试者和 Gradle 使用适配器各自的快照。确认归档后，原工单目录只留 `archive.json` 供查询。本例在工单外的 `$demo/records` 另存核对收据，方便读者重做最后的验证。公开仓库收录经字段筛选的结果摘要。[实测结果](observed.json)
