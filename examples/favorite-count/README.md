# 首页和个人页都显示收藏数量

这是一个可运行的 Python 标准库网页。打开首页 `/` 或个人页 `/profile`，都能看到当前账号的收藏数量。示例的产品约定规定了账号、有效状态、内容 ID 去重和空数据的口径。基线首页已有计数，个人页只有标题。[产品约定](project/QUALITY.md)

对同一基线准备两份固定的完整补丁。A 在个人页计算，首页保持原有计算。B 将原有计算移入普通函数，两页都调用它。补丁与验收测试已公开。评审收到业务原话「首页和个人页都显示收藏数量」、同一组验收条件与团队标准、自己这组的实际差异和测试报告。候选名称、另一组的材料和实验预期均留在实验程序中。[补丁 A](patches/a.patch) · [补丁 B](patches/b.patch) · [页面功能测试](project/tests/test_counts.py) · [原有路由回归](project/tests/test_pages.py)

## 首次实测

同一个 Git 基线 `66c77f25` 先跑 7 个用例，2 个路由回归通过，5 个双页计数用例因个人页缺少数量而失败。两个候选随后分别得到 7/7，均为零错误、零跳过。两组原始用例报告逐字节相同。每组由独立的 `gpt-6.2-astra` 评审，各完成一次按需补读。之后还通过环回 HTTP 实际请求两个候选的首页和个人页，四个响应均为 200，并包含「收藏数量：2」。

| | A · 两页各算一次 | B · 两页调用普通函数 |
| --- | --- | --- |
| 候选提交 | `f0efa823` | `3cb6b8f2` |
| 实际差异 | `profile.py` 的 `render_profile` 新增筛选和去重。原来的 `home.py` 未改 | `counts.py` 新增 `favorite_count`，原来的 `render_home` 和 `render_profile` 均改为调用它 |
| 模型实际申请的正文 | `reader/home.py`，224 字节，`reader/web.py`，1217 字节 | `reader/web.py`，1217 字节，两个调用方和普通函数已出现在 diff 中 |
| 对功能验收 AC-01 的结论 | 通过 | 通过 |
| 对工程质量的结论 | Q1、Q3 未满足，退回 | Q1 至 Q4 满足，放行 |

**A 的评审原文节选**

> 两页都按当前账号和 saved 状态筛选，再按 item 去重。今后调整收藏口径时必须同步修改两处，漏改一处就会使两页显示不同的数量。

两个维护点分别为候选 `reader/home.py` 与 `reader/profile.py` 的第 2–5 行。两处各自对 `row["account"]` 和 `row["status"]` 进行筛选，再对 `row["item"]` 去重。评审从未改的首页读到它原有的实现。[未改的首页](project/reader/home.py) · [个人页新增的实际差异](patches/a.patch)

**B 的评审原文节选**

> reader/home.py 的 render_home 和 reader/profile.py 的 render_profile 都调用 reader/counts.py 的 favorite_count，修改这一处规则即可同时影响两页。

两个页面在各自第 5 行调用 `favorite_count(records, account)`。业务规则集中在候选 `reader/counts.py` 第 1–5 行。本次比较使用了两份预先准备的候选，直接检验评审的区分能力。两组的完整评语、逐项验收、委托位置、补读文件 SHA-256、提交与源码树、匿名会话指纹均可核对。[实际差异](patches/b.patch) · [公开实测记录](observed.json)

## 运行一次真实对照

使用 macOS、Git、Python 3.11 或以上，以及已登录且可使用 `gpt-6.2-astra` 的 Codex CLI。在 Polyflow 仓库根目录执行，输出目录必须尚未创建。

```sh
python3 -B examples/favorite-count/run.py --output /tmp/polyflow-count-demo
```

程序先在真实的 Polyflow 隔离测试器中跑基线和两份候选。每个用例通过 WSGI 请求入口取得实际 HTML 并验证页面内容或路由状态。两份候选都通过同一套测试后，才并行启动两个独立模型评审。首轮只给该候选公开源码的文件名，评审可申请一次补读。终审保留实际回执、申请的文件、源码哈希和意见。

也可以分三步执行。最后一步只读取证据，适合再次核对已经完成的实验。

```sh
python3 -B examples/favorite-count/run.py --output /tmp/polyflow-count-steps --stage test
python3 -B examples/favorite-count/run.py --output /tmp/polyflow-count-steps --stage review
python3 -B examples/favorite-count/run.py --output /tmp/polyflow-count-steps --stage verify
```

| 输出位置 | 可以查看什么 |
| --- | --- |
| `baseline/checks.json` | 需求尚未实现时各方法的红绿状态 |
| `a/tests/unittest.json`、`b/tests/unittest.json` | 两个候选实际执行的同一组方法 |
| 各组的 `change.patch`、`evidence.json` | 送审的准确差异和测试证据所对应的提交、源码树、测试哈希 |
| 各组的 `review.json`、`review-context.json` | 原始终审、申请读取的内容、逐文件摘要和模型回执 |
| `review-started` | 新实验在任一评审之前登记两组已经实测的提交、补丁、测试结果和证据指纹。首次公开观测使用当时创建的简单开始标记，按其真实两份证据 ID 和模型回执复核 |
| `comparison.json` | 对照结果和可复核的观察项 |

要打开一份候选的网页，进入输出目录内的 `a/source` 或 `b/source`，运行 `python3 -B -m reader.web`，浏览器访问 `http://127.0.0.1:8080` 并点击「个人页」。演示数据在两页都显示「收藏数量：2」。
