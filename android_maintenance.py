"""Reproduce an Android regression, pause, then evaluate a repair on the same ticket."""
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
import re
import tempfile

from common import (DEV, FILES, HERE, STR, WorkflowError, array, base_of, blobs, canonical, git,
                    obj, read, safe_path, save, sha, text_files, utc_now)
from coordinator_strategy import configured_strategy, prepare_contract
from policy import enforce, load_policy
from provider_common import ModelCallError
from review_context import review_with_sources
from rooms import Rooms
from semantics import public_index
from workflow import DEV_GUIDE, REVIEW_GUIDE, check_review, checkpoint_diff, review_schema, sources_for

PROFILE = "android-maintenance"
DEVICE_TESTS = obj({"files": FILES, "cases": array(obj({"class_name": STR, "method_name": STR,
                                                         "acceptance_ids": array(STR)}))})
JVM_CLASS = re.compile(r"(?:[A-Za-z_]\w*\.)+[A-Za-z_]\w*", re.ASCII)
JVM_METHOD = re.compile(r"[A-Za-z_]\w*", re.ASCII)
PUBLIC_FILES = ("contract.json", "project.json", "sources.json", "standards.json", "public-symbols.json")
TEST_GUIDE = """在原始 Android 组件上写可重复运行的 AndroidJUnit4 设备回归，不修改产品或构建脚本。
仅在 test_root 下新增独立 Kotlin/Java 测试文件。每条 cases 给出可选择执行的 class_name、method_name 和
验收项 acceptance_ids。方法用普通 ASCII JVM 名称。所有 test 验收项至少覆盖一次。
用真实组件、已有公开入口和确定的输入断言需求原文规定的行为。设备环境或依赖错误不算复现。
可以原样使用 AndroidX Test、JUnit4；Compose 模块可用 createComposeRule。覆盖本次问题和相关正常边界。
在同一作业中，这些测试将原样用于基线与修复版。Gradle 和模拟器由执行器操作，本岗位只交付测试内容。"""


def validate_scope(value):
    if not isinstance(value, dict) or set(value) - {"module", "source_paths", "context_paths"}:
        raise WorkflowError("Android 维护范围需要 source_paths，可选 module 和 context_paths。")
    module = value.get("module")
    if module is not None and (not isinstance(module, str) or not re.fullmatch(r"(?::[\w.-]+)+", module)
                               or any(p in {".", ".."} for p in module.split(":"))):
        raise WorkflowError("请使用 Gradle 模块路径。")
    for key in ("source_paths", "context_paths"):
        paths = value.get(key, [])
        if (not isinstance(paths, list) or len(paths) > 24 or (key == "source_paths" and not paths)
                or any(not isinstance(p, str) for p in paths) or len(set(paths)) != len(paths)):
            raise WorkflowError("请为维护单指定有限且不重复的项目源码路径。")
        for path in paths:
            safe_path(path)
            if PurePosixPath(path).suffix.lower() not in {".kt", ".java", ".xml"} or "/src/" not in "/"+path:
                raise WorkflowError("维护岗位仅可读取 Android 源码及资源。")
    return {"source_paths": value["source_paths"], "context_paths": value.get("context_paths", []),
            **({"module": module} if module is not None else {})}


@contextmanager
def checkout(repo, base):
    with tempfile.TemporaryDirectory(prefix="polyflow-android-job-") as tmp:
        tree = Path(tmp).resolve() / "source"
        git(repo, "clone", "--quiet", "--shared", "--no-checkout", "--template=", "--", str(repo), str(tree))
        git(tree, "checkout", "--quiet", "--detach", base)
        yield tree


def write_files(tree, files):
    for name, body in files.items():
        path = tree / safe_path(name)
        if path.resolve() != path or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise WorkflowError("交付文件路径不是独立的普通项目文件。")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


def plain_files(delivery):
    changes = {}
    for row in delivery["files"]:
        name, body = safe_path(row["path"]), row["content"]
        if name in changes or not body.strip():
            raise WorkflowError("交付中有重复或空文件。")
        changes[name] = body
    if not changes or len(changes) > 24 or len(canonical(changes)) > 240000:
        raise WorkflowError("交付为空或超过本次源码容量。")
    return changes


