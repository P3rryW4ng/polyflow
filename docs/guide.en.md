# Project setup and delivery

[Quick start](../README.en.md) · [中文](guide.md)

## Enable Polyflow in an ordinary Codex chat

Install the entire [Polyflow Skill](../skills/polyflow/SKILL.md) directory. Send `$polyflow on` in an ordinary Codex chat. On first use, the Skill shows the release source, version, install path and project. After you approve Codex's command prompt, the Skill checks the version, host chat ID and project returned by the installed runtime. The default project is an independent copy of the bundled sample. To use a project you have permission to access, tell the Skill its absolute path before enabling.

Send the development request in the same chat. Polyflow returns the job ID. Use `$polyflow status` to see its delivery summary and active roles. Running `$polyflow on` again checks the release manifest. The installed runtime is reused if the version matches. An approved update is activated after validation, and a failed update leaves the previous version available.

The default release source is [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases) and the default installation root is `~/.local/share/polyflow`. Maintainers can run `python3 build_release.py VERSION OUTPUT_DIR` and attach both files to the corresponding `vVERSION` release. To test unpublished code, set `POLYFLOW_RELEASE_DIR` to a trusted local release directory and `POLYFLOW_SKILL_HOME` to an isolated installation root. A local package test verifies that release artifact.

### Upgrade from v0.1.3

`$polyflow on` updates the installed runtime and keeps the chat's existing job binding. Codex manages the Skill directory separately. To enable clarification replies and Android review rework after v0.1.3, update the Skill as well.

1. Take the entire `skills/polyflow/` directory from the verified source for the same version. Move the installed directory outside the skills directory as a backup, then replace it under the same name. Update `SKILL.md` and `scripts/polyflow.py` together.
2. Stay in the original chat. On the next turn, use the updated Skill and send `$polyflow on`. Approve the runtime update if prompted. Run `$polyflow status` to check the original job ID. If the runtime was upgraded first, enabling again reuses that version.

