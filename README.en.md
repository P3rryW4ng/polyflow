# Polyflow

[中文](README.md) · **English**

Describe a feature in one Codex chat. Polyflow is a local Python scheduler that assigns work to a coordinator, developer, tester and reviewer through Codex or Claude Code. It runs the project's tests and returns the actual diff and review. You decide when to apply the verified patch.

## Install and run

Use macOS, Python 3.11+, Git, Codex, and a signed-in Codex CLI. Install the complete [Skill directory](skills/polyflow) from the tag matching the [release](https://github.com/P3rryW4ng/polyflow/releases). Send `$polyflow on` in an ordinary chat and approve installation when Codex asks. For an upgrade, replace the entire Skill with the matching version, then use the same command in the original chat to update the runtime. [Install and enable the Skill](docs/guide.en.md#enable-polyflow-in-an-ordinary-codex-chat)

**v0.2.3 release candidate** Based on the published v0.2.2, this candidate adds same-job recovery after an initial coordinator timeout, multi-file draft continuation in one Android module, pre-development checks and project-native Gradle unit tests. The Android trial covers a partial wallet configuration and gating patch. Device behavior and full-job integration remain open. [Candidate install, upgrade and verification scope](docs/guide.en.md#verify-a-v023-candidate-install-or-upgrade)

**Automatic document mode** Open a new chat at the gallery project root and send `$polyflow on`. Check the detected project, then attach one or more documents in a single message. Polyflow reports the job ID, tests and review in that chat. It asks for clarification if a business decision is missing. [Automatic mode and limits](docs/guide.en.md#automatic-document-mode)

To try a shipping message change, copy the bundled TypeScript example and run a job with Node.js and npm. [TypeScript example and receipts](docs/guide.en.md#try-the-typescript-shipping-example)

For an impact preview first, use `$polyflow on 只读预览`. The [gallery refund example](docs/guide.en.md#gallery-refund-example) shows how to confirm development, inspect the patch and approve applying it to a separate copy. Use `$polyflow status` to check progress at any time.

The commands below create a project console from `main`. Cloning the source leaves the ordinary chat runtime unchanged. [Feature matrix](docs/roadmap.md) · [Reproduce the checks](docs/refactoring-v0.2.md#从干净检出复测)

```sh
git clone https://github.com/P3rryW4ng/polyflow.git
cd polyflow
python3 manage.py init --workspace "/absolute/path/to/your/project" --state ../polyflow-state
```

In Codex, open and trust the **console** directory printed by the command. Send `$polyflow on` in that chat before submitting development requests. To look up an existing job, send its ID in any chat in the same console.

| Ask in the chat | What you get |
| --- | --- |
| “Identify the project and list the four roles and their models.” | Project type, available checks and role assignments |
| “Add a Favorites tab to the home screen. Show the user's saved titles in source order, with zero rows when empty.” | A job ID, acceptance criteria and any questions that need clarification |
| “Show this job's changes, tests and review.” | The verified revision, actual diff, test results and review findings |
| Send just the job ID in a new chat in the same console | Polyflow returns the accepted candidate’s commit, tests, review, and write-back status. A paused job reports its failing tests and next step. [Look up a job by ID](docs/guide.en.md#look-up-a-job-by-id) |
| “Preview the files this job would change.” | The destination and exact file list. Confirm to apply the approved version to that destination. [Verify write-back on a copy](docs/guide.en.md#verify-write-back-on-a-copy) |

Submit chat messages, Markdown, text, XLSX or PDFs with a text layer. PDF input requires Poppler. To try the sample first or launch from Finder, see the [project guide](docs/guide.en.md) and [macOS launcher](macos/README.md).

## Tokens, elapsed time and speedup

Ask **“How many tokens, calls and seconds did each role use? Show failures and rework.”** Or replace `RUN_ID` with the job ID and run:

```sh
python3 manage.py --state ../polyflow-state usage RUN_ID
```

New jobs record provider-reported tokens, call counts and elapsed time by role, including rework. Partial coverage shows a known subtotal and missing data. Job elapsed time includes builds and tests. The main chat is outside the job counter. An archived job keeps its summary. [Reading the numbers](docs/guide.en.md#reading-job-usage)

In one Favorites tab trial, direct Codex took **87.1 s and 106,002 tokens**. Polyflow's first attempt stopped at requirement validation. After a repair, it passed the same gate in **371.3 s and 168,266 tokens**. Both Polyflow attempts together took **571.7 s and 252,807 tokens**, excluding the interval spent diagnosing and fixing the coordinator. [Role breakdown and reproduction steps](examples/favorites-benchmark/README.md)

## More

[Models, private instructions, subtasks and archival](docs/guide.en.md) · [Coordinator comparison on three short requests](examples/brief-coordinators/README.md) · [A real job from request to archive](examples/favorites-lifecycle/README.md) · [Architecture diagram](docs/architecture.md) · [Roadmap](docs/roadmap.md)