def test_plan(delivery, target, contract, repo, base):
    tests = plain_files(delivery)
    test_root = PurePosixPath(target["directory"]) / "src/androidTest"
    for name in tests:
        path = PurePosixPath(name)
        if (not path.is_relative_to(test_root) or path.suffix not in {".java", ".kt"}
                or git(repo, "ls-tree", "-r", base, "--", name).stdout):
            raise WorkflowError("复现测试须为目标模块 androidTest 下的独立新文件。")
    ids = {x["id"] for x in contract["acceptance"] if x["verification"] == "test"}
    coverage = {}
    for row in delivery["cases"]:
        cls, method, refs = row["class_name"], row["method_name"], row["acceptance_ids"]
        case = cls + "#" + method
        if (not JVM_CLASS.fullmatch(cls) or not JVM_METHOD.fullmatch(method) or case in coverage
                or not refs or not set(refs) <= ids or len(set(refs)) != len(refs)):
            raise WorkflowError("设备用例名或验收编号无效。")
        package, simple = cls.rsplit(".", 1)
        if not any(PurePosixPath(n).stem == simple and re.search(r"(?m)^\s*package\s+" + re.escape(package) + r"\s*(?:;|$)", src)
                   for n, src in tests.items()):
            raise WorkflowError("设备用例必须属于本单新增的测试类。")
        coverage[case] = refs
    if not coverage or len(coverage) > 60 or set().union(*(set(v) for v in coverage.values())) != ids:
        raise WorkflowError("设备用例未覆盖本单全部可测试验收项。")
    return tests, coverage


def tracked_standards(repo, base, paths, config):
    names = {str(parent / file) for p in paths for parent in PurePosixPath(p).parents
             for file in ("AGENTS.md", "QUALITY.md", "CONTRIBUTING.md", "STANDARDS.md")}
    tracked = git(repo, "ls-tree", "-r", "--name-only", base, "--", *sorted(names)).stdout.decode().splitlines()
    terms = Path(config.get("standards", HERE/"standards.md")).read_text(encoding="utf-8")
    if len(terms.encode()) > 48000:
        raise WorkflowError("团队标准超过投递容量。")
    return {"user": terms, "project": text_files(blobs(repo, base, tracked), tracked), "machine_rules": load_policy(config)}


def scoped_sources(repo, base, scope):
    paths = sorted(set(scope["source_paths"] + scope["context_paths"]))
    return text_files(blobs(repo, base, paths), paths)


def validate_target(scope, target):
    main = PurePosixPath(target["directory"]) / "src/main"
    for name in scope["source_paths"]:
        path = PurePosixPath(name)
        if not path.is_relative_to(main) or (path.suffix == ".xml" and not path.is_relative_to(main / "res")):
            raise WorkflowError("可改文件须为同一模块 src/main 的产品代码或资源。")


def diagnostics(result, folder):
    # Feed a bounded subset of compiler diagnostics to the role, not the build environment or entire log.
    lines = [str(result.get("summary") or result.get("reason") or result.get("status", "error"))]
    log = folder/"gradle.log"
    if log.is_file() and log.resolve() == log:
        with log.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                match = re.search(r"(?:^e: .*[/\\]|^.*[/\\])([\w.-]+\.(?:kt|java):[0-9:, ()]+.*)", line)
                if match and not re.search(r"(?i)token|password|credential|secret|bearer|api[_.-]?key|https?://", match[1]):
                    lines.append(match[1].strip()[:320])
                    if len(lines) >= 9:
                        break
    failed = result.get("cases", {})
    if isinstance(failed, dict):
        lines.extend(str(case)+": "+str(row.get("detail",""))[:300] for case, row in failed.items()
                     if row.get("status") != "passed")
    return (" ".join(lines)[:2200] + " [" + folder.parent.name + "/" + folder.name + "]")


