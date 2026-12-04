"""Run the first six coordinator results for a frozen Android project and three requirement sources."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import shutil
import sys
import threading

EXAMPLE = Path(__file__).resolve().parent
ROOT = EXAMPLE.parents[1]
sys.path.insert(0, str(ROOT))
from common import ROLES, base_of, blobs, canonical, git, read, save, sha, text_files
from policy import load_policy
from project import inspect_project
from rooms import Rooms
from semantics import public_index
from workflow import prepare_contract, sources_for

MODEL = "gpt-6.2-astra"
STRATEGIES = ("classic-v1", "extract-check-v1")
CASES = ("brief", "complete", "conflict")
PRINT_LOCK = threading.Lock()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(value):
    return sha(canonical(value))


def role_hash():
    return sha((ROOT / "private-roles/coordinator.md").read_text().strip().encode())


def prepare(root):
    require(not root.is_relative_to(ROOT), "请选择 Polyflow 仓库外的空目录。")
    root.mkdir(parents=True, exist_ok=False)
    repo = root / "project"
    shutil.copytree(EXAMPLE.parent / "favorites/project", repo,
                    ignore=shutil.ignore_patterns(".git", "build", ".gradle", ".idea", ".kotlin", "local.properties", ".DS_Store"))
    git(repo, "init", "-q", "--template=", "-b", "main")
    git(repo, "add", ".")
    git(repo, "apply", "--index", "-", data=(EXAMPLE / "baseline.patch").read_bytes())
    git(repo, "-c", "user.name=Polyflow Demo", "-c", "user.email=demo@example.invalid",
        "commit", "-qm", "三栏首页与尚未接入的收藏列表")
    base = base_of(repo)
    plan = inspect_project(repo, base)
    require(plan["profile"] == "android" and plan["public_files"] == ["QUALITY.md"], "示例业务基线已改变。")
    symbols = public_index(repo, base, plan)
    rules = blobs(repo, base, plan["public_files"])
    standards = {"user": (ROOT / "standards.md").read_text(), "project": text_files(rules, rules),
                 "machine_rules": load_policy({})}
    save(root / "project-info.json", plan)
    save(root / "public-symbols.json", symbols)
    save(root / "standards.json", standards)
    shutil.copyfile(EXAMPLE / "rubric.json", root / "rubric.json")
    cases = read(EXAMPLE / "cases.json")
    require(tuple(cases) == CASES, "题目名称不匹配。")
    hashes = {}
    for case, spec in cases.items():
        directory = root / "cases" / case
        documents = directory / "attachments"
        documents.mkdir(parents=True)
        for name, content in spec["attachments"].items():
            (documents / name).write_text(content)
        docs = sources_for({"workspace": str(repo), "input_root": str(documents)}, spec["title"], list(spec["attachments"]))
        save(directory / "sources.json", docs)
        hashes[case] = digest(docs)
    manifest = dict(base=base, tree=git(repo, "rev-parse", "HEAD^{tree}").stdout.decode().strip(),
                    model=MODEL, strategies=list(STRATEGIES), project_sha256=digest(plan), symbols_sha256=digest(symbols),
                    standards_sha256=digest(standards), role_note_sha256=role_hash(), sources_sha256=hashes,
                    rubric_file_sha256=sha((root / "rubric.json").read_bytes()))
    save(root / "manifest.json", manifest)
    print("已冻结基线、三份题面和独立核对标准", base, flush=True)


def materials(root):
    repo = root / "project"
    manifest = read(root / "manifest.json")
    plan = read(root / "project-info.json")
    symbols = read(root / "public-symbols.json")
    rules = read(root / "standards.json")
    require(base_of(repo) == manifest["base"] and git(repo, "rev-parse", "HEAD^{tree}").stdout.decode().strip() == manifest["tree"]
            and manifest["model"] == MODEL and manifest["strategies"] == list(STRATEGIES)
            and digest(plan) == manifest["project_sha256"] and digest(symbols) == manifest["symbols_sha256"]
            and digest(rules) == manifest["standards_sha256"] and sha((root / "rubric.json").read_bytes()) == manifest["rubric_file_sha256"],
            "冻结的工程、需求标准或模型不匹配。")
    docs = {case: read(root / "cases" / case / "sources.json") for case in CASES}
    require({k: digest(v) for k, v in docs.items()} == manifest["sources_sha256"], "需求输入已改变。")
    return manifest, rules, plan, symbols, docs


class RecordingRooms(Rooms):
    """Persist public calls before the coordinator validates or normalizes its return."""

    def __init__(self, repo, directory):
        super().__init__(repo, {role: {"backend": "codex", "model": MODEL} for role in ROLES})
        self.directory = directory

    def call(self, role, docs, schema):
        require(role == "coordinator", "此实验只发协调岗位。")
        index = len(self.calls)
        save(self.directory / f"input-{index}.json", docs)
        result = super().call(role, docs, schema)
        save(self.directory / f"output-{index}.json", result)
        save(self.directory / "receipts.json", self.calls)
        return result


def dispatch(root, case, strategy, frozen):
    manifest, rules, plan, symbols, docs = frozen
    folder = root / "cases" / case / strategy
    folder.mkdir(exist_ok=False)
    rooms = RecordingRooms(root / "project", folder)
    require(sha(rooms.read_note("coordinator", "coordinator")["text"].encode()) == manifest["role_note_sha256"],
            "协调岗位说明已改变。")
    trace = {}
    try:
        contract = prepare_contract(rooms, docs[case], rules, plan, symbols, strategy=strategy, trace=trace)
        save(folder / "contract.json", contract)
    finally:
        save(folder / "trace.json", trace)
        save(folder / "receipts.json", rooms.calls)
    with PRINT_LOCK:
        print(case, strategy, len(contract["acceptance"]), "条验收，", len(contract["questions"]), "个问题", flush=True)


def run_all(root):
    frozen = materials(root)
    with (root / "dispatch-started").open("x") as marker:
        marker.write(digest(frozen[0]) + "\n")
    with ThreadPoolExecutor(max_workers=6) as pool:
        calls = [pool.submit(dispatch, root, case, strategy, frozen) for case in CASES for strategy in STRATEGIES]
        failures = []
        for call in as_completed(calls):
            try:
                call.result()
            except Exception as exc:
                failures.append(str(exc))
        require(not failures, "有首轮没有完成，已保留各组原记录。" + " / ".join(failures))


class ReplayRooms:
    """Feed the observed replies through the production prompts and validation without a provider."""

    def __init__(self, folder, receipts):
        self.folder = folder
        self.receipts = receipts
        self.calls = []

    def call(self, role, docs, schema):
        from providers import check_shape
        index = len(self.calls)
        require(role == "coordinator" and index < len(self.receipts), "回放出现未记录的模型请求。")
        require(docs == read(self.folder / f"input-{index}.json"), "实际阶段材料或岗位指令与生产策略不同。")
        result = read(self.folder / f"output-{index}.json")
        require(check_shape(schema, result), "原始响应与本阶段实际输出格式不同。")
        self.calls.append(self.receipts[index])
        return result


def verified_results(root):
    from coordinator_strategy import describe_strategy
    from workflow import validate_contract
    from semantics import validate_bindings

    manifest, standards, plan, symbols, docs = materials(root)
    require((root / "dispatch-started").read_text().strip() == digest(manifest), "派单标记与冻结材料不符。")
    public = {"model": MODEL, "base": manifest["base"], "tree": manifest["tree"],
              "shared": {key: manifest[key] for key in ("standards_sha256", "role_note_sha256", "symbols_sha256",
                                                         "project_sha256", "rubric_file_sha256")},
              "sources_sha256": manifest["sources_sha256"], "cases": {}}
    expected_project = {**{key: plan[key] for key in ("kind", "profile", "modules", "evidence")}, "public_symbols": symbols}
    threads = set()
    for case in CASES:
        public["cases"][case] = {}
        for strategy in STRATEGIES:
            folder = root / "cases" / case / strategy
            trace = read(folder / "trace.json")
            contract = read(folder / "contract.json")
            validate_contract(contract, docs[case])
            validate_bindings(contract["bindings"], symbols, docs[case])
            receipts = read(folder / "receipts.json")
            replay = ReplayRooms(folder, receipts)
            replay_trace = {}
            replay_contract = prepare_contract(replay, docs[case], standards, plan, symbols,
                                               strategy=strategy, trace=replay_trace)
            require(replay.calls == receipts and replay_contract == contract and replay_trace == trace,
                    "阶段的先后、校正、规范化合同或实际回执不能从原始输出重现。")
            spec = describe_strategy(strategy)
            stages = trace["stages"]
            require(trace["strategy"] == strategy and trace["version"] == spec["version"]
                    and trace["contract_sha256"] == digest(contract) and len(receipts) == len(stages)
                    and [s["name"] for s in stages if s["status"] == "accepted"] == spec["stages"],
                    "策略、正式合同或阶段记录不符。")
            calls = []
            extracted = None
            for i, (stage, call) in enumerate(zip(stages, receipts)):
                payload = read(folder / f"input-{i}.json")
                output = read(folder / f"output-{i}.json")
                rec = call["receipt"]
                name = stage["name"]
                fields = {"requirement_sources", "role_contract", "project", "standards"}
                if name == "check_conflicts":
                    fields.add("extracted_requirements")
                    require(extracted is not None and payload["extracted_requirements"] == extracted,
                            "复核阶段没有收到本组已验收的原始摘录。")
                if stage["attempt"] == 2:
                    fields.add("format_feedback")
                    require(i > 0 and stages[i - 1]["name"] == name and stages[i - 1]["status"] == "invalid",
                            "未找到校正轮对应的首个无效输出。")
                require(stage["attempt"] in (1, 2) and stage["status"] in {"accepted", "invalid"}
                        and stage["model_call_index"] == i and stage["input_sha256"] == digest(payload)
                        and stage["output_sha256"] == digest(output) and set(payload) == fields
                        and payload["requirement_sources"] == docs[case] and payload["standards"] == standards
                        and payload["project"] == expected_project, "阶段材料、评测标尺隔离或模型交付指纹不符。")
                require(rec["role"] == call["role"] == "coordinator" and rec["backend"] == call["backend"] == "codex"
                        and rec["model"] == call["requested_model"] == MODEL
                        and rec["model_source"] == "thread/start.model" and rec["environment_access"] is False
                        and rec["reachable_mcp_services"] == 0 and call["foreign_markers"] == 0
                        and rec["input_documents"] == call["inputs"] == sorted(fields | {"private_note"})
                        and rec["turn_id"] == rec["response_id"] and bool(rec["turn_id"])
                        and bool(rec["thread_id"]) and rec["thread_id"] not in threads, "独立模型回执不符。")
                threads.add(rec["thread_id"])
                info = {**stage, "thread_sha256": sha(rec["thread_id"].encode()),
                        "turn_sha256": sha(rec["turn_id"].encode())}
                if name == "extract" or stage["status"] == "invalid":
                    info["output"] = output
                if name == "extract" and stage["status"] == "accepted":
                    extracted = output
                calls.append(info)
            public["cases"][case][strategy] = {"contract": contract, "contract_sha256": digest(contract),
                                               "version": spec["version"], "stages": calls}
    return public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="新实验放在仓库外的全新目录")
    parser.add_argument("--stage", choices=("all", "prepare", "run", "verify"), default="all",
                        help="prepare 冻结基线和标尺，run 运行已准备的六组首单，verify 只读复核")
    args = parser.parse_args()
    root = args.output.expanduser().resolve()
    if args.stage in {"prepare", "all"}:
        prepare(root)
    if args.stage in {"run", "all"}:
        run_all(root)
        save(root / "comparison.json", verified_results(root))
    elif args.stage == "verify":
        require(read(root / "comparison.json") == verified_results(root), "对照报告与原始材料不同。")
        print("已核对全部六组的首次合同、真实回执与逐阶段材料。")


if __name__ == "__main__":
    main()
