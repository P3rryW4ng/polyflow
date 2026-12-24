# Project setup and delivery

[Quick start](../README.en.md) · [中文](guide.md)

## Verify a v0.2.3 candidate install or upgrade

The published baseline is v0.2.2. For a candidate trial, use the local ZIP and manifest in a separate install directory. For a clean install, install the complete `skills/polyflow/` directory from the candidate source. When upgrading from v0.2.2, replace the full Skill first, then send `$polyflow on` in the same ordinary Codex chat. Check the source, version and SHA-256 before approving the host prompt. After publication, use the Skill from the matching tag and the GitHub Latest release source.

## Multi-file Android drafts and project-native tests

The local v0.2.3 candidate can resume an existing draft containing multiple production files in one module. Ask Polyflow to continue the existing job in the enabled chat. `$polyflow status` shows affected files, the test route, the Gradle task and any blocker. The native route runs historical tests first, then runs the same acceptance tests on the original code, the candidate and a compiling negative control. Its independent review binds the tested patch and evidence IDs.

Gradle uses the project's registered offline settings and locked dependencies. Ambiguous test variants or missing dependencies can block execution. The live trial covered wallet configuration mapping, gate events, independent templates for two scenarios, message fallback and the existing gate recovery assertion. Actual device rendering, external protocols and the rest of the job require separate evidence. See the [project-native test flow](architecture.md#本地候选的原生测试路线).

## Versions and scope