def assert_outcomes(result, cases, *, baseline, folder=None):
    observed = result.get("cases", {})
    if result.get("status") not in {"passed", "tests_failed"} or set(observed) != set(cases):
        raise WorkflowError("设备未完整执行指定用例：" + (diagnostics(result, folder) if folder else str(result.get("summary") or result.get("status"))))
    failures = {case: row for case, row in observed.items() if row.get("status") != "passed"}
    if baseline:
        if (not failures or result["status"] != "tests_failed"
                or any(row.get("status") != "failed" or row.get("assertion") is not True for row in failures.values())):
            raise WorkflowError("基线须由指定业务用例真实断言失败才能暂停派发。")
    elif failures or result["status"] != "passed":
        raise WorkflowError("候选设备用例未全部通过：" + str(failures)[:1600])
    return failures


def device_environment(result):
    fields = ("module", "variant", "api", "fixture_sha256", "gradle_distribution")
    if not all(result.get(key) for key in fields):
        raise WorkflowError("设备证据缺少模块、API、测试配置或 Gradle 版本。")
    return {key: result[key] for key in fields}


def same_version(tree, commit):
    if base_of(tree) != commit or git(tree, "status", "--porcelain", "--untracked-files=all").stdout:
        raise WorkflowError("候选提交或工作树在验证过程中发生了变化。")


def artifact_digest(path):
    return sha(path.read_bytes())


def run_artifacts(result, folder):
    """Only an executor-declared regular file directly in its own output directory is evidence."""
    files = result.get("artifacts", {})
    if not isinstance(files, dict) or (result.get("status") in {"passed", "tests_failed"} and not files):
        raise WorkflowError("执行器缺少原始测试证据清单。")
    for name, digest in files.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*",name):
            raise WorkflowError("执行器返回无效证据文件名。")
        path = folder/name
        if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1 or artifact_digest(path) != digest:
            raise WorkflowError("设备或 Gradle 原始报告与登记摘要不符。")
    return files


def maintenance_manifest(root, attempts):
    # This list describes files created by the controller and declared by the runner.
    # Files added to the job independently remain unknown to archive's inventory.
    owned = [root/n for n in ("base.json", "checkpoint.json", "feedback.json")]
    for number in range(1, attempts + 1):
        attempt = root/f"attempt-{number:03d}"
        owned.extend(attempt/n for n in ("result.json", "tester.json", "developer.json", "review.json", "review-context.json", "evidence.json"))
        for kind in ("baseline", "regression", "device"):
            receipt = attempt/(kind+".json")
            if receipt.is_file() and receipt.resolve() == receipt:
                owned.append(receipt)
                owned.extend(attempt/kind/n for n in run_artifacts(read(receipt), attempt/kind))
    owned.append(root/f"attempt-{attempts:03d}"/"candidate.bundle")
    result = {}
    for path in owned:
        if path.exists():
            if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
                raise WorkflowError("维护交付包含异常的证据路径。")
            result[path.relative_to(root).as_posix()] = artifact_digest(path)
    return result


def validate_delivery(out, report):
    """Recheck the actual tested receipt, review binding and owned evidence before writeback or archive."""
    contract = read(out/"contract.json")
    evidence = read(out/"evidence.json")
    review = read(out/"review.json")
    commit = report.get("candidate_commit")
    change = sha(canonical({"base_commit":report["base_commit"], "patch_sha256":artifact_digest(out/"change.patch")}))
    eid = sha(canonical(evidence))
    if (not isinstance(commit,str) or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}",commit)
            or commit != evidence["candidate_commit"] or evidence["base_commit"] != report["base_commit"]
            or report["change_id"] != change or evidence["change_id"] != change or report["evidence_id"] != eid
            or not check_review(review,contract,change,eid,commit) or evidence["regression"]["status"] != "passed"):
        raise WorkflowError("Android 候选、回归证据与评审批准未绑定同一提交。")
    prior = load_checkpoint(out, report["checkpoint_id"])
    if (evidence["baseline"] != prior["baseline"] or evidence["coverage"] != prior["coverage"]
            or prior["base_commit"] != report["base_commit"] or evidence["checkpoint_id"] != report["checkpoint_id"]):
        raise WorkflowError("测试证据与冻结的原单不符。")
    assert_outcomes(prior["baseline"], prior["coverage"], baseline=True)
    assert_outcomes(evidence["device"], prior["coverage"], baseline=False)
    if device_environment(prior["baseline"]) != device_environment(evidence["device"]):
        raise WorkflowError("基线和候选的设备测试环境不匹配。")
    manifest = read(out/"maintenance-files.json")
    if (report["artifact_sha256"].get("maintenance-files.json") != artifact_digest(out/"maintenance-files.json")
            or manifest != maintenance_manifest(out/PROFILE, report["attempt"])):
        raise WorkflowError("维护工单过程证据或候选版本已改变。")
    return manifest