For a local candidate, use its local source and release ZIP. For a published release, install the entire Skill from the tag matching the runtime. [Candidate checklist](roadmap.md#下一版候选清单)

### Answer a question on the original job

The local v0.1.4 candidate resumes an ordinary job in the same chat. For a request with a Markdown attachment, use a file in the registered project or requirements directory. Run `$polyflow status` to see the coordinator's question. Reply in the same chat. The Skill reads the current question ID and sends your reply verbatim. The coordinator checks the original sources and your answer before dispatching development. An identical retry returns the same job. A conflicting reply to an answered question is rejected. The current question ID is required. Ordinary v0.1.3 receipts do not provide one. [Verification and scope](roadmap.md)

### Rework an ordinary Android job after review

The local v0.1.4 candidate verifies one rework round in the original chat and job on macOS. The verified scope is one directly changed module, a registered build environment, and the module's Gradle Debug unit tests. Have the matching Gradle distribution, JDK, Android SDK, and local offline dependencies available. To register project properties and a locked local Git dependency, run `python3 manage.py --state STATE register-android-gradle PROFILE.json`. Polyflow verifies the dependency commit against the lockfile at the job's baseline.

When unit tests pass and final review requests changes, send “按终审意见继续修复” in the original chat. Repeating that request returns the same rework round. The independent tester first runs a new regression case on the baseline and the rejected candidate. Once it reproduces the difference, the developer receives the repair. The fixed candidate reruns the module tests, including the original cases and the new case. Use `$polyflow status` to see the first review, the repair, and the new evidence bound to final approval. Verification covers the module's JUnit tests. Device verification uses a separate maintenance workflow. [Candidate checklist](roadmap.md#下一版候选清单) · [Build setup and evidence](architecture.md#哪些判断由程序做)

## Try the TypeScript shipping example

1. Extract the release ZIP and copy `examples/typescript-shipping` to a temporary directory. You can also copy the directory from the matching source tag. In an ordinary Codex chat, send `$polyflow on` and give the absolute path to the copy.
2. In the same chat, ask: “Show 今天发货 in the order list and order details when zero shipping days remain. Keep the existing logistics page wording and all other behavior.” Save the job ID and use `$polyflow status` to see the active role and final review.
3. Ask the chat to show the actual diff, tests, and review. You can also read the job status JSON. `delivery.diff` shows the patch, `delivery.actual_tests` summarizes the original, baseline with new tests, and candidate runs, and `delivery.material_files` lists the full evidence. Polyflow finds `check:unit` in `package.json` and uses `vitest.unit.config.ts` and `package-lock.json`. It runs the same new tests on the baseline and the candidate.

This release verifies single-package TypeScript projects on macOS with Node.js and npm. A project needs source files, existing Vitest tests, one identifiable `vitest run` npm script, and a matching configuration. The runner uses an existing npm v2 or v3 lockfile. It installs locked dependencies with integrity hashes from the official npm registry, disables lifecycle scripts, and runs tests in the `sandbox-exec` sandbox without external network access. If Polyflow cannot identify the script or configuration, install dependencies, or observe executed tests, check the receipt for the reason.

Polyflow records libraries the source imports, such as Zod in the example. It also records file locations and targets for relative imports and direct calls it can resolve. The developer uses those facts and the request to decide whether to change a shared rule or add a layer. The reviewer checks that decision against the same candidate and test results.

`delivery.review.approved` gives the business verdict. `delivery.review.maintenance_cost` records the explanation and its evidence. A review can approve the code and report an omission. For example, a developer may explain why the logistics page keeps its wording and omit the function choice for future order pages. `observed` lists behavior seen in executed tests for existing entry points. `inferred` lists consequences derived from code, such as the wording a future caller would get if it chose the wrong function. Status shows “维护成本：未采集” for a legacy receipt without the field.

## Try the bundled project

Run these commands from the Polyflow clone with a fresh demo directory. The Python sample uses the standard library. Its PDF attachment needs Poppler's `pdfinfo` and `pdftotext`, available with `brew install poppler`.

```sh
mkdir ../polyflow-demo && cp -R sample-project ../polyflow-demo/project
python3 manage.py init --workspace ../polyflow-demo/project --input-root ./sample-inputs \
  --standards ./standards.md --policy ./sample-policy.json --require-red --state ../polyflow-demo/state
```

Open and trust the printed `console` directory in Codex. Send `$polyflow on` to enable dispatch in this chat, then ask “Implement the shipping countdown described in 01-配送提示.md, 02-边界验收.xlsx and 03-界面显示.pdf. Show the tests and review.” With `--require-red` a new test must fail on the baseline. Use `$polyflow status` to see the job bound to this chat. Send `$polyflow off` to disable automatic dispatch. Jobs already started keep running and remain queryable. Confirm write-back after accepting the result.

## Look up a job by ID

Open a new chat in the `console` project bound to the job and send the full job ID as the entire message. The first turn queries `polyflow.status` for the current version without looking up chat history. Sending the ID only reads status.

In an ordinary chat, `$polyflow status` shows the same delivery summary. When final review passes and write-back is pending, check what was accepted and where write-back would go. For a patch snapshot, the summary shows the candidate ID and test evidence ID. Use `delivery.review_sources.binding` to check their binding to the patch. Jobs delivered as Git commits show the candidate and review commits. The tests must also identify that same commit.

The test line reports actual execution from the runner receipt. For example, “25 tests executed, all passed” comes from the approved Gradle/JUnit evidence. The developer's account is attributed separately. Missing counts in historical receipts appear as unknown.

To see the same receipt in a terminal, replace `RUN_ID` with the job ID.

```sh
python3 manage.py --state ../polyflow-state status RUN_ID
```

A clean installation restored a Python maintenance job with three versions. The new chat called `status` once. It reported all 41 targeted tests passing on V3 and 185 passes and one skip across 186 regression tests. The reviewer approved that same commit, and write-back was `not_applied` at the time. The counts came from the original acceptance records.

## Verify write-back on a copy

This workflow supports versioned Python maintenance jobs (`polyflow-native-unittest`) with a candidate commit and an independent final review. Prepare a clean, independent Git clone at the job’s **base_commit**. Restore the original `config.json` and complete `jobs/<job-id>` into a fresh state directory. Run `init` with the original workspace, inputs and registration options, adding `--writeback-copy "/absolute/path/to/clone"` to that command. The clone needs its own `.git` directory and object database.

1. In the new console, ask “Preview the files this job would change.” `preview_change` checks the full patch against the clone and returns the destination, file list, candidate commit, test evidence ID and review commit.
2. Check the destination and say “Apply the previewed version to this copy.” The console passes those three identifiers to `apply_change`. A stale approval is rejected before any file is written. A successful write leaves the changes unstaged for inspection.
3. Start a new chat in the same console and send only the job ID. `status` reports `writeback_target.kind=copy` and that target’s write-back state. Repeating the same confirmation returns `already_applied`.

In a V3 trial, the console rejected the V2 test evidence and approval. It also rejected the V2 approval paired with the correct V3 evidence. With V3 approval, write-back modified three source files and added three test files, exactly as previewed. A new chat confirmed the write-back with one status query. The original workspace stayed at its baseline.

## Resume an Android device job

This workflow supports the Debug variant of a single Android library module on macOS. Start one test emulator. Have the project's JDK, Android SDK, matching Gradle distribution and offline dependencies available. Device tests use AndroidX Test and JUnit 4. Compose tests also need the project's Compose test dependencies. The Gradle script shipped with Polyflow configures the test package and runner.

1. Describe the bug in the generated console and ask to reproduce it on the device and pause before development. Give the job the tracked production files it may change. Polyflow uses the paths to identify the module. You can supply read-only callers or specify the module with `--android-module`. The equivalent CLI command is below. Substitute a path from your project.

   ```sh
   python3 manage.py --state ../polyflow-state run \
     --title 'Keep the comment icon when the count is zero and show positive counts' \
     --android-source feature/feed/src/main/java/example/ActionBar.kt
   ```

2. The independent tester writes the device cases. A failing behavioral assertion on the baseline puts the job in `paused_before_development`. Open a new chat **in the same console project** and send just the job ID. Its first `status` query returns the requirement, baseline, module, failing assertions and next step. The developer has yet to start.
3. Ask the chat to resume the original job and stop before write-back. `resume_android_repair` dispatches the developer. Polyflow runs module Gradle regression tests and the frozen device cases against the clean candidate commit. The independent reviewer checks the Git diff, evidence and commit ID.
4. Use `status` to inspect the approved commit, patch and write-back state. If an attempt is blocked or returned for changes, inspect the reason and retry with its attempt number. The normal CLI command is `python3 manage.py --state ../polyflow-state resume-android RUN_ID`. Append `--retry-of N` to retry a failed attempt. Applying the patch requires separate confirmation.

A clean installation replayed a historical post action bar bug. Three of four baseline device cases failed. The new chat used only the public `status` tool on its first turn. Review returned the first candidate for duplicating the zero-count rule. After rework, all 865 module unit tests and all four device cases passed on the commit the reviewer approved. Both attempts used the same device configuration from the installation.

## Reading job usage

Use `get_usage` in the project console or `manage.py --state STATE usage RUN_ID`. Role time covers its calls; job time also includes orchestration and local checks such as Gradle. A call is one role invocation. A two-pass coordinator or a reviewer asking for source can make multiple calls without a rework cycle. Record active human time separately if it matters to the comparison.

Check token coverage first. Missing provider reports leave a known subtotal. Cached input is part of input and reasoning tokens are part of output. Use role time and call counts to find slow steps. Compare `call_errors` with `validation_rejections` to distinguish a failed call from a coordinator contract that failed validation. The job's test and review evidence explains candidate rejections. For speed comparisons, use the same starting commit and acceptance gate. Report failures alongside elapsed time for accepted candidates.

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
- **Project support.** Built-in adapters handle dependency-free Python projects using `unittest` and Node.js projects using `node:test`, with existing tests. Single-package TypeScript requires macOS, Node.js, npm, `sandbox-exec`, existing Vitest tests, and one identifiable `vitest run` script and configuration. Locked packages need integrity hashes from the official npm registry. Tests run without external network access. [TypeScript example and full conditions](#try-the-typescript-shipping-example) The Android adapter handles statically discoverable Kotlin, Java, and layout XML and runs Gradle unit tests. It needs a JDK, Android SDK, matching Gradle distribution, and offline dependencies. The local candidate also verifies composite-build discovery, registered locked dependencies, and same-job rework for one directly changed module. [Ordinary Android rework scope](#rework-an-ordinary-android-job-after-review) For a standard single-module Go project, add `--adapter "$PWD/adapters/go_standard.py"` at initialization.

Codex role calls have a default deadline of 150 seconds. For longer deliveries, set `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS` in the environment that starts Polyflow. It accepts integers from 1 to 900. The custom time budget starts after role isolation checks, when the model turn begins.

### Choose how the coordinator analyzes requirements

For an accepted job awaiting archival, ask the console to show each acceptance item alongside its source quote and how to verify it. New jobs expose the quotes and source references in `delivery.acceptance`. Project standards constrain work on the requested behavior. Adding a user-visible feature requires support in the request or its attachments.

Ask the console to show the current coordinator strategy. The default `classic-v1` writes the specification directly. With `extract-check-v1`, the same role and model first extract requirements with sources, then check the original brief for omissions and contradictions. With `markdown-sections-v1`, the coordinator uses Markdown excerpts, line numbers, and heading paths to combine requirements across `##` sections. Splitting into sections still leaves a 190,000-byte limit for the combined source JSON. All three produce the same contract format. Unresolved questions stop the job before development begins.

```sh
python3 manage.py --state ../polyflow-state strategy
python3 manage.py --state ../polyflow-state set-strategy extract-check-v1
python3 manage.py --state ../polyflow-state set-strategy markdown-sections-v1
python3 manage.py --state ../polyflow-state set-strategy classic-v1
```

Each job keeps the strategy selected at dispatch through its subtasks and retries. Older configurations default to `classic-v1`. The Markdown strategy uses direct analysis when there is no Markdown attachment. Use a console that points to a version of Polyflow with the strategy tools. Projects registered through the macOS launcher pin their tool version. [Markdown heading comparison](../examples/markdown-sections/README.md) · [Earlier strategy comparisons](../examples/coordinator-strategies/README.md) · [Upgrade a launcher project](../macos/README.md)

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

To try the included Android fixture, prepare its SDK, JDK and offline Gradle environment, choose a fresh output path, then run the command below. The sample fixes the responses for the first three roles for repeatability. It makes real Git commits and runs Gradle locally. Add `--live-reviewer YOUR_CODEX_MODEL` for a live review of each commit. [Environment and example](../examples/favorites/README.md) · [Runner](../examples/favorites/run.py)

```sh
python3 examples/favorites/run.py --output ../favorites-run
```

## Split two independent subtasks automatically

In a registered Python `unittest` repository, commit the shared integration test as `integration/test_delivery.py`. Polyflow runs it in the isolated merge snapshot alongside the existing suite and both branches' new tests.

Send the original requirement with `start_job` and set `subtask_concurrency` to `2`. The coordinator assigns the subtasks. Use `1` to run the same workflow sequentially from the same base.

```sh
python3 manage.py --state ../polyflow-state run --title "$request" --subtask-concurrency 2
python3 manage.py --state ../polyflow-state status "$run_id" --wait 10
python3 manage.py --state ../polyflow-state usage "$run_id"
```

Status shows the split, child commits, recovery evidence when applicable, and the final regression and review. A successful run advances the local `polyflow/<run_id>` branch to the reviewed commit. Polyflow can make one technical recovery attempt. Release archival remains unavailable for this mode. [Logistics conflict examples](../examples/dual-conflicts/README.md)

For `needs_clarification`, bring the coordinator's question to the requester. After they respond, call `answer_job` with the same `run_id`, the current `question_id` from status, and their wording in `answer`. Use the same values for a transport retry.

```sh
python3 manage.py --state ../polyflow-state answer "$run_id" "$question_id" "$answer"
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

Confirmation removes job materials, including the requirement copy, patch, test reports and review, and retains a small index linking the job ID to the release commit. If cleanup is interrupted, confirm again with the same full commit ID to continue. The Favorites Tab walkthrough follows a real job from Codex through Gradle, review, write-back, Git release tag and archive. [Full walkthrough and results](../examples/favorites-lifecycle/README.md) · [Archive process](../docs/architecture.md#发布后如何归档)

### Archive a Python job with revisions after write-back to a copy

Commit the approved source and tests in the project copy. From the console bound to that copy, call `archive_job` with the local release tag as `revision` to preview cleanup. Polyflow checks the latest revision's tests and approval, the write-back receipt for that copy, and the release commit's Git tree. Review the release commit, the cleanup list, and the items marked for retention.

To confirm, set `revision` to the full `release_commit` from the preview. Pass the preview's `cleanup_manifest_sha256` and set `confirmed=true`. If you used a release tag for the preview, pass it as `release_tag` to verify that it still points to the approved commit. Polyflow recomputes the digest under the same job lock. If the digest or release identity changes, confirmation fails and leaves the files and archive index as they were. Run a new preview and review the changes.

```sh
python3 manage.py --state "$copy_state" archive "$run_id" --revision "$release_tag"
python3 manage.py --state "$copy_state" archive "$run_id" \
  --revision "$release_commit" --cleanup-manifest-sha256 "$cleanup_manifest_sha256" \
  --release-tag "$release_tag" --confirmed
```

Archival removes the listed job files and the copy's write-back receipts. It retains the source, tests, release commit, tag, all worktrees, and items marked for retention in the preview. If cleanup stops partway through, resume with the same full release commit and approved digest. After archival, open a new chat in the copy's console and send only the job ID. `status` returns `archived`, the revision number, the release commit, and the copy's `applied` write-back state from the archive index.

### Register temporary Git worktrees

Ask “Create a temporary worktree for this job, with the key favorites-list,” or use the command below. `create_worktree` returns a path and base commit. Reusing the same key for the same job returns its registered worktree.

```sh
python3 manage.py --state ../polyflow-demo/state worktree "$run_id" --key favorites-list
```

The archive preview lists each registered tree, its proposed action and the reason. Polyflow rechecks at confirmation. It can remove a clean tree while retaining another tree with unsaved work and the job materials. Save the work, then confirm again using the same release commit.

Worktrees start with detached HEAD. Before cleanup, save commits that are reachable only from a worktree on a local branch. Locked trees and trees with untracked or ignored files are retained too. Register the root of a Git worktree as the project. Polyflow reports when external content filters configured in the repository prevent a safe check. Manually created trees and trees belonging to other jobs stay under their respective owners' control. The built-in role workflows can still use their temporary project snapshots.