Check [installation and upgrades](#enable-polyflow-in-an-ordinary-codex-chat) first. Automatic document dispatch, read-only previews, same-job confirmation and copy regression require the matching Skill and runtime from v0.2.0 onward. The maintenance baseline is v0.2.2. The coordinator timeout changes below are local candidate features.

To test the source build, use the [Skill directory](../skills/polyflow/SKILL.md) and runtime from the same commit. Run `python3 build_release.py VERSION OUTPUT_DIRECTORY` at the repository root with a three-part numeric version and a new empty directory. In the environment of an isolated test chat, point `POLYFLOW_RELEASE_DIR` at that directory and `POLYFLOW_SKILL_HOME` at a separate installation directory. Check the package source and project path when enabling.

## Automatic document mode

**Use the matching v0.2.0 Skill and runtime.** For the example below, stop after copying the files into the temporary gallery directory. You can run it without Git or a write-back copy. Save the [original Chinese requirements](guide.md#文档自动模式) as `requirements.md` there. Inside a Git repository use a clean, tracked document or a file in the registered intake directory.

1. Start an ordinary Codex chat at the project root and send `$polyflow on`. Check the selected path. An existing chat keeps its binding and read-only preference. New chats check Git and build markers in the working directory, falling back to the bundled sample when unrecognized.
2. Send only the file reference to `requirements.md` in the same chat. Leave the message body empty. The host may request approval to install or launch the worker.
3. The chat reports the job ID and follows it in the same turn. Answer a genuine business question to resume the same job. Inconclusive evidence, unsupported calls or an environment failure stop execution with a reason. If the turn is interrupted, use `$polyflow status`. There are no offline notifications.

The two input changes share a function and ship in one isolated patch. Check the affected callers, test results, independent review and patch location. A proven compatibility regression or reviewer rejection permits at most one automatic repair. Applying, committing and publishing remain separate decisions. For read-only plans use `$polyflow on 只读预览`. To restore ordinary dispatch use `$polyflow on 恢复默认派单`.

This example covers one TypeScript package, Vitest, a statically resolved chain and one shared function. Other projects use their existing adapters. Supply independent files inside the project or registered intake directory. Symbolic links and hard-linked files are rejected. Text-only jobs retain their existing behavior.

### Sending multiple files

Attach 1–12 files in one message. For example, save the first sentence of the [Chinese example](guide.md#文档自动模式) in `requirements.md`, the legacy channel rule in `backend.md` and the display constraints in `ui.md`. Send all three together. Later messages are not appended automatically. You can include an XLSX analytics plan. Check that the acceptance criteria cover each important event and field, even if the coordinator cites lines, PDF pages or spreadsheet cells from each file.

- Supply UTF-8 Markdown or TXT, searchable PDF (requires Poppler), or XLSX. Each file may be up to 8 MiB. Extracted sources including citation metadata have a combined limit of 190,000 bytes. Formulas are not recalculated.
- Put the relevant API fields, examples and constraints from JSON or YAML in Markdown. Figma URLs remain plain text. Document key UI states, copy and interactions in a supported file. Images, design nodes and pixel comparisons are outside automatic verification.
- Automatic analysis combines the sources. This example needs one unambiguous legacy `null` rule. Multiple independent `null` examples can stop analysis. Check the reason on the job.

## Gallery refund example

On macOS with Node.js and npm, run the following commands at the root of the extracted v0.2.0 ZIP or matching source. They combine the five layers with the shared lockfile and configuration, then create a disposable baseline and independent copy. All Git history stays in a new temporary directory. Allow access to the public npm registry and local use of `sandbox-exec`.

```sh
demo="$(mktemp -d)"
mkdir "$demo/gallery"
cp -R examples/task-graph/gallery-layers/lib examples/task-graph/gallery-layers/specs "$demo/gallery/"
cp examples/task-graph/gallery-layers/package.json examples/task-graph/gallery-layers/tsconfig.copy.json "$demo/gallery/"
cp examples/task-graph/gallery/package-lock.json examples/task-graph/gallery/tsconfig.json examples/task-graph/gallery/vitest.config.ts "$demo/gallery/"
git -C "$demo/gallery" init -q --template=
git -C "$demo/gallery" add -f -- .
git -C "$demo/gallery" -c user.name=Demo -c user.email=demo@example.invalid -c core.hooksPath=/dev/null commit -qm baseline --no-gpg-sign
git clone -q --template= --no-local --no-hardlinks "$demo/gallery" "$demo/copy"
printf '%s\n' "$demo/gallery" "$demo/copy"
```

Use the two printed paths in order in the activation message below. Omit the copy if you only need a preview. Use a chat that has no other project binding.

**Preview impact before development.** In an ordinary Codex chat, enable preview mode for the project once. Send the business request and check status.

```text
$polyflow on in preview-only mode for /first/path with write-back copy /second/path
If an event is cancelled, expired unused tickets should display “Online review” for online purchases and “Desk review” for counter purchases. Keep all other behavior and page prefixes unchanged.
$polyflow status
```

The [Chinese five-layer trial](../examples/task-graph/gallery-layers/README.md#普通聊天只预览) found three assertions to update, five to add and ten to keep. The reply maps each change to callers, test lines and expected labels. If dynamic dispatch prevents verification, it shows the reason and withholds the plan. Queries replay a frozen static preview. They never refresh the project or run Vitest. Request a new preview after changes.

**If the project has no registered compatibility check**, include the legacy behavior in the original request. For the Chinese gallery example, append this sentence.

> 历史订单渠道为 null 时沿用原有规则，活动取消且过期未核销仍显示「申请复核」。

This preserves “申请复核” for expired, unused tickets from cancelled events when an older order has a `null` channel. Leave `polyflowCopyCase` out of `package.json`. Use `$polyflow status` to check the [arguments, expected label and rationale](../examples/task-graph/gallery-layers/README.md#写回前主动补建兼容用例) under “兼容保护”. The tester compares the request, shared function and existing assertions to find gaps without duplicating coverage. The totals already include this case.

This path supports one `null` argument in place of a string enum. The other arguments must match at least two changed combinations. Use a single Chinese sentence in the chat request with the literal `null`, an instruction to preserve the behavior and one exact label in quotes. Unclear evidence or disagreement between the coordinator and tester stops the plan.

**Continue on the same job.** Check the displayed plan, then send the exact confirmation below in the same enabled chat. The second message queries progress.

```text
确认按这份预览继续开发
$polyflow status
```

The Skill reuses the displayed job ID and preview digest. Repeating the confirmation replays the same job. Changes to the baseline, tests or standards require a new preview and confirmation. An unresolved chain or a missing direct test file for an addition prevents confirmation.

The [local example](../examples/task-graph/gallery-layers/README.md#确认预览后原单开发) limits production edits to the shared function and test edits to the confirmed plan. Read the full suite, isolated assertions and reachable input checks separately. These counts overlap. Independent approval covers the tested patch only. Writing to a copy takes a separate confirmation. The chat keeps its previous mode for new jobs.

After confirmation, Polyflow adds the missing compatibility assertion to an existing test file. It must pass on the old code. If only that new assertion fails on the candidate, Polyflow compares source versions and test configurations. A confirmed code regression gets one repair attempt on the same job with the tests frozen. Polyflow reruns the checks and requests independent review before offering the patch for write-back.

Preview mode persists across reactivation and upgrades for this chat only. Ask `$polyflow on` to restore normal dispatch before submitting a separate development request. To preview just one request in a regular chat, say so in that message. The Skill passes `--workflow impact-preview` for this job only. The same workflow is available to CLI `run`, `chat start` and MCP `start_job`. This version handles a single statically resolved chain in a macOS single-package TypeScript + Vitest project. Quote exact target strings. The parser prepares locked dependencies in a temporary folder with install scripts disabled.

**Inspect the reviewed patch and confirm a write to a copy**

Prepare a clean, independent Git clone whose tree matches the source baseline. Specify the clone on first activation or reactivate the same project in the original chat.

```text
$polyflow on in preview-only mode for /absolute/project/path with write-back copy /absolute/clone/path
```

The destination is shared by chats on this project. Confirmation cannot change it. After the steps above and independent approval, send `查看实际改动和测试结果` in the enabled chat bound to the job. Check the destination, full diff, tests and review. Only if you intend to write this patch to that clone, send the first message below. The second checks status.

```text
确认将这份改动写回示例副本
$polyflow status
```

If the source or clone has changed, Polyflow refuses the old approval and preserves the changes for revalidation. After applying the patch it reads the clone back, runs the full Vitest suite in a fresh isolated directory and compares test identities. If the run fails or stops, the copy stays modified and status reports the problem separately. Repeating the confirmation replays the receipt. It never stages or commits changes or writes to the original project. See the [gallery example and stale approvals](../examples/task-graph/gallery-layers/README.md#终审后确认写回副本).

**When the write succeeded but regression failed or stopped**

Check `$polyflow status` first. The copy and the original failure reports stay in place. Status separates the review-time tests from the post-write attempt and lists failing cases when available. After resolving the environment issue, leave the copy unchanged and send these messages separately in the same enabled chat.

```text
继续副本回归
$polyflow status
```

The first message asks to rerun the full suite. The Skill reuses the displayed job ID, write-back approval ID and failed attempt number. It never applies the patch again or invokes model roles. Repeating the same request returns the recorded result. A later failure takes a new explicit retry. If you edited the copy, Polyflow stops and preserves your work. Revalidate the changed version without discarding your edits.

**When a code change caused the failure**

Polyflow v0.2.0 supports an opt-in strict compiler check for the [gallery example](../examples/task-graph/gallery-layers/README.md#写回后自动返工). On the first write to the copy, Vitest must pass and the compiler must report one error in the changed source file. Polyflow reproduces it and changes only that file back in an isolated control. If the control passes and the tester confirms the cause, the developer gets one repair attempt on the same job. Polyflow freezes the tests and requires a full rerun, strict compilation and a new independent review. Inconclusive evidence leaves the failed copy intact.

Check `$polyflow status` for the diagnosis. After V2 passes review, send “查看实际改动和测试结果” to see the delta from V1. Send “确认将这份改动写回示例副本” only after checking it. Polyflow verifies the copy again, applies the delta and reruns the checks. Changes to the copy or a stale approval block the write. “继续副本回归” remains a test-only retry.

For a separate check after writing to the copy, register [a legacy call](../examples/task-graph/gallery-layers/README.md#区分代码测试和环境问题) under the top-level `polyflowCopyCase` key in `package.json` before dispatch. This requires the strict compiler check. State the legacy behavior to preserve in the requirement. The preview shows the arguments and the test's expected value. Registration keeps this post-write workflow and disables automatic compatibility test generation during impact planning.

The status reply lists the regular suite, compiler and independent business check separately. When only the business check fails on the first write, Polyflow compares old and new source under both the project and neutral configurations. A confirmed code regression can trigger one repair. A wrong test expectation, configuration-dependent output or inconclusive evidence leaves the failed copy intact. No assertion or configuration is automatically changed. Ordinary Vitest failures alone do not trigger this diagnosis.

**Development job summaries**

After an ordinary TypeScript + Vitest job passes review, use `$polyflow status` to see the static call chain in the baseline and the new cases linked to acceptance criteria. Counts show baseline failures and candidate passes separately from the whole regression suite. If a single chain cannot be established, the summary says so. The ordinary workflow keeps existing test entry files intact. The [five-layer example](../examples/task-graph/gallery-layers/README.md#复现) separately exercises historical assertion migration and stops before edits when a target is dynamic.

For repeated review rounds on an ordinary single-module Android job, read `status.next_review_attempt` and have the Skill use `repair-android --expected-attempt N`. Reuse N for retries of that request. Use the newly reported number to resume after another rejection or interruption. Usage separates execution (`active_ms`), user wait (`user_wait_ms`) and wall time (`wall_ms`). Missing durations or token totals stay unknown. Known amounts are reported separately.

With v0.2.0, ask the Skill to list `roles`. Run `set-role-strategy developer impact-v1` to focus on callers and maintenance trade-offs, or `set-role-strategy developer default-v1` to restore the default. The change applies to new jobs for the registered project across chats. Restore pinned instructions before resuming if their contents changed. Confirm a repaired snapshot with the preview's `candidate_id` and `evidence_id`.

Use `set-role-strategy tester generalize-v1` to have the tester derive a shared rule from a specific defect and choose related callers and inputs. Restore the default with `set-role-strategy tester default-v1`. This affects future jobs for this project. The tester uses only the supplied public evidence and its own instructions. Mutation scoring remains a separate experiment. [Blind trial and costs](../examples/task-graph/transfer-results.md)

The [property testing example](../examples/task-graph/README.md#让程序为属性生成输入) runs from a source checkout. The tester derives the rule and the controller supplies reproducible nonnegative integers. This experiment leaves normal dispatch and installation unchanged.

In the [business boundary experiment](../examples/task-graph/README.md#从业务材料发现边界), the tester cites changes in behavior from the supplied documents, code and tests. The controller checks the comparisons and samples nearby integers within the same budget. This optional local experiment uses the synthetic shipping fixture.

The [schedule change example](../examples/task-graph/schedule-conflict/README.md) separates current requirements from implementation facts and historical assertions. The coordinator cites an explicit change or asks for the missing business decision. This local experiment uses temporary reference code and does not approve a delivery.

In the [historical test update trial](../examples/task-graph/schedule-conflict/history-update.md), the tester accounts for every existing case. An independent reviewer checks the measured diff. The trial runs the historical tests separately so new boundary tests cannot mask a weaker assertion. It is limited to the shipping example in a source checkout.

The [multiple-assertion trial](../examples/task-graph/schedule-conflict/multiple-assertions.md) preserves the original method and replays each independent check separately. This exposes failures hidden by the first exception. Compare the tester’s decisions with each independent review and the measured results on faulty outputs.

The [offline podcast trial](../examples/task-graph/podcast/README.md) uses TypeScript and Vitest. Compare the tester’s line-by-line decisions with both independent reviews. Then check which faults the historical suite catches on its own. This local experiment uses a synthetic project and a predefined table of expected behavior. Text-only feature jobs retain historical tests. The local automatic document route can update verified assertions within its approved scope.

The [gallery ticket experiment](../examples/task-graph/gallery/README.md) derives inputs from TypeScript parameter types. The tester proposes rules and the coordinator checks each input independently. Compare both reviews against the actual Vitest results. A missing decision pauses the experiment before development. [Resume the original trial](../examples/task-graph/gallery/resume.md#复现) with its question ID and one answer. Only unresolved inputs get new expectations. Vitest rechecks every input. This source-only trial keeps evidence outside the repository and does not apply changes.

To change part of the accepted decision, [open a second question](../examples/task-graph/gallery/rounds.md#复现) with the first question ID and `--revise`. Read the new question, then submit the scope and new label with the new ID and `--answer`. Retrying the old question cannot overwrite its answer. Only affected expectations are recomputed. The full input set runs again and the first approval stays with its original snapshot.

For an input without an existing assertion, follow the [ticket desk example](../examples/task-graph/gallery/gaps.md#复现). Check the tester’s `additions`, the failure on the previous source before development, and the new test in the proposed patch. Only the added case may fail on the previous source. The full suite must pass on the candidate.

For a [mixed revision](../examples/task-graph/gallery/mixed.md#复现), put each channel’s new label on its own line in the same answer. Inspect the decision for each existing assertion and the reason for adding a case. Before development, only the revised and the added assertions may fail. This local trial covers one update and one addition in one file.

Use the [cross-module example](../examples/task-graph/gallery-modules/README.md#复现) to compare tests in different files. Run `python3 -B examples/task-graph/coverage_trial.py "$evidence"` with a new output path outside the repository. Add `--verify` to check the saved reports without new model calls or test runs. Inspect the decisions in `decision.json` and the paired results in `witnesses.json`. For the same business input, `both` lists faults that failed both assertions. A fault in `split` failed only one. For example, losing an order prefix breaks the page test while the shared function still returns the right text. This local trial covers direct calls within one TypeScript package.

Ordinary jobs default to feature development. For a reproduce-first fix, use `--workflow bugfix` with the local Skill or CLI, or pass `workflow="bugfix"` to MCP `start_job`. If the original passes the reproduction tests, the result is `not_reproduced` with no patch. Missing or skipped reproduction tests and runner errors block development. This option applies to generic adapters only. Android module, device and subtask jobs keep their own entry points.

To request dependency scheduling, use a clean Git baseline with the built-in Python unittest adapter and a tracked `integration/test_delivery.py`. Ask the Skill to run sequentially or allow two tasks at once. It adds `--graph-concurrency 1` or `--graph-concurrency 2` to `start`. MCP accepts `graph_concurrency`. Omit `workflow` in both cases. Only if `can_resume_graph=true`, run `resume-graph --expected-attempt N` using the current `graph_attempt`. Keep N for duplicate requests. Inspect the final regression and review against the local branch tip before deciding whether to merge. [Run the paired example](../examples/task-graph/README.md)

From a source checkout, you can [check the two shipping test suites for missed faults](../examples/task-graph/README.md#只补测已验收的配送示例) after a paired run. Scoring runs offline. Only the step that adds tests calls a model. The experiment writes to a separate directory and leaves both original approvals intact.

The optional [blind comparison](../examples/task-graph/README.md#自动生成错误并盲测) adds live risk analysis calls. It freezes all proposals and test additions before scoring them offline against the previous holdout and valid rewrites. Detection and false alarm rates apply only to this shipping example.

## Enable Polyflow in an ordinary Codex chat

Select the matching tag in [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases) and install its entire [skills/polyflow](../skills/polyflow) directory. Send `$polyflow on` in an ordinary Codex chat. On first use, the Skill shows the release source, version, install path and project. After you approve Codex's command prompt, the Skill checks the version, host chat ID and project returned by the installed runtime. Version 0.1.4 defaults to a private copy of the bundled sample. Version 0.2.0 checks the current project first for new chats and preserves existing bindings. To select a different authorized project, give its absolute path before enabling.

Send the development request in the same chat. Polyflow returns the job ID. Use `$polyflow status` to see its delivery summary and active roles. Running `$polyflow on` again checks the release manifest. The installed runtime is reused if the version matches. An approved update is activated after validation, and a failed update leaves the previous version available.

The default release source is [GitHub Releases](https://github.com/P3rryW4ng/polyflow/releases) and the default installation root is `~/.local/share/polyflow`. Public installs use the manifest and ZIP from the same release. A local package test verifies only that build.

### Upgrade from v0.2.0 to v0.2.1

**Use isolated candidate packages before publication.** Once released, back up the old Skill outside the skills directory. Replace the full `skills/polyflow` directory from the matching tag, including `SKILL.md` and `scripts/polyflow.py`. The old Skill ends an ordinary text turn after dispatch even if the runtime has been updated.

Send `$polyflow on` in the original chat and check for version 0.2.1 before approving. Verify the chat, workspace and job ID. Upgrading neither resubmits jobs nor fabricates historical events. Existing workers keep their original runtime. Wait for an active turn to end before changing its Skill. See [live updates for new jobs](#follow-a-job-in-chat).

### Upgrade from v0.1.4 to v0.2.0

Back up the old Skill outside the skills directory and replace the entire directory from the v0.2.0 source, including `SKILL.md` and `scripts/polyflow.py`. Ordinary chats check Latest by default. Before publication, test only against the matching local package in an isolated install. In the original chat, send `$polyflow on`. Check the source, target version and location before approving. Run `$polyflow status` to compare the job ID and delivery state. Enabling again reuses the runtime. Upgrading leaves blocked jobs and pending write-back decisions in place. Use a new chat for another project.

### Upgrade from v0.1.3

`$polyflow on` updates the installed runtime and keeps the chat's existing job binding. Codex manages the Skill directory separately. To enable clarification replies and Android review rework after v0.1.3, update the Skill as well.

1. Take the entire `skills/polyflow/` directory from the verified source for the same version. Move the installed directory outside the skills directory as a backup, then replace it under the same name. Update `SKILL.md` and `scripts/polyflow.py` together.
2. Stay in the original chat. On the next turn, use the updated Skill and send `$polyflow on`. Approve the runtime update if prompted. Run `$polyflow status` to check the original job ID. If the runtime was upgraded first, enabling again reuses that version.

For a local candidate, use its local source and release ZIP. For a published release, install the entire Skill from the tag matching the runtime. [v0.1.4 release scope](roadmap.md#v014-已发布能力)

### Answer a question on the original job

Polyflow v0.1.4 resumes an ordinary job in the same chat. For a request with a Markdown attachment, use a file in the registered project or requirements directory. Run `$polyflow status` to see the coordinator's question. Reply in the same chat. The Skill reads the current question ID and sends your reply verbatim. The coordinator checks the original sources and your answer before dispatching development. An identical retry returns the same job. A conflicting reply to an answered question is rejected. The current question ID is required. Ordinary v0.1.3 receipts do not provide one. [Verification and scope](roadmap.md)

### Continue an offline Android job in an ordinary chat

This entry point ships with v0.2.2. For an upgrade, first replace the entire `skills/polyflow/` directory with the matching copy. In the original chat, send `$polyflow on` and verify the source, SHA-256 and target version before approving. For an isolated trial use a separate `POLYFLOW_SKILL_HOME` and the local release directory. Existing jobs retain their state and running workers keep their original runtime. For a clean install, start with the matching Skill and use the same activation step.

Explicitly ask to continue the original job and supply its ID in a normal chat for the registered project. The runtime validates the original request, clarifications, fixed Git baseline, prior candidate and executed test evidence. It advances from a registered development draft, an approved offline slice, or an approved batch. If initial large-project discovery stopped before a draft, use the maintenance checkpoint procedure below. A new request with no historical checkpoint follows ordinary dispatch.

`$polyflow status` shows the active role, completed work, remaining dependencies and current candidate. Notifications appear while the chat follows the job. Validation is limited to macOS, an existing registered Android Git baseline, pinned local Kotlin/JVM and JUnit, separable same-module logic and one traceable direct cross-module caller. Backend contracts, other callers and device behavior remain separate verification work. The write-back entry point refuses a partial result.

The historical Android offline status check rebuilds a Git index in a temporary directory. The host must allow writes there. A fully read-only sandbox may display a revalidation result; use a chat that permits temporary files to check it again. The status check leaves the business worktree unchanged.

After an entry check stops, a new explicit continuation can retry the entry stage from the approved batch. The chat reads the attempt number from the job. A retransmission returns the existing attempt, and the first failure and subsequent evidence stay available.

### Resume module discovery

**Local candidate, CLI from a source checkout only.** This applies to an ordinary Android job blocked at `discovery`. It requires the original Git commit, acceptance criteria, any clarification history, the recorded offline Gradle model and the original reports. From the Polyflow source directory, substitute the project state directory and job ID for `DIR` and `RUN_ID`.

```sh
python3 manage.py --state DIR resume-android-discovery RUN_ID
```

The preview is read-only. Check the acceptance and clarification counts and the original commit. The draft uses that commit even if the branch has advanced. To proceed on that baseline, replace `ID` and `SHA` with the full `checkpoint_id` and `base_commit` from the preview.

```sh
python3 manage.py --state DIR resume-android-discovery RUN_ID --checkpoint-id ID --base-commit SHA
```

Polyflow rechecks the saved inputs and reads source files on demand. It reuses the contract and Gradle model without rerunning requirements analysis or Gradle. Run `python3 manage.py --state DIR status RUN_ID` to check progress. A `development_draft` result means the current attempt directory contains a first-step `draft.patch`. Tests and review remain pending. The business checkout stays untouched.

Repeating a confirmation returns the same attempt's status. If the attempt is blocked, resolve the cause and preview again to obtain a fresh checkpoint ID. If the input exceeds the limit, use the reported character counts to reduce the amount of material in a single request.

### Verify one task from a development draft

**Local source checkout, maintenance CLI only.** Start from `development_draft` and choose a rule that needs no Android runtime or backend protocol. The supported scope is one pure Kotlin draft, one new function and one JVM test file in the same module. This requires macOS, `sandbox-exec`, Android Studio's JBR 21 and the [pinned dependencies](../android_kotlin_runner.py) in the local Gradle cache, including Kotlin 2.2.21 and JUnit 4.13.2.

Run the first command with an original acceptance ID in place of `AC_ID`. This read-only preview shows the commit, module, draft digest and clarification count. If the scope matches, put the returned `pin_id` and `base_commit` in place of `PIN` and `SHA` in the second command. Check the same job with the third command.

```sh
python3 manage.py --state DIR resume-android-slice RUN_ID --focus-id AC_ID
python3 manage.py --state DIR resume-android-slice RUN_ID --focus-id AC_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

A `slice_passed` verdict covers only this task. Use `result.iteration` to select `round-N` under `artifacts_dir`. Inspect `slice.patch`, `evidence.json` and `review.json`. The tester supplied the faulty control. Repeating a confirmation returns the current status. If you see `needs_revalidation`, inspect what changed and request a fresh preview. This workflow cannot authorize writeback or establish that the app works end to end.

### Run several offline tasks on the same job

**Unreleased maintenance CLI.** Start from `slice_passed` with the same roles and offline Kotlin/JVM toolchain. Run the first command from the Polyflow checkout for a read-only preview. Verify the original commit, approved snapshot, acceptance count and clarification count. To continue, replace `PIN` and `SHA` in the second command with the full `pin_id` and `base_commit`. No list of task IDs, functions or tests is required.

```sh
python3 manage.py --state DIR resume-android-batch RUN_ID
python3 manage.py --state DIR resume-android-batch RUN_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

After one confirmation, the coordinator classifies each original requirement. Polyflow schedules new rules and test-only tasks in dependency order. It runs each against a faulty control and the candidate, then runs the combined suite with the previously approved tests before independent review. Use the third command to check progress. Repeated confirmation returns the current status. If an execution step cannot proceed safely, the job stops and retains its evidence.

- Inspect `reason` and `remaining` in `result.coverage`. A rule can pass locally while its API or UI integration remains open.
- Inspect the quotes and plan in `artifacts_dir/plan.json`. Select `round-N` using `result.iteration` and check `batch.patch`, `regression/result.json` and `review.json`. Each task's `selected.json` identifies the trial used for that round.
- `batch_passed` approves the offline scope only. Evidence changes return `needs_revalidation`. Inspect the changes and obtain a fresh preview before confirming a rerun. This entry point cannot authorize writeback or build an APK.

### Verify one cross-module page entry on the same job

**Unreleased maintenance CLI.** Start from `batch_passed` with the same state directory, roles and offline Kotlin/JVM toolchain. From the Polyflow checkout, run the first command for a read-only preview. Check `integration_count`, the prior candidate ID and evidence ID. To continue, replace `PIN` and `SHA` in the second command with the full `pin_id` and `base_commit` from the preview. Use the third command to check progress and the verdict.

```sh
python3 manage.py --state DIR resume-android-entry RUN_ID
python3 manage.py --state DIR resume-android-entry RUN_ID --pin-id PIN --base-commit SHA
python3 manage.py --state DIR status RUN_ID
```

After confirmation, Polyflow looks for a Compose `*Screen.kt` next to a ViewModel named in the remaining `integration` criteria. Both files must share a name prefix and the page module must directly depend on the shared module. It takes no file path or criterion ID. This version requires Kotlin state classes that can be extracted and compiled separately and a nullable string argument computed with `takeIf`.

`entry_passed` covers independent review of the argument logic and the combined offline run of previous and new tests. Check `focus_id`, `target_module`, `caller`, `tests` and `limits` in `result`. Repeating confirmation does not restart execution. If evidence changes, investigate and preview again. The check does not run the full page, Gradle build, device tests or backend integration. Writeback preview and application are disabled.

### Rework an ordinary Android job after review

Polyflow v0.1.4 verifies one rework round in the original chat and job on macOS. The verified scope is one directly changed module, a registered build environment, and the module's Gradle Debug unit tests. Have the matching Gradle distribution, JDK, Android SDK, and local offline dependencies available. To register project properties and a locked local Git dependency, run `python3 manage.py --state STATE register-android-gradle PROFILE.json`. Polyflow verifies the dependency commit against the lockfile at the job's baseline.

When unit tests pass and final review requests changes, send “按终审意见继续修复” in the original chat. Repeating that request returns the same rework round. The independent tester first runs a new regression case on the baseline and the rejected candidate. Once it reproduces the difference, the developer receives the repair. The fixed candidate reruns the module tests, including the original cases and the new case. Use `$polyflow status` to see the first review, the repair, and the new evidence bound to final approval. Verification covers the module's JUnit tests. Device verification uses a separate maintenance workflow. [v0.1.4 release scope](roadmap.md#v014-已发布能力) · [Build setup and evidence](architecture.md#哪些判断由程序做)

## Follow a job in chat

**Local candidate only.** Use the Skill and runtime from the same checkout. The v0.2.0 release does not include these incremental updates.

Enable `$polyflow on` in an ordinary chat, then send a requirement or document. The chat acknowledges the job ID and follows the worker in the same turn. It reports role changes, reconnection, retry delays, test counts, requests for changes and the final outcome. Fast transitions can be grouped. If a business decision is missing, answer the question in that chat.

Use `$polyflow status` for a snapshot of active roles and models, elapsed time, the next action, retries and review rounds. During a retry delay, check the cause and countdown. Test counts use observed results. Write-back still requires separate confirmation.

- An accepted job can keep running while the main chat reconnects. A reader that retains the last delivered sequence can catch up. A status check consumes no notifications.
- Closing the chat, ending the turn or using `$polyflow off` stops chat updates. It does not cancel the worker. Return to the same chat and check `$polyflow status`. Polyflow cannot change the host chat model or guarantee immediate delivery during a host outage.
- Run `python3 -IB examples/model-recovery/run.py --progress` for the [offline demonstration](../examples/model-recovery/README.md#观察普通文字工单). The Skill handles `wait --run-id <job UUID> --after <last sequence>` internally.

## When a role times out or the server is busy

Once a job has been accepted, its Codex worker waits automatically. Use `$polyflow status` to see the cause, attempt count, next model and remaining seconds. Do not resubmit the requirement. The primary model gets one retry. If both attempts fail, a previously authorized backup can make one final attempt. Each new call starts on the primary.

Set `STATE` to the state directory of a registered project. Run the first command to list models. Set `PRIMARY` and `BACKUP` to two different concrete Codex model IDs before running the other two commands.

```sh
python3 manage.py --state "$STATE" models
python3 manage.py --state "$STATE" set coordinator codex "$PRIMARY" --fallback-model "$BACKUP"
python3 manage.py --state "$STATE" roles
```

To revoke authorization, run `python3 manage.py --state "$STATE" set coordinator codex "$PRIMARY" --clear-fallback`. In MCP, set the role's `fallback_model` with `set_roles` or pass `null` to clear it. Changes apply only to new jobs. Changing the primary or backend clears the old authorization.

Explicit retry intervals in seconds or milliseconds take precedence, with a minimum of one second. Otherwise the delays are 5 and 10 seconds. Recovery stops if the cumulative scheduled wait would exceed 600 seconds for this call. Authentication, quota, rate limit, protocol and invalid delivery errors do not trigger failover. In `get_usage`, look for `technical_retry_calls` and `retry_wait_ms` to distinguish retries from business rework.

A typed interruption can trigger an in-turn Codex reconnect. Repeated disconnects do not extend the original deadline. A final disconnect or reconnect timeout preserves any remaining explicit delay before applying the retry limits.

The [offline example](../examples/model-recovery/README.md) exercises recovery within one worker. After a worker stops, automatic recovery ends. The next section describes the conditions for explicit recovery.

### Resume an initial requirements timeout

This local candidate after v0.2.2 needs the matching Skill and runtime. In the original enabled chat, run `$polyflow status`. After automatic retries run out, use “retry the coordinator on this job” if offered. The Skill reads the attempt number. Replaying the same request returns that attempt's result. This covers a regular Git Android feature with classic-v1 that timed out before producing its first contract. Clarifications, discovery and reviews have separate continuation paths.

For an installed CLI, read `coordinator_attempt` from status. Run the second command only with explicit confirmation and `can_resume_coordinator` set to true.

```sh
python3 -I manage.py --state "$STATE" status "$RUN_ID"
python3 -I manage.py --state "$STATE" resume-coordinator "$RUN_ID" --expected-attempt "$ATTEMPT"
```

Each model turn ends after 150 seconds without valid output or 900 seconds overall. Setup has a separate 150-second limit. Heartbeats, whitespace and reconnect notices leave the idle timer unchanged. An explicit `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS` keeps the legacy fixed limit. Resume never authorizes write-back.

If a resumed automatic job has multiple implementation modules, Polyflow checks the selected sources, acceptance evidence and first step. A verified plan goes to the developer on the same job. The resulting `development_draft` has no tests, final approval or write-back yet. Ambiguous requirements pause for clarification. Changes to the pinned records or baseline stop the handoff.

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
- **Project support.** Built-in adapters handle dependency-free Python projects using `unittest` and Node.js projects using `node:test`, with existing tests. Single-package TypeScript requires macOS, Node.js, npm, `sandbox-exec`, existing Vitest tests, and one identifiable `vitest run` script and configuration. Locked packages need integrity hashes from the official npm registry. Tests run without external network access. [TypeScript example and full conditions](#try-the-typescript-shipping-example) The Android adapter handles statically discoverable Kotlin, Java, and layout XML and runs Gradle unit tests. It needs a JDK, Android SDK, matching Gradle distribution, and offline dependencies. Version 0.1.4 also verifies composite-build discovery, registered locked dependencies, and same-job rework for one directly changed module. [Ordinary Android rework scope](#rework-an-ordinary-android-job-after-review) For a standard single-module Go project, add `--adapter "$PWD/adapters/go_standard.py"` at initialization.

Version 0.2.2 uses a fixed 150-second deadline for Codex roles. The local candidate uses [idle and total limits](#resume-an-initial-requirements-timeout). Set `POLYFLOW_CODEX_TURN_TIMEOUT_SECONDS` to an integer from 1 to 900 in the environment that starts Polyflow if you need a fixed deadline. The custom time budget starts after role isolation checks, when the model turn begins.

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