def freeze(out, **values):
    value = {**values, "materials": {n: artifact_digest(out/n) for n in PUBLIC_FILES}}
    save(out / PROFILE / "checkpoint.json", value)
    return sha(canonical(value))


def load_checkpoint(out, expected):
    path = out / PROFILE / "checkpoint.json"
    if path.resolve() != path:
        raise WorkflowError("工单复现记录路径已变化。")
    record = read(path)
    if (sha(canonical(record)) != expected or set(record["materials"]) != set(PUBLIC_FILES)
            or any((out/n).resolve() != out/n or artifact_digest(out/n) != h for n,h in record["materials"].items())):
        raise WorkflowError("冻结的需求、测试或基线证据已改变。")
    return record


def make_candidate(tree, base, changes):
    write_files(tree, changes)
    git(tree, "add", "--", *changes)
    git(tree, "-c", "user.name=Polyflow", "-c", "user.email=polyflow@localhost", "-c", "commit.gpgSign=false",
        "commit", "--quiet", "-m", "Repair verified Android maintenance case")
    commit = base_of(tree)
    same_version(tree, commit)
    if set(git(tree, "diff", "--name-only", base, commit, "--").stdout.decode().splitlines()) != set(changes):
        raise WorkflowError("候选提交与岗位交付的文件范围不一致。")
    return commit


def previous_feedback(root, role):
    feedback = root/"feedback.json"
    if not feedback.is_file():
        return {}
    previous = read(feedback)
    delivery = root/f"attempt-{previous['attempt']:03d}"/(role+".json")
    own_stages = {"tester":{"tester","baseline_device"}, "developer":{"developer","candidate_device","reviewer","gradle_regression"}}
    if previous.get("stage") not in own_stages[role]:
        return {}
    if delivery.is_file():
        previous["own_previous_delivery"] = read(delivery)
    return previous


