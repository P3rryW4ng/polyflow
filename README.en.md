# Polyflow

[中文](README.md) · **English**

[Install](#install-on-macos) · [Run your first job](#run-your-first-job) · [Use your own project](#use-your-own-project) · [Tokens, elapsed time and speedup](#tokens-elapsed-time-and-speedup)

Describe a feature in one Codex chat. Polyflow gives the coordinator your brief, gives the developer and tester separate assignments, runs the tests, and gives the reviewer the actual diff. You see the changes, test results and review before you decide whether to apply the patch.

Polyflow is a local Python program. It connects to Codex through the Model Context Protocol (MCP). Each role can use a model from Codex or Claude Code and receives its own role instructions. You can submit plain text, Markdown, an XLSX workbook or a PDF with a text layer.

[Download source ZIP](https://github.com/P3rryW4ng/polyflow/archive/refs/heads/main.zip) · [Architecture](docs/architecture.md) · [Roadmap](docs/roadmap.md) · [macOS launcher](macos/README.md)

![From a delivery countdown request in Codex to a tested patch and user-approved write-back](docs/assets/workflow.png)

## Install on macOS

You need Python 3.11 or later, Git, the Codex desktop app and a signed-in Codex CLI. The included Python project uses the standard library and the macOS `sandbox-exec` command. It needs no pip packages. The sample PDF also requires Poppler's `pdfinfo` and `pdftotext`. With Homebrew, run `brew install poppler`. To assign a role to Claude Code, install its CLI and check the isolated runtime's sign-in status in the Polyflow model catalog.

Clone the repository, or extract the ZIP above and open a terminal in its top-level directory.

```sh
git clone https://github.com/P3rryW4ng/polyflow.git
cd polyflow
```

For a graphical setup, run `python3 macos/build_launcher.py` and open `dist/Polyflow.app` in Finder. You can choose the sample project or your own project. The command-line setup below gives direct access to the paths and configuration. [Launcher setup and upgrades](macos/README.md)

## Run your first job

**1. Register the sample.** From the Polyflow directory, copy the sample project to a fresh sibling directory and initialize the console there. Keep the tool directory in place after setup. The console points to this copy of Polyflow and to the Python interpreter used to initialize it.

```sh
mkdir ../polyflow-demo && cp -R sample-project ../polyflow-demo/project
python3 manage.py init \
  --workspace ../polyflow-demo/project \
  --input-root ./sample-inputs \
  --standards ./standards.md \
  --policy ./sample-policy.json \
  --require-red \
  --state ../polyflow-demo/state
```

**2. Open the console.** In the Codex desktop app, open and trust the `console` directory printed by `init`. In this demo it is `../polyflow-demo/state/console`. Ask “What project is registered, which models can I use, and which model is assigned to each role?”

**3. Send a request.** In the same chat, send the message below. Keep the filenames intact so the coordinator can locate all three attachments.

> Implement the shipping countdown described in “01-配送提示.md”, “02-边界验收.xlsx” and “03-界面显示.pdf”. Show me the source diff, actual test results and review.

The fixture specifies the display for an integer number of business days. A negative number shows “已过期”, zero shows “今天”, one shows “明天”, and larger values show the count followed by “ 天后”. The old implementation has different behavior. With `--require-red`, at least one new test must fail on the old code and the candidate must pass verification.

**4. Inspect and apply.** Ask “Which files changed? Which test failed on the baseline and passed on the candidate?” When satisfied, say “I confirm. Apply the verified patch for this job to the sample project.” Polyflow checks the baseline and patch identity again before writing. You decide when to commit the resulting changes.

For a completed patch job, look in `../polyflow-demo/state/jobs/<run_id>/artifacts/`. Open `change.patch` for the diff, `evidence.json` for the test evidence, `review.json` for the review and `report.json` for the outcome.

## Use your own project

Run this once from the Polyflow directory. Substitute your project path and a separate state directory. Then open the generated console in Codex for everyday use.

```sh
python3 manage.py init --workspace "/path/to/your/project" --state "../polyflow-state"
python3 manage.py --state ../polyflow-state inspect
python3 manage.py --state ../polyflow-state roles
python3 manage.py --state ../polyflow-state models
```

- **Project and inputs.** Git projects need a clean, committed baseline. For an ordinary folder, Polyflow creates a temporary Git snapshot. Use `--input-root` for an attachments directory and `--standards` for your team's standards. Keep the state directory outside the project and shared inputs.
- **Roles and models.** Ask the console to list models and assignments, then name the role, backend and model to change. The model catalog shows choices. A job receipt identifies the model that actually ran.
- **Private instructions.** The four public templates are in `private-roles/`. To use internal instructions, pass `--private-root` with a separate directory outside the tool and project repositories containing `coordinator.md`, `developer.md`, `tester.md` and `reviewer.md`. Each role receives its own document and the shared standards.
- **Project support.** Built-in adapters handle dependency-free Python projects using `unittest` and Node.js projects using `node:test`, with existing tests. The Android adapter handles statically discoverable Kotlin, Java and layout XML and runs Gradle unit tests. It needs a JDK, Android SDK, matching Gradle distribution and cached dependencies. For a standard single-module Go project, add `--adapter "$PWD/adapters/go_standard.py"` at initialization.

### Choose how the coordinator analyzes requirements

Ask the console to show the current coordinator strategy. The default `classic-v1` writes the specification directly. With `extract-check-v1`, the same role and model first extract requirements with sources, then check the original brief for omissions and contradictions. Both produce the same contract format. The coordinator returns unresolved questions for clarification.

```sh
python3 manage.py --state ../polyflow-state strategy
python3 manage.py --state ../polyflow-state set-strategy extract-check-v1
python3 manage.py --state ../polyflow-state set-strategy classic-v1
```

Each job keeps the strategy selected at dispatch through its subtasks and retries. Older configurations default to `classic-v1`. Use a console that points to a version of Polyflow with the strategy tools. Projects registered through the macOS launcher pin their tool version. [Three real comparisons using the same model](examples/coordinator-strategies/README.md) · [Upgrade a launcher project](macos/README.md)

## Tokens, elapsed time and speedup

For a completed patch job, ask “Show the models and role calls for this job,” or inspect the result in the terminal before archiving it.

```sh
run_id='replace-with-your-job-id'
python3 manage.py --state ../polyflow-demo/state status "$run_id"
```

| Question | What you can establish |
| --- | --- |
| Which roles used a model? | Job receipts identify the model and role. The published Favorites Tab run recorded 6 role calls across 4 roles, with 2 coordinator, 1 developer, 1 tester and 2 reviewer calls. |
| How many tokens did they use? | Polyflow currently does not persist input, output or cached token counts per call. A reliable total needs the provider's usage for each actual call, keyed to the job and role and including retries. Track the main Codex conversation separately. Account-wide quotas or role call counts cannot recover exact usage. Record missing usage as unknown. |
| How long did delivery take? | The job report has no end-to-end stopwatch. Start a timer before dispatch and stop it when the reviewed, tested patch is available. The CLI `run` command returns at dispatch. Repeat `status "$run_id" --wait 15` until the job ends. Each call waits up to 15 seconds. Check both `state` and `result.status` for a successful delivery. Track human approval, write-back and release separately. |
| How much faster was Polyflow? | There is no measured speedup for the published Favorites Tab run. It has test and review evidence but no timed comparison on the same task. [Observed results](examples/favorites-lifecycle/observed.json) |

For a timed trial of the Android Favorites fixture, run the commands from a Git clone of Polyflow in macOS zsh or Bash with the Android dependencies installed. The timer covers Codex dispatch through passing tests and review. Preparation, write-back and human release approval fall outside it. A failed trial still takes time. Record its outcome alongside the duration. [Android requirements and workflow](examples/favorites-lifecycle/README.md)

```sh
demo=$(mktemp -d)
case_dir=examples/favorites-lifecycle
python3 -B "$case_dir/run.py" --output "$demo" prepare
time (python3 -B "$case_dir/codex_window.py" --output "$demo" && python3 -B "$case_dir/run.py" --output "$demo" wait)
```

To measure speedup, define your baseline first, for example one Codex agent working directly in the project, or a developer using their usual tools. Record separate comparisons for different baselines. Start both paths from the same clean commit and brief, use the same build environment, tests and review criteria, and count rework on both sides. Track elapsed delivery time and hands-on human time separately. Run several paired trials and report the median paired result along with failed or unfinished trials.

`Speedup = baseline elapsed time / Polyflow elapsed time`. A result above 1 means Polyflow reached the agreed acceptance point sooner. `Time saved (%) = (baseline time − Polyflow time) / baseline time × 100`.

## Commit a feature in steps

For a registered Git project with a clean baseline, ask the console to split one feature into ordered subtasks.

> Add a Favorites tab in two commits. First, display my saved titles in source order with an empty list when there are none. Second, append “收藏” after the existing Home tab and open that list on click. Test each step before committing, review each commit, then run the final regression.

The console sends one `start_job` with an ordered `subtasks` array. Here is the equivalent terminal example using the original Chinese fixture.

```sh
python3 manage.py --state ../android-state run --title '新增收藏 Tab' \
  --subtask '按数据源顺序展示我的收藏标题，无收藏时显示空列表' \
  --subtask '保留原首页，在原有 Tab 后追加收藏，点击打开收藏列表'
```

Each passing step places its code and tests in one commit. The reviewer sees that commit's changes. After approval, the next step starts from that commit. The final regression runs against the complete version and checks that each step's declared new tests actually passed. Ask to see each commit, its tests and the review. The terminal exposes `result.steps` and `result.final_regression`.

```sh
python3 manage.py --state ../android-state status "$run_id" --step 2
```

Use `git show <commit>` in the project for the full diff. The commits live on the local `polyflow/<run_id>` branch until you decide to merge. A failed subtask test stops the job before that commit. A rejected review preserves the commit and the reason. A failed final regression leaves the job pending. For archival, choose a release containing the complete commit chain and delivered files.

To try the included Android fixture, prepare its SDK, JDK and offline Gradle environment, choose a fresh output path, then run the command below. The sample fixes the responses for the first three roles for repeatability. It makes real Git commits and runs Gradle locally. Add `--live-reviewer YOUR_CODEX_MODEL` for a live review of each commit. [Environment and example](examples/favorites/README.md) · [Runner](examples/favorites/run.py)

```sh
python3 examples/favorites/run.py --output ../favorites-run
```

## Archive a released job

Keep the patch and review until you confirm the release. In the console, say “Preview archiving this job against release tag v1.4.0.” Polyflow checks each delivered file against the release commit. If a delivered file has changed again, the job materials stay available. Folder-based projects need a Git release containing the accepted files before archival.

For the CLI, use your job ID and release tag. Read the preview, then confirm with the **full commit ID it returns**.

```sh
python3 manage.py --state ../polyflow-demo/state archive "$run_id" --revision v1.4.0
release_commit='replace-with-full-commit-id-from-preview'
python3 manage.py --state ../polyflow-demo/state archive "$run_id" --revision "$release_commit" --confirmed
python3 manage.py --state ../polyflow-demo/state status "$run_id"
```

Confirmation removes job materials, including the requirement copy, patch, test reports and review, and retains a small index linking the job ID to the release commit. If cleanup is interrupted, confirm again with the same full commit ID to continue. The Favorites Tab walkthrough follows a real job from Codex through Gradle, review, write-back, Git release tag and archive. [Full walkthrough and results](examples/favorites-lifecycle/README.md) · [Archive process](docs/architecture.md#发布后如何归档)

### Register temporary Git worktrees

Ask “Create a temporary worktree for this job, with the key favorites-list,” or use the command below. `create_worktree` returns a path and base commit. Reusing the same key for the same job returns its registered worktree.

```sh
python3 manage.py --state ../polyflow-demo/state worktree "$run_id" --key favorites-list
```

The archive preview lists each registered tree, its proposed action and the reason. Polyflow rechecks at confirmation. It can remove a clean tree while retaining another tree with unsaved work and the job materials. Save the work, then confirm again using the same release commit.

Worktrees start with detached HEAD. Before cleanup, save commits that are reachable only from a worktree on a local branch. Locked trees and trees with untracked or ignored files are retained too. Register the root of a Git worktree as the project. Polyflow reports when external content filters configured in the repository prevent a safe check. Manually created trees and trees belonging to other jobs stay under their respective owners' control. The built-in role workflows can still use their temporary project snapshots.

## Examples and verification

- **Review code that already passes tests.** The Favorites count example runs two implementations against the same tests. The reviewer checks the actual diff, reads callers from that same version when needed, and identifies what would change if the counting rule changed. [Code and reviews](examples/favorite-count/README.md) · [Team quality standards](standards.md#代码质量)
- **Find the Android entry point.** Two mixed Android projects put the home screen in XML and Compose respectively. Each example shows the source the developer received, how it chose the entry point and which files it changed. [XML home screen](examples/mixed-tabs/README.md) · [Compose home screen and comparison](examples/compose-home/README.md)

![Codex project console, local scheduler, four roles and the project workspace](docs/assets/architecture.png)

Run the regression suite from the repository root. Some tests require a version of Node.js that reports JUnit test locations, Go and Poppler. Parts of the suite use fixed model and Gradle responses to exercise the handoff logic. The first-job example runs the actual configured models. [Architecture](docs/architecture.md) · [Iteration and maintenance](docs/roadmap.md)

```sh
python3 -m unittest discover -s tests -v
```
