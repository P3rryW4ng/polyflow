"""Build the local Finder launcher from the public source checkout."""

import argparse
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile


MACOS = Path(__file__).resolve().parent
PROJECT = MACOS.parent

# All entries are relative to this checkout. Never walk the user's configured
# project, state directory, real role notes, or files added beside the examples.
KIT_FILES = """
AGENTS.md standards.md sample-policy.json
lifecycle.py delivery.py decision_review.py role_strategies.py role_notes.py orchestration.py
manage.py server.py common.py workflow.py coordinator_resume.py coordinator_strategy.py review_context.py subtask_flow.py dual_subtasks.py dual_recovery.py graph_plan.py task_graph.py workspace.py rooms.py model_recovery.py providers.py
provider_claude.py provider_codex.py provider_common.py apply_change.py writeback_target.py archive_job.py revision_archive.py managed_worktrees.py job_usage.py job_progress.py job_handoff.py chat_session.py
project.py typescript_vitest.py typescript_trace.py policy.py semantics.py intake.py extensions.py go_symbols.go
examples/task-graph/vitest_forward.cjs examples/task-graph/vitest_domain.cjs
compatibility.py preflight_probe.py
impact_preview.py impact_suite.py impact_execution.py impact_writeback.py copy_regression.py copy_repair.py copy_typecheck.py copy_business.py business_diagnosis.py typescript_history.py examples/task-graph/vitest_inventory.cjs examples/task-graph/vitest_routes.cjs
android_bridge.py android_scope.py android_discovery_checkpoint.py android_draft_pin.py android_test_route.py android_native_draft.py android_slice.py android_kotlin_runner.py
android_batch.py android_batch_pin.py android_batch_plan.py android_batch_regression.py
android_entry.py android_entry_pin.py android_entry_types.py android_entry_runner.py android_entry_probe.py android_entry_discovery.py
android_maintenance.py android_review_repair.py adapters/go_standard.py
adapters/android/android_discovery.py adapters/android/android_engine.py adapters/android/android_context.py
adapters/android/gradle_runner.py adapters/android/device_runner.py adapters/android/instrumentation.init.gradle
adapters/android/android_repair_phase.py adapters/android/gradle_model.py adapters/android/gradle_project.py adapters/android/project_model.init.gradle
private-roles/coordinator.md private-roles/developer.md private-roles/tester.md
private-roles/reviewer.md
sample-inputs/01-配送提示.md sample-inputs/02-边界验收.xlsx sample-inputs/03-界面显示.pdf
sample-project/PUBLIC-API.md sample-project/pyproject.toml
sample-project/src/dispatch/__init__.py sample-project/src/dispatch/labels.py
sample-project/tests/test_labels.py
examples/markdown-sections/B.md
examples/markdown-sections/resume-project/home.py examples/markdown-sections/resume-project/tests/test_home.py
examples/typescript-shipping/README.md examples/typescript-shipping/QUALITY.md
examples/typescript-shipping/package.json examples/typescript-shipping/package-lock.json
examples/typescript-shipping/tsconfig.json examples/typescript-shipping/vitest.unit.config.ts
examples/typescript-shipping/src/delivery/label.ts examples/typescript-shipping/src/logistics/tracking.ts
examples/typescript-shipping/src/orders/list.ts examples/typescript-shipping/src/orders/detail.ts
examples/typescript-shipping/spec/orders.spec.ts examples/typescript-shipping/spec/logistics.spec.ts
examples/typescript-shipping/spec/delivery-validation.spec.ts
examples/task-graph/gallery/package-lock.json
examples/task-graph/gallery/tsconfig.json
examples/task-graph/gallery/vitest.config.ts
examples/task-graph/gallery-layers/package.json
examples/task-graph/gallery-layers/tsconfig.copy.json
examples/task-graph/gallery-layers/lib/page.ts
examples/task-graph/gallery-layers/lib/refund.ts
examples/task-graph/gallery-layers/lib/repository.ts
examples/task-graph/gallery-layers/lib/service.ts
examples/task-graph/gallery-layers/lib/view-model.ts
examples/task-graph/gallery-layers/specs/page.spec.ts
examples/task-graph/gallery-layers/specs/refund.spec.ts
examples/task-graph/gallery-layers/specs/repository.spec.ts
examples/task-graph/gallery-layers/specs/service.spec.ts
examples/task-graph/gallery-layers/specs/view-model.spec.ts
""".split()


def copy_source(source, destination):
    if source.resolve(strict=True) != source or not source.is_file():
        raise ValueError(f"需要普通的源码文件：{source.name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def build(output):
    if sys.platform != "darwin":
        raise ValueError("Finder 启动器需要在 macOS 上构建。")
    output = output.expanduser().absolute()
    if output.suffix != ".app" or output.exists() or output.is_symlink():
        raise ValueError("请指定一个尚未使用的 .app 输出路径。")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        app = Path(tmp) / "Polyflow.app"
        subprocess.run(["/usr/bin/osacompile", "-o", app, MACOS / "launcher.applescript"], check=True)
        resources = app / "Contents" / "Resources"
        for relative in KIT_FILES:
            copy_source(PROJECT / relative, resources / "Polyflow" / relative)
        for name in ("launch-polyflow", "launcher_setup.py"):
            copy_source(MACOS / name, resources / name)
        (resources / "launch-polyflow").chmod(0o755)

        info = app / "Contents" / "Info.plist"
        with info.open("rb") as stream:
            metadata = plistlib.load(stream)
        metadata.update(CFBundleIdentifier="local.polyflow.launcher", CFBundleDisplayName="Polyflow")
        with info.open("wb") as stream:
            plistlib.dump(metadata, stream)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", app], check=True)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", app], check=True)
        app.rename(output)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=PROJECT / "dist" / "Polyflow.app")
    try:
        print(build(parser.parse_args().output))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"构建未完成。{error}")