def run_android_maintenance(job, request, attempt, checkpoint_id=None, meter=None):
    from adapters.android.device_runner import resolve_target, run_device, run_regression
    config, scope = request["config"], request["android_maintenance"]
    repo = Path(config["workspace"]).resolve(strict=True)
    out = job / "artifacts"
    root = out / PROFILE
    root.mkdir(parents=True, exist_ok=True)
    stage = root / f"attempt-{attempt:03d}"
    stage.mkdir()
    report = {"profile": PROFILE, "run_id": job.name, "attempt": attempt, "status": "running",
              "original_request": request["title"], "workspace_id": sha(str(repo).encode()), "workspace_type": "git",
              "worktree_written_back": False, "developer_started": False}
    rooms = Rooms(repo, config["roles"], config.get("private_root"), meter=meter, scope=f"android-maintenance-{attempt}")
    def progress(phase, **values):
        report.update(phase=phase, **values)
        save(root / "progress.json", report)
    try:
        progress("checking_baseline")
        base = base_of(repo)
        original = root / "base.json"
        if not original.exists():
            save(original, {"base_commit": base})
        if read(original)["base_commit"] != base:
            raise WorkflowError("工作区基线与原工单不符。")
        report["base_commit"] = base
        source_text = scoped_sources(repo, base, scope)
        with checkout(repo, base) as tree:
            if checkpoint_id is None:
                target = resolve_target(tree, scope.get("module"), scope["source_paths"])
                validate_target(scope, target)
                report.update(module=target["module"], variant=target["variant"])
                plan = {"profile": PROFILE, "kind": "android", "base_commit": base, "modules": [target["directory"]],
                        "production_files": scope["source_paths"], "test_files": [], "evidence": list(source_text)}
                standards = tracked_standards(repo, base, source_text, config)
                docs = sources_for(config, request["title"], request["files"])
                if not docs or len(canonical(docs)) > 190000:
                    raise WorkflowError("需求资料为空或超过单次输入容量。")
                symbols = public_index(repo, base, plan)
                progress("coordinator")
                contract = prepare_contract(rooms, docs, standards, plan, symbols, strategy=configured_strategy(config))
                for name, value in zip(PUBLIC_FILES, (contract, plan, docs, standards, symbols)):
                    save(out/name, value)
                report.update(summary=contract["summary"], acceptance=contract["acceptance"])
                if contract["questions"]:
                    report.update(status="needs_clarification", questions=contract["questions"], next_step="请先澄清需求并重新派单。")
                else:
                    progress("tester")
                    feedback = previous_feedback(root, "tester")
                    if feedback:
                        rooms.rework_reason = "test_rework"
                    response = rooms.call("tester", {"contract": contract, "requirements": docs, "standards": standards,
                        "baseline_sources": source_text, "target": target, "test_root": str(PurePosixPath(target["directory"])/"src/androidTest"),
                        "role_contract": TEST_GUIDE, "previous_attempt": feedback}, DEVICE_TESTS)
                    tests, coverage = test_plan(response, target, contract, repo, base)
                    enforce(standards["machine_rules"], tests)
                    save(stage/"tester.json", response)
                    write_files(tree, tests)
                    progress("baseline_device")
                    red = run_device(tree, target, list(coverage), stage/"baseline")
                    save(stage/"baseline.json", red)
                    run_artifacts(red, stage/"baseline")
                    failures = assert_outcomes(red, coverage, baseline=True, folder=stage/"baseline")
                    device_environment(red)
                    report.update(checkpoint_id=freeze(out, base_commit=base, target=target, tests=tests,
                                          coverage=coverage, baseline=red, attempt=attempt, created_at=utc_now()),
                                  status="paused_before_development", failed_tests=failures,
                                  next_step="调用 resume_android_repair 在原单派发开发者，复跑冻结的失败用例和模块回归。")
            else:
                prior = load_checkpoint(out, checkpoint_id)
                if prior["base_commit"] != base:
                    raise WorkflowError("复现证据与原工单基线不符。")
                run_artifacts(prior["baseline"], root/f"attempt-{prior['attempt']:03d}"/"baseline")
                target, tests, coverage = prior["target"], prior["tests"], prior["coverage"]
                contract, standards = read(out/"contract.json"), read(out/"standards.json")
                report.update(checkpoint_id=checkpoint_id, module=target["module"], variant=target["variant"],
                              summary=contract["summary"], acceptance=contract["acceptance"],
                              failed_tests=assert_outcomes(prior["baseline"],coverage,baseline=True))
                previous = previous_feedback(root, "developer")
                if previous:
                    rooms.rework_reason = "review_rework" if previous["stage"] == "reviewer" else "implementation_rework"
                progress("developer", developer_started=True)
                response = rooms.call("developer", {"contract": contract, "standards": standards, "source": source_text,
                    "allowed_paths": scope["source_paths"], "baseline_failures": report["failed_tests"], "feedback": previous,
                    "role_contract": DEV_GUIDE}, DEV)
                save(stage/"developer.json",response)
                changes = {n:v for n,v in plain_files(response).items() if v != source_text.get(n)}
                if not changes or not set(changes) <= set(scope["source_paths"]):
                    raise WorkflowError("开发岗位须在获准的原始生产文件范围内交付实际修改。")
                enforce(standards["machine_rules"], [*changes, *tests])
                commit = make_candidate(tree, base, {**changes, **tests})
                patch = checkpoint_diff(tree, base, commit).encode()
                patch_hash = sha(patch)
                change_id = sha(canonical({"base_commit": base, "patch_sha256": patch_hash}))
                progress("gradle_regression", candidate_commit=commit)
                unit = run_regression(tree, target, stage/"regression")
                save(stage/"regression.json", unit)
                run_artifacts(unit,stage/"regression")
                same_version(tree, commit)
                if unit.get("status") != "passed":
                    raise WorkflowError("模块 Gradle 回归未通过：" + diagnostics(unit,stage/"regression"))
                progress("candidate_device")
                green = run_device(tree, target, list(coverage), stage/"device")
                save(stage/"device.json", green)
                same_version(tree, commit)
                run_artifacts(green,stage/"device")
                assert_outcomes(green, coverage, baseline=False, folder=stage/"device")
                if device_environment(green) != device_environment(prior["baseline"]):
                    raise WorkflowError("设备 API、Gradle 版本或测试配置与原始复现不匹配，请恢复原环境。")
                evidence = {"base_commit": base, "candidate_commit": commit, "tree": git(tree,"rev-parse",commit+"^{tree}").stdout.decode().strip(),
                            "patch_sha256": patch_hash, "change_id": change_id, "checkpoint_id": checkpoint_id,
                            "baseline": prior["baseline"], "device": green,
                            "regression": {**{k:unit[k] for k in ("status","count","executed","failures","skipped","tasks","gradle_exit") if k in unit},
                                           "receipt_sha256":artifact_digest(stage/"regression.json")}, "coverage": coverage}
                evidence_id = sha(canonical(evidence))
                save(stage/"evidence.json", evidence)
                progress("reviewer")
                review_docs = {"contract": contract, "standards": standards, "requirement_sources": read(out/"sources.json"),
                               "parent_commit": base, "commit": commit, "change_id": change_id, "evidence_id": evidence_id,
                               "gradle_evidence": evidence, "diff": patch.decode(), "role_contract": REVIEW_GUIDE}
                review = review_with_sources(rooms, review_docs, review_schema(contract, change_id, evidence_id, commit),
                                      repo=tree, base=base, patch=patch, production_paths=list(source_text),
                                      audit_path=stage/"review-context.json")
                save(stage/"review.json", review)
                same_version(tree, commit)
                if not check_review(review, contract, change_id, evidence_id, commit):
                    raise WorkflowError("终审退回：" + review["reason"][:1600])
                # A delta bundle keeps the exact reviewed commit after the temporary checkout is reclaimed.
                git(tree, "bundle", "create", str(stage/"candidate.bundle"), "HEAD", "^"+base)
                (out/"change.patch").write_bytes(patch)
                for name in ("evidence.json", "review.json", "review-context.json"):
                    (out/name).write_bytes((stage/name).read_bytes())
                report.update(status="passed", phase="awaiting_apply_confirmation", evidence_passed=True, review_passed=True,
                              patch_sha256=patch_hash, change_id=change_id, evidence_id=evidence_id,
                              changed_sources=sorted(changes), changed_tests=sorted(tests),
                              postimages={n:sha(v.encode()) for n,v in {**changes, **tests}.items()},
                              next_step="已按候选提交验收，等待用户确认写回。", bundle=str(stage/"candidate.bundle"))
    except (ModelCallError, OSError, ValueError) as exc:
        reason = exc.public_message if isinstance(exc,ModelCallError) else str(exc)[:2000]
        report.update(status="blocked", failed_stage=report.get("phase"), reason=reason,
                      next_step="排查失败原因后，按原工单和返回的 attempt 重试。")
        if checkpoint_id is not None:
            report["checkpoint_id"] = checkpoint_id
        save(root/"feedback.json", {"stage":report.get("phase"), "attempt":attempt, "reason":reason})
    report["model_calls"] = rooms.calls
    save(stage/"result.json", report)
    if report["status"] == "passed":
        manifest = maintenance_manifest(root, attempt)
        save(out/"maintenance-files.json", manifest)
        names = (*PUBLIC_FILES, "change.patch", "review-context.json", "review.json", "evidence.json", "maintenance-files.json")
        report["artifact_sha256"] = {n:artifact_digest(out/n) for n in names}
        save(out/"report.json", report)
    save(root/"progress.json", report)
    return report
