"""One scoped Android change, from an approved Git baseline to a reviewed patch."""
from copy import deepcopy
from functools import partial
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import subprocess
import tempfile
import uuid


ROLES = ("developer", "tester", "reviewer")
SCOPES = {
    "developer": {"task", "public_context", "production_sources", "owned_roots", "private_note"},
    "tester": {"task", "public_context", "existing_tests", "owned_roots", "gradle_tasks", "private_note"},
    "reviewer": {"task", "public_context", "diff", "gradle_evidence", "change_id", "evidence_id", "private_note"},
}
MODELS = dict(developer="gpt-6.2-sol", tester="gpt-6.2-sol", reviewer="gpt-6.2-astra")
MAX_CONTEXT = 180_000
MAX_PATCH = 240_000
CODE_EXT = {".java", ".kt"}
BLOCKED = {"private", "private-roles", "role-docs", "secrets", "credentials", "local.properties", "key.properties", "build", "out",
           "node_modules", "target"}
IDENT = r"[A-Za-z_$][\w$]*"


class WorkflowError(ValueError):
    """A public diagnostic produced by the workflow itself."""


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def valid_path(value, *, private_note=False):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_/-][A-Za-z0-9_./+-]*", value):
        raise WorkflowError("路径必须是普通的仓库相对路径，当前适配器支持 ASCII 文件名。")
    p = PurePosixPath(value)
    if p.is_absolute() or str(p) != value or not p.parts or any(
        x.startswith(".") or (x.lower() in BLOCKED and not (private_note and x == "role-docs")) for x in p.parts
    ) or p.suffix.lower() in {".keystore", ".jks", ".pem", ".key", ".p12", ".env"}:
        raise WorkflowError("路径不属于可交付的项目文件。")
    return value


def owned(path, roots):
    return any(path.startswith(root + "/") for root in roots)


def allowed_edit(path, roots, role):
    """Check both role ownership and Android source type. Resources are layout-only."""
    valid_path(path)
    for root in roots:
        if not path.startswith(root + "/"):
            continue
        if role == "tester" and re.search(r"(?:^|/)src/test(?:Debug)?/(?:java|kotlin)$", root):
            return PurePosixPath(path).suffix in CODE_EXT
        if role == "developer" and re.search(r"(?:^|/)src/(?:main|debug)/(?:java|kotlin)$", root):
            return PurePosixPath(path).suffix in CODE_EXT
        match = re.search(r"(?:^|/)src/(?:main|debug)/res(?:/(layout(?:-[\w+-]+)?))?$", root)
        if role == "developer" and match:
            remainder = path[len(root) + 1:]
            if match[1]:
                remainder = match[1] + "/" + remainder
            return bool(re.fullmatch(r"layout(?:-[\w+-]+)?/[a-z][a-z0-9_]*\.xml", remainder))
    return False


def paths(config, key, required=True):
    values = config.get(key, [])
    if not isinstance(values, list) or (required and not values) or len(values) > 3500:
        raise WorkflowError("项目配置缺少有效的 " + key)
    return [valid_path(p) for p in values]


def git(repo, *arguments, raw=False, data=None):
    # Never inherit caller-supplied Git index, worktree, diff, hooks or external filters.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_LITERAL_PATHSPECS="1",
               GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1")
    command = ["git", "-c", "core.hooksPath=" + os.devnull, "-c", "core.fsmonitor=false",
               "-C", str(repo), *arguments]
    r = subprocess.run(command, input=data, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=90)
    if r.returncode:
        raise WorkflowError("Git 操作失败：" + arguments[0] + "。请检查仓库基线和输入清单。")
    return r.stdout if raw else r.stdout.decode().strip()


def baseline_commit(repo):
    if Path(git(repo, "rev-parse", "--show-toplevel")).resolve() != repo:
        raise WorkflowError("repository 须指向 Git 仓库根目录。")
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise WorkflowError("已跟踪文件有暂存或未暂存的改动。请指定干净的提交工作区。")
    return git(repo, "rev-parse", "--verify", "HEAD^{commit}")


def snapshot(repo, base, plan):
    prod, test = paths(plan, "production_roots"), paths(plan, "test_roots")
    context, build = paths(plan, "public_files", False), paths(plan, "build_files")
    roots = prod + test
    if any(a.casefold() == b.casefold() or owned(a.casefold(), [b.casefold()])
           for i, a in enumerate(roots) for j, b in enumerate(roots) if i != j):
        raise WorkflowError("各角色源码根目录必须互不嵌套且不重叠。")
    if any(owned(p, roots) or PurePosixPath(p).suffix not in {".md", ".txt"} for p in context):
        raise WorkflowError("测试与开发共享的接口文档须为源目录以外的公开说明文件。")
    files, included, total = {}, [], 0
    approved = set(context + build)
    rows = git(repo, "ls-tree", "-r", "-l", "-z", base, raw=True)
    for row in rows.rstrip(b"\0").split(b"\0") if rows else ():
        info, name = row.split(b"\t", 1)
        path = name.decode()
        if path not in approved and not owned(path, roots):
            continue
        mode, kind, blob, length = info.decode().split()
        if path not in approved and not (allowed_edit(path, prod, "developer") or allowed_edit(path, test, "tester")):
            continue
        if mode not in {"100644", "100755"} or kind != "blob":
            raise WorkflowError("选定快照包含符号链接或子模块，请缩小构建输入范围。")
        valid_path(path)
        size = int(length)
        total += size
        if size > 12_000_000 or total > 96_000_000 or len(included) >= 3500:
            raise WorkflowError("构建快照过大，请缩小模块范围。")
        included.append((path, blob, size, mode == "100755"))
    # Read only approved blobs in a single Git process, even in projects with thousands of files.
    payload = "".join(oid + "\n" for _, oid, _, _ in included).encode("ascii")
    raw = git(repo, "cat-file", "--batch", data=payload, raw=True)
    offset = 0
    for path, oid, size, executable in included:
        header = f"{oid} blob {size}\n".encode("ascii")
        begin = offset + len(header)
        end = begin + size
        if not raw.startswith(header, offset) or raw[end:end+1] != b"\n":
            raise WorkflowError("Git 对象与基线清单不符，请重新核对快照。")
        files[path] = (raw[begin:end], executable)
        offset = end + 1
    if not approved.issubset(files):
        raise WorkflowError("选定的公共合同或构建文件未跟踪，或未精确指向单个文件。")
    if not any(allowed_edit(p, prod, "developer") for p in files):
        raise WorkflowError("选定的生产目录没有已跟踪的 Java/Kotlin 源码或布局 XML。")
    check_aliases(files)
    return files, prod, test, context


def check_aliases(names):
    spellings = {}
    for path in names:
        for entry in (PurePosixPath(path), *PurePosixPath(path).parents):
            original = str(entry)
            if spellings.setdefault(original.casefold(), original) != original:
                raise WorkflowError("文件或目录存在大小写别名。")


def texts(files, selected):
    result = {p: files[p][0].decode("utf-8") for p in selected}
    if len(canonical(result)) > MAX_CONTEXT:
        raise WorkflowError("模型输入过大，请指定更小的源码目录或公共接口说明。")
    return result


def load_private(config_dir, repo, config):
    if "private_documents" in config:
        manifest = config["private_documents"]
    else:
        config_dir = Path(__file__).resolve().parent
        defaults = {"developer": "implementation.md", "tester": "testing.md", "reviewer": "review.md"}
        manifest = {role: [f"role-docs/{role}/{name}"] for role, name in defaults.items()
                    if (config_dir / "role-docs" / role / name).is_file()}
    if not isinstance(manifest, dict) or set(manifest) - set(ROLES):
        raise WorkflowError("私有资料清单包含未知角色。")
    by_role, seen_files, seen_bodies = {}, set(), set()
    for role in ROLES:
        notes = manifest.get(role, [])
        contents, size = {}, 0
        if not isinstance(notes, list) or len(notes) > 4:
            raise WorkflowError("每种角色最多配置四份私有文档。")
        for name in notes:
            name = valid_path(name, private_note=True)
            relative = Path(name)
            if relative.parts[:2] != ("role-docs", role) or relative.suffix not in {".md", ".txt"}:
                raise WorkflowError("私有文档须位于对应角色的 role-docs 目录。")
            f = config_dir / relative
            if f.resolve(strict=True) != f or f.is_relative_to(repo) or not f.is_file():
                raise WorkflowError("私有文档必须在业务仓库以外，且不允许符号链接。")
            info = f.stat()
            identity = (info.st_dev, info.st_ino)
            size += info.st_size
            if identity in seen_files or info.st_nlink != 1 or info.st_size > 16_384 or size > 32_768:
                raise WorkflowError("私有文档重复、有硬链接或超过容量限制。")
            content = f.read_text(encoding="utf-8").strip()
            if len(content) < 16 or content in seen_bodies:
                raise WorkflowError("不同私有文档须有独立且可识别的正文。")
            seen_files.add(identity)
            seen_bodies.add(content)
            contents[relative.relative_to(Path("role-docs") / role).as_posix()] = content
        by_role[role] = contents
    return by_role


def obj(properties):
    return dict(type="object", properties=properties, required=list(properties), additionalProperties=False)


STRING = {"type": "string"}
FILES = {"type": "array", "items": obj({"path": STRING, "content": STRING})}
DEV_SCHEMA = obj({"files": FILES})
TEST_CASE = obj({"task": STRING, "class_name": STRING, "method_name": STRING})
TEST_SCHEMA = obj({"files": FILES, "gradle_tasks": {"type": "array", "items": STRING},
                   "expected_tests": {"type": "array", "items": TEST_CASE}})


class Broker:
    """Only this trusted process can name private documents. Each run starts empty."""
    def __init__(self, task, public, private):
        self.shared = {"task": task, "public_context": public}
        self.notes = {r: {"owner": r, "marker": secrets.token_hex(24), "documents":private[r]} for r in ROLES}

    def literals(self, owner):
        note = self.notes[owner]
        return (note["marker"], *note["documents"].values())

    def contains_note(self, owner, serialized):
        return any(canonical(s)[1:-1] in serialized for s in self.literals(owner))

    def read_note(self, reader, owner):
        if reader not in ROLES or reader != owner:
            raise PermissionError("跨角色私有文档读取被拒绝")
        return deepcopy(self.notes[owner])

    def audit(self):
        result = []
        for reader in ROLES:
            for owner in ROLES:
                try:
                    allowed = self.read_note(reader, owner) == self.notes[owner]
                except PermissionError:
                    allowed = False
                if allowed != (reader == owner):
                    raise WorkflowError("私有文档隔离自检失败。")
                result.append(dict(reader=reader, owner=owner, allowed=allowed))
        return result

    def check_public(self, value):
        serialized = canonical(value)
        if any(self.contains_note(owner, serialized) for owner in ROLES):
            raise WorkflowError("返回内容含私有文档标记或完整正文，已拦截。")

    def call(self, role, extra, schema, model, mode, report, *, dispatch=None):
        call_role = self.dispatch if dispatch is None else dispatch
        docs = deepcopy({**self.shared, **extra, "private_note": self.read_note(role, role)})
        scope = SCOPES[role]
        if role == "developer":
            scope = scope | (extra.keys() & {"source_selection","review_rework"})
        if role == "tester" and {"rejected_review","repair_instruction"} <= extra.keys():
            scope = scope | {"rejected_review","repair_instruction"}
        if role == "reviewer" and "commit" in extra:
            scope = scope | {"commit", "parent_commit"}
        if set(docs) != scope:
            raise WorkflowError("角色文档投递清单与约定不符。")
        data = canonical(docs)
        limit = 780_000 if role == "reviewer" else 420_000
        if len(data) > limit:
            raise WorkflowError("该角色的完整输入超过上下文容量，请缩小模块范围或拆分需求。")
        if any((self.contains_note(owner, data)) != (owner == role) for owner in ROLES):
            raise WorkflowError("模型输入中存在跨角色私有文档。")
        attempt = dict(role=role, requested_model=model, input_documents=sorted(docs), foreign_markers=0)
        report["model_calls"].append(attempt)
        value, receipt = call_role(role=role, model=model, docs=docs, schema=schema, mode=mode)
        self.check_public([value, receipt])
        attempt["receipt"] = receipt
        if not isinstance(value, dict) or set(value) != set(schema["required"]):
            raise WorkflowError("角色交付字段不完整。")
        return value


def development_delivery(broker, originals, roots, contexts, direct, config, requirement, model, mode, report, acceptance=(), feedback=None):
    from android_context import select_sources
    strategy = config.get("developer_context_mode", "auto")
    explain = config.get("developer_explain", False)
    if strategy not in ("auto", "full") or type(explain) is not bool:
        raise WorkflowError("开发者上下文选项无效。")
    eligible = sorted(p for p in originals if allowed_edit(p, roots, "developer"))
    context = select_sources(originals, eligible, [i["module_dir"] for i in direct.values()],
                             config.get("developer_context_request") or requirement, strategy, "\n".join([requirement, *acceptance]))
    scope_focus = sorted(set(eligible) & set(config.get("model_focus", ())))
    if scope_focus:
        context = {"mode":"gradle-model","reason":"使用主构建模型和已核对的需求源码线索。",
                   "production_files":scope_focus}
    selected = context["production_files"]
    focused = context["mode"] in {"entry","gradle-model"}
    remaining = sorted(set(eligible) - set(selected)) if focused else []
    context.update(public_files=sorted(contexts), name_only_files=remaining, deliveries=[], total_production_bytes=0)
    report["developer_context"] = context
    for attempt in range(2):
        docs = {"production_sources": texts(originals, selected), "owned_roots": roots}
        if feedback is not None:
            docs["review_rework"] = feedback
        schema = dict(DEV_SCHEMA["properties"])
        if explain or focused:
            schema["decision"] = dict(STRING, description="简述实际选择的实现方式，引用所见入口或调用关系作为依据。")
        if focused:
            route = {k: context[k] for k in ("manifest", "entry", "edges", "ui_evidence") if k in context}
            if attempt == 0:
                # Names only; file bodies must be explicitly requested within the approved snapshot.
                schema["read_more"] = {"type": "array", "items": STRING}
                route.update(available_files=remaining, instruction="资料足够时交付 files 和空 read_more；需要补读时提交空 files 和最多 12 个 available_files 路径。")
            docs["source_selection"] = route
        sent = sum(len(originals[p][0]) for p in selected)
        context.update(production_files=selected, production_bytes=sent)
        context["total_production_bytes"] += sent
        context["deliveries"].append({"production_files": selected, "production_bytes": sent})
        delivery = broker.call("developer", docs, obj(schema), model, mode, report)
        if "decision" in schema:
            decision = delivery["decision"]
            if not isinstance(decision, str) or not 1 <= len(decision.strip()) <= 3000:
                raise WorkflowError("开发者须给出简短、可公开核对的实现依据。")
            context["decision"] = decision.strip()
        more = delivery.get("read_more", [])
        if (not isinstance(more, list) or len(more) > 12
                or any(not isinstance(p, str) or p not in remaining for p in more)
                or len(more) != len(set(more))):
            raise WorkflowError("补读请求须在本次候选源码清单内。")
        if more:
            if delivery["files"] != []:
                raise WorkflowError("补读须在交付代码前完成。")
            selected = sorted(set(selected) | set(more))
            context["name_only_files"] = sorted(set(remaining) - set(more))
            continue
        production = edits(delivery, roots, originals, "developer")
        if any(p in originals and p not in selected for p in production):
            raise WorkflowError("开发者试图修改未投递的既有文件，请先补读对应源码。")
        return production


def edits(value, roots, originals, role):
    raw = value["files"]
    if not isinstance(raw, list) or not 1 <= len(raw) <= 24 or len(canonical(raw)) > MAX_CONTEXT:
        raise WorkflowError("请交付 1–24 个受限范围内的源码文件；单次交付超出预算。")
    result = {}
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"path", "content"}:
            raise WorkflowError("文件编辑需要 path 和 content。")
        path = valid_path(item["path"])
        content = item["content"]
        if path in result or not allowed_edit(path, roots, role):
            raise WorkflowError("角色尝试写入其源码范围以外的文件，或重复提交同一文件。")
        if not isinstance(content, str) or not content.strip() or "\0" in content:
            raise WorkflowError("源码内容为空或非文本。")
        content = content.encode()
        if originals.get(path, (None,))[0] == content:
            raise WorkflowError("角色提交了没有变化的文件。")
        result[path] = (content, originals.get(path, (b"", False))[1])
    check_aliases(set(originals) | set(result))
    return result


def test_delivery_schema(acceptance_ids):
    if acceptance_ids is None:
        return TEST_SCHEMA
    if not acceptance_ids:
        raise WorkflowError("开发任务至少需要一个可执行的行为验收项。")
    schema = deepcopy(TEST_SCHEMA)
    case = schema["properties"]["expected_tests"]["items"]
    case["properties"]["acceptance_ids"] = {"type": "array", "items": {"type": "string", "enum": acceptance_ids}}
    case["required"].append("acceptance_ids")
    return schema


def expected_methods(value, edited, originals, direct, acceptance_ids=None, *, require_new=True):
    declared = value.get("expected_tests")
    if not isinstance(declared, list) or not 1 <= len(declared) <= 100:
        raise WorkflowError("测试者须标明实际请求执行的测试类和方法。")
    requested = {t: set() for t in direct}
    new = {t: set() for t in direct}
    fields = {"task", "class_name", "method_name"}
    required = set(acceptance_ids or ())
    covered = set()
    if acceptance_ids is not None:
        fields.add("acceptance_ids")
    for item in declared:
        if not isinstance(item, dict) or set(item) != fields:
            raise WorkflowError("测试身份字段缺失。")
        if acceptance_ids is not None:
            links = item["acceptance_ids"]
            if not isinstance(links, list) or not links or any(not isinstance(i, str) or i not in required for i in links):
                raise WorkflowError("新增测试须关联本单可执行行为的验收编号。")
            covered.update(links)
        task = item["task"]
        if not isinstance(task, str) or task not in direct:
            raise WorkflowError("测试用例没有绑定到直接变更模块的任务。")
        clazz, method = item["class_name"], item["method_name"]
        if not isinstance(clazz, str) or not isinstance(method, str) or not re.fullmatch(
                IDENT + r"(?:\." + IDENT + ")*", clazz):
            raise WorkflowError("测试身份需要普通 JVM 类名和非参数化单元测试方法名。")
        if method.startswith("`") and method.endswith("`"):
            method = method[1:-1]
        package, _, short = clazz.rpartition(".")
        prefix = module_prefix(direct[task]["module_dir"]) + "src/"
        source = next((p for p, (src, _) in edited.items() if p.startswith(prefix)
                       and PurePosixPath(p).stem == short and java_package(src.decode()) == package), None)
        if not source:
            raise WorkflowError("声明的测试类与测试者实际交付的源码不符。")
        signature = None
        if re.fullmatch(IDENT, method):
            signature = r"\b(?:void|fun)\s+" + re.escape(method) + r"\s*\("
        if (source.endswith(".kt") and 1 <= len(method) <= 160 and method == method.strip()
                and method.isprintable() and not any(c in method for c in r".;/[]<>\:`")):
            escaped = r"\bfun\s+`" + re.escape(method) + r"`\s*\("
            signature = f"(?:{signature}|{escaped})" if signature else escaped
        if signature is None:
            raise WorkflowError("测试身份需要普通 JVM 类名和非参数化单元测试方法名。")
        if not re.search(signature, edited[source][0].decode()):
            raise WorkflowError("声明的测试方法没有对应到交付源码。")
        item["method_name"] = method
        key = (clazz, method)
        if key in requested[task]:
            raise WorkflowError("测试者重复声明了同一模块的用例。")
        requested[task].add(key)
        if not re.search(signature, originals.get(source, (b"",))[0].decode()):
            new[task].add(key)
    if covered != required:
        raise WorkflowError("独立测试缺少行为验收项：" + ", ".join(sorted(required - covered)))
    if require_new and not all(new.values()):
        raise WorkflowError("每个直接变更模块均需新增一个可由该模块 JUnit XML 识别的测试方法。")
    return requested, new


def java_package(source):
    match = re.search(r"(?m)^\s*package\s+([\w.$]+)\s*(?:;|$)", source)
    return match.group(1) if match else ""


def module_prefix(directory):
    return "" if directory == "." else valid_path(directory) + "/"


def task_plan(plan):
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 32:
        raise WorkflowError("找不到有效的模块单测任务，或发现超过 32 个模块。请缩小本次改动。")
    by_task, directories = {}, set()
    for item in tasks:
        task, module, directory = (item[k] for k in ("task", "module", "module_dir"))
        if not isinstance(module, str) or not re.fullmatch(r":(?:[A-Za-z0-9_.-]+(?::[A-Za-z0-9_.-]+)*)?", module):
            raise WorkflowError("发现的 Gradle 模块路径无效。")
        registered = plan.get("registered_tasks", {}).get(module, ())
        model_task = (task in registered and re.fullmatch(re.escape(module)+r":test[A-Z][A-Za-z0-9]*DebugUnitTest",task))
        if (task not in {module.rstrip(":") + ":testDebugUnitTest", module.rstrip(":") + ":test"} and not model_task
                or item["role"] not in {"changed", "dependent"}):
            raise WorkflowError("只接受已发现模块的 Android Debug 单测或 JVM 单测任务。")
        prefix = module_prefix(directory)
        if task in by_task or prefix.casefold() in directories:
            raise WorkflowError("多个任务指向同一模块或目录，无法绑定独立结果。")
        by_task[task] = {k: item[k] for k in ("task", "module", "module_dir", "role")}
        directories.add(prefix.casefold())
    direct = {name: item for name, item in by_task.items() if item["role"] == "changed"}
    if not direct or {i["module"] for i in direct.values()} != set(plan["modules"]):
        raise WorkflowError("直接变更模块与测试任务发现结果不一致。")
    for kind, pattern in (("production_roots", r"src/(?:main|debug)/(?:java|kotlin|res(?:/layout(?:-[\w+-]+)?)?)"),
                          ("test_roots", r"src/test(?:Debug)?/(?:java|kotlin)")):
        endpoints = set()
        for root in paths(plan, kind):
            matches = [name for name, item in direct.items() if re.fullmatch(
                re.escape(module_prefix(item["module_dir"])) + pattern, root)]
            if len(matches) != 1:
                raise WorkflowError("角色输入目录没有绑定到唯一的直接变更模块。")
            endpoints.update(matches)
        if set(direct) != endpoints:
            raise WorkflowError("发现的直接模块缺少标准源码或单测目录。")
    return list(by_task.values()), direct


def observe(result, status):
    return {(case["class_name"], case["method_name"]) for case in result["cases"] if case["status"] == status}


def gradle_phase(workspace, files, item, config, run_dir, relative, broker):
    from gradle_runner import run_gradle
    write_files(workspace, files)
    results_dir = run_dir / relative
    results_dir.mkdir(parents=True)
    runner_config = {**config, "gradle_task": item["task"], "module_dir": item["module_dir"],
                     "module": item["module"].strip(":")}
    result = run_gradle(workspace, runner_config, results_dir)
    if result.get("status") not in {"passed", "tests_failed", "error"} or not isinstance(result.get("cases"), list):
        raise WorkflowError("Gradle 运行器未返回可验证的执行状态。")
    if result.get("task") != item["task"] or (result["status"] != "error" and result.get("module_dir") != item["module_dir"]):
        raise WorkflowError("Gradle 运行证据没有绑定到正确的模块和任务。")
    files = result.get("xml_files")
    if not isinstance(files, list) or len(set(files)) != len(files):
        raise WorkflowError("Gradle 运行器未返回有效的 JUnit XML 清单。")
    hashes = {}
    for name in files:
        if not isinstance(name, str) or not re.fullmatch(r"junit-[1-9]\d*\.xml", name):
            raise WorkflowError("Gradle XML 文件名无效。")
        actual = results_dir / name
        if actual.resolve() != actual or not actual.is_file():
            raise WorkflowError("Gradle XML 产物缺失或路径无效。")
        hashes[name] = sha(actual.read_bytes())
    if result["status"] != "error" and (not hashes or not result["cases"]):
        raise WorkflowError("Gradle 回报完成，却未提供 JUnit XML 或可验证的测试方法。")
    result.update(artifact_dir=relative, xml_sha256=hashes)
    broker.check_public(result)
    save(results_dir / "gradle.json", result)
    return result


def run_tasks(temp, run_dir, config, records, originals, tests, changes, requested, added, broker, *, seed_workspace=None):
    results, checks, artifacts = [], [], {}
    for index, item in enumerate(records, start=1):
        task = item["task"]
        entry = dict(item)
        phases = ["baseline", "candidate"] if item["role"] == "changed" else ["candidate"]
        artifacts[task] = {}
        for phase in phases:
            relative = f"gradle/{index:02d}/{phase}"
            files = {**originals, **(tests if phase == "baseline" else changes)}
            with tempfile.TemporaryDirectory(dir=temp, prefix=f"module-{index}-{phase}-") as work:
                work = Path(work).resolve()
                if seed_workspace:
                    seed_workspace(work)
                entry[phase] = gradle_phase(work, files, item, config, run_dir, relative, broker)
            artifacts[task][phase] = relative + "/gradle.json"
        candidate = entry["candidate"]
        passing = observe(candidate, "passed")
        green = candidate["status"] == "passed" and bool(passing) and requested.get(task, set()) <= passing
        baseline = entry.get("baseline")
        red = (baseline["status"] == "tests_failed" and bool(added[task] & observe(baseline, "failed"))
               if baseline is not None else None)
        gate = green and (baseline is None or not config.get("require_red", False) or red)
        row = dict(**item, baseline=baseline["status"] if baseline else None, candidate=candidate["status"],
                   new_test_failed_on_baseline=red, requested_tests_passed=green, passed=gate,
                   declared_tests=[list(x) for x in sorted(requested.get(task, set()))])
        entry["checks"] = row
        results.append(entry)
        checks.append(row)
    return results, checks, artifacts


def write_files(root, files):
    root.mkdir(parents=True, exist_ok=True)
    for path, (data, executable) in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        dest.chmod(0o755 if executable else 0o644)


def create_patch(scratch, baseline, changes):
    write_files(scratch, baseline)
    git(scratch, "init", "-q", "--template=")
    git(scratch, "add", "-f", "--", ".")
    write_files(scratch, changes)
    git(scratch, "add", "-N", "-f", "--", *changes)
    return git(scratch, "diff", "--no-ext-diff", "--no-textconv", "--binary", "--full-index",
               "--src-prefix=a/", "--dst-prefix=b/", "--", *changes, raw=True)


def run_android(requirement, acceptance, config_path, run_dir, mode="live", run_id=None, *,
                dispatch, before_review=None, review_dispatch=None, test_acceptance_ids=None, bound_paths=(),
                scope_selector=None, repair=None):
    from android_discovery import StaticModelUnavailable, discover

    run_dir = Path(run_dir).resolve()
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(run_dir.iterdir()):
        raise WorkflowError("结果目录已被使用，请新建作业。")
    run_id = str(uuid.uuid4() if run_id is None else uuid.UUID(run_id))
    report = {"run_id": run_id, "status": "running", "mode": mode, "model_calls": [],
              "stages": {}, "artifacts": {"report": "report.json"}}
    stage, broker = "configure", None
    try:
        if mode not in {"live", "fixture"}:
            raise WorkflowError("未知运行模式。")
        if not isinstance(requirement, str) or not requirement.strip() or len(requirement) > 12000:
            raise WorkflowError("请提供 1 至 12000 字符的需求。")
        if not isinstance(acceptance, list) or not 1 <= len(acceptance) <= 32 or any(
                not isinstance(x, str) or not x.strip() or len(x) > 2000 for x in acceptance):
            raise WorkflowError("请提供 1 至 32 条非空、可观察的验收条件。")
        cp = Path(config_path).resolve(strict=True)
        config = json.loads(cp.read_text())
        if type(config.get("require_red", False)) is not bool:
            raise WorkflowError("require_red 需要布尔值。")
        if not isinstance(config.get("repository"), str) or not config["repository"].strip():
            raise WorkflowError("项目配置需要指定 repository 仓库根目录。")
        models = {**MODELS, **config.get("models", {})}
        trusted_repo = (cp.parent / config["repository"]).resolve(strict=True)
        base = baseline_commit(trusted_repo)
        private = load_private(cp.parent, trusted_repo, config)
        task = dict(id=report["run_id"], requirement=requirement, acceptance=acceptance, base_commit=base)
        broker = Broker(task, {}, private)
        broker.dispatch = dispatch
        broker.check_public(task)
        report.update(base_commit=base, repository_id=sha(str(trusted_repo).encode("utf-8")),
                      isolation=broker.audit(),
                      private_document_counts={r:len(private[r]) for r in ROLES})
        save(run_dir / "task.json", task)
        report["artifacts"]["task"] = "task.json"
        report["stages"][stage] = "passed"

        stage = "discovery"
        seed_workspace = None
        if "android_gradle" in config:
            from gradle_model import export_baseline, local_dependency_roots
            from gradle_project import resolve

            environment = resolve(trusted_repo,base,config["android_gradle"])
            report["gradle_environment"] = environment
            dependency_roots = local_dependency_roots(trusted_repo,base)
            config.update(gradle_environment=environment,
                          gradle_timeout_seconds=environment["timeout_seconds"],
                          use_installed_toolchains=True,use_installed_node=bool(dependency_roots),
                          copied_dependency_roots=dependency_roots)
            seed_workspace = partial(export_baseline,trusted_repo,base,dependency_roots=dependency_roots,
                                     gradle_environment=environment)
        if repair is not None:
            plan = repair["plan"]
            prior = repair["first_evidence"].get("gradle_environment")
            if prior != config.get("gradle_environment"):
                raise WorkflowError("当前 Gradle 环境与首轮锁定证据不同。")
            if seed_workspace is None:
                from gradle_model import export_baseline, local_dependency_roots
                dependency_roots = local_dependency_roots(trusted_repo,base)
                seed_workspace = partial(export_baseline,trusted_repo,base,dependency_roots=dependency_roots)
                config.update(use_installed_toolchains=True,use_installed_node=bool(dependency_roots),
                              copied_dependency_roots=dependency_roots)
            config["model_focus"] = repair["first_report"]["changed_production"]
            if repair["first_model"] is not None:
                model = repair["first_evidence"]["model_discovery"]
                if sha(repair["first_model"]) != model["sha256"]:
                    raise WorkflowError("首轮 Gradle 模型证据的摘要不符。")
                (run_dir/"gradle-model.json").write_bytes(repair["first_model"])
                report["model_discovery"] = model
        else:
            try:
                plan = discover(trusted_repo, base, requirement, acceptance, bound_paths=bound_paths)
            except StaticModelUnavailable as error:
                from gradle_model import export_baseline, query_model, scoped_plan
                report["model_discovery"] = {"method":"offline-gradle","static_limit":str(error),"status":"querying"}
                model, dependency_roots, digest = query_model(trusted_repo,base,config,run_dir)
                report["model_discovery"].update(status="queried",artifact="gradle-model.json",sha256=digest)
                plan = scoped_plan(trusted_repo,base,model,requirement,acceptance,scope_selector,bound_paths=bound_paths)
                report["model_discovery"].update(status="scoped",included_builds=model["included_builds"])
                seed_workspace = partial(export_baseline,trusted_repo,base,dependency_roots=dependency_roots,
                                         gradle_environment=config.get("gradle_environment"))
                config.update(use_installed_toolchains=True,use_installed_node=bool(dependency_roots),
                              copied_dependency_roots=dependency_roots,require_red=True,model_focus=plan["model_focus"])
        broker.check_public(plan)
        records, direct = task_plan(plan)
        originals, proots, troots, contexts = snapshot(trusted_repo, base, plan)
        public = texts(originals, contexts)
        if plan.get("api_signatures"):
            public["api_signatures"] = plan["api_signatures"]
        if len(canonical(public)) > MAX_CONTEXT:
            raise WorkflowError("公共合同超过上下文容量，请拆分需求。")
        broker.check_public(public)
        broker.shared["public_context"] = public
        config["project_dirs"] = {item["module"]: item["module_dir"] for item in records}
        save(run_dir / "discovery.json", plan)
        report.update(discovery=plan, gradle_tasks=[item["task"] for item in records])
        report["artifacts"]["discovery"] = "discovery.json"
        report["stages"][stage] = "passed"

        if seed_workspace and repair is None:
            from gradle_model import failure_detail
            stage = "baseline"
            report["baseline_probe"] = []
            for index,item in enumerate(direct.values(),1):
                relative = f"model-baseline/{index:02d}"
                with tempfile.TemporaryDirectory(prefix="android-model-baseline-") as tmp:
                    work = Path(tmp).resolve()
                    seed_workspace(work)
                    result = gradle_phase(work,{},item,config,run_dir,relative,broker)
                report["baseline_probe"].append(result)
                if result["status"] == "error":
                    log = run_dir/relative/"gradle.log"
                    detail = failure_detail(log) if log.is_file() else ""
                    raise WorkflowError("基线 Gradle 单测未产出可验证用例："+(detail or result.get("summary","请查看基线日志。")))
            report["stages"][stage] = "executed"

        if repair is not None:
            from android_repair_phase import reproduce
            stage = "reproduction"
            tests, requested, expected, feedback = reproduce(
                broker,originals,proots,troots,direct,config,repair,models,mode,report,seed_workspace,run_dir)
            stage = "developer"
            production = development_delivery(broker,originals,proots,contexts,direct,config,requirement,
                                              models[stage],mode,report,acceptance,feedback=feedback)
            report["stages"][stage] = "delivered"
        else:
            stage = "developer"
            production = development_delivery(broker, originals, proots, contexts, direct, config,
                                              requirement, models[stage], mode, report, acceptance)
            if any(not any(p.startswith(module_prefix(i["module_dir"]) + "src/") for p in production)
                   for i in direct.values()):
                raise WorkflowError("开发交付未覆盖发现的每个直接变更模块，请核对需求、模块划分和改动。")
            report["stages"][stage] = "delivered"

            stage = "tester"
            existing_tests = [p for p in originals if allowed_edit(p, troots, stage)]
            if plan.get("model_tests"):
                existing_tests = sorted(set(existing_tests) & set(plan["model_tests"]))
            delivery = broker.call(stage, {"existing_tests":texts(originals, existing_tests),
                                          "owned_roots":troots, "gradle_tasks":list(direct.values())}, test_delivery_schema(test_acceptance_ids),
                                   models[stage], mode, report)
            requested_tasks = delivery["gradle_tasks"]
            if (not isinstance(requested_tasks, list) or not all(isinstance(t, str) for t in requested_tasks)
                    or sorted(requested_tasks) != sorted(direct)):
                raise WorkflowError("测试者请求的 Gradle 任务须恰好覆盖所有直接变更模块。")
            tests = edits(delivery, troots, originals, stage)
            requested, new_tests = expected_methods(delivery, tests, originals, direct, test_acceptance_ids)
            report["stages"][stage] = "requested_gradle"
        combined = {**production, **tests}
        check_aliases(set(originals) | set(combined))

        stage = "patch"
        with tempfile.TemporaryDirectory(prefix="android-delivery-") as tmp:
            temp = Path(tmp)
            patch = create_patch(temp / "diff", {p: originals[p] for p in combined if p in originals}, combined)
            if not patch or len(patch) > MAX_PATCH:
                raise WorkflowError("实际 Git diff 为空或超过可审查范围。")
            broker.check_public(patch.decode())
            (run_dir / "change.patch").write_bytes(patch)
            for role, owned_edits in (("production", production), ("tests", tests)):
                part = git(temp / "diff", "diff", "--no-ext-diff", "--no-textconv", "--full-index",
                           "--", *owned_edits, raw=True)
                (run_dir / (role + ".patch")).write_bytes(part)
            patch_sha = sha(patch)
            change = sha(canonical({"base_commit":base, "patch_sha256":patch_sha}))
            report.update(patch_sha256=patch_sha, change_id=change, changed_production=sorted(production),
                          changed_tests=sorted(tests))
            report["artifacts"].update(patch="change.patch", production="production.patch", tests="tests.patch")
            report["stages"][stage] = "captured"

            stage = "gradle"
            if repair is not None:
                from android_repair_phase import cases
                task, item = next(iter(direct.items()))
                with tempfile.TemporaryDirectory(dir=temp,prefix="android-repaired-") as work:
                    root=Path(work).resolve()
                    seed_workspace(root)
                    candidate=gradle_phase(root,combined,item,config,run_dir,"gradle/01/candidate",broker)
                passed=(candidate["status"]=="passed" and candidate["executed"]==len(expected)
                        and candidate["skipped"]==0 and cases(candidate)==expected
                        and change!=repair["review"]["change_id"])
                previous=report["reproduction"]
                checks=[{**item,"baseline":previous["baseline"]["status"],"rejected":previous["rejected"]["status"],
                         "candidate":candidate["status"],"passed":passed,"requested_tests_passed":passed,
                         "new_test_failed_on_baseline":False,"new_test_failed_on_rejected":True,
                         "declared_tests":[list(pair) for pair in sorted(requested[task])]}]
                results=[{**item,**previous,"candidate":candidate,"checks":checks[0]}]
                artifacts={task:{phase:entry["artifact_dir"]+"/gradle.json" for phase,entry in
                                 {**previous,"candidate":candidate}.items()}}
            else:
                results, checks, artifacts = run_tasks(temp, run_dir, config, records, originals, tests,
                                                       combined, requested, new_tests, broker, seed_workspace=seed_workspace)
        gate = all(row["passed"] for row in checks)
        report["gradle"] = {"passed":gate, "tasks":checks, "require_red":config.get("require_red", False)}
        report["artifacts"]["gradle_tasks"] = artifacts
        evidence = {"base_commit":base, "change_id":change, "tasks":results, "checks":report["gradle"]}
        if "baseline_probe" in report:
            evidence["baseline_probe"] = report["baseline_probe"]
        if repair is not None:
            old=repair["review"]
            evidence["review_rework"]={key:old[key] for key in ("change_id","evidence_id","reason")}
            evidence["review_regression"]=report["repair_test"]
        for name in ("model_discovery","gradle_environment"):
            if name in report:
                evidence[name] = report[name]
        if repair is not None:
            evidence["tests"] = repair["first_evidence"].get("tests",[])
        elif test_acceptance_ids is not None:
            evidence["tests"] = delivery["expected_tests"]
        evidence_id = sha(canonical(evidence))
        report["evidence_id"] = evidence_id
        save(run_dir / "gradle-evidence.json", evidence)
        report["artifacts"]["evidence"] = "gradle-evidence.json"
        report["stages"][stage] = "passed" if gate else "needs_investigation"

        if gate or (repair is None and before_review is None):
            stage = "checkpoint"
            review_diff = before_review(patch, combined) if before_review is not None else {"diff": patch.decode()}
            fields = {"approved":{"type":"boolean"}, "reason":STRING,
                      "change_id":{"type":"string","enum":[change]}, "evidence_id":{"type":"string","enum":[evidence_id]}}
            if before_review is not None:
                report.update(commit=review_diff["commit"], parent_commit=review_diff["parent_commit"])
                fields["commit"] = {"type":"string", "enum":[review_diff["commit"]]}
            stage = "reviewer"
            reviewer = None
            if review_dispatch is not None:
                roots = plan["review_production_roots"]
                production_paths = sorted(p for p in originals.keys() | production.keys()
                                          if allowed_edit(p, roots, "developer"))
                # Framework metadata stays outside model documents. Only requested
                # production blobs may later cross the reviewer room boundary.
                reviewer = partial(review_dispatch, review_patch=patch, production_paths=production_paths)
            review = broker.call(stage, {**review_diff, "gradle_evidence":evidence,
                                         "change_id":change, "evidence_id":evidence_id},
                                 obj(fields), models[stage], mode, report, dispatch=reviewer)
            if (type(review["approved"]) is not bool or review["change_id"] != change
                    or review["evidence_id"] != evidence_id or review.get("commit") != review_diff.get("commit")):
                raise WorkflowError("评审结论与候选提交或执行证据版本不符。")
            if not isinstance(review["reason"], str) or not 0 < len(review["reason"].strip()) <= 8000:
                raise WorkflowError("评审结论缺少有效依据。")
            save(run_dir / "review.json", review)
            report["artifacts"]["review"] = "review.json"
            report["review"] = review
            report["stages"][stage] = "approved" if review["approved"] else "changes_requested"
        stage = "verify_version"
        if baseline_commit(trusted_repo) != report.get("commit", base):
            raise WorkflowError("开发期间目标仓库基线已变化。请重新派单后再申请写回。")
        if (sha((run_dir / "change.patch").read_bytes()) != patch_sha
                or sha(canonical(json.loads((run_dir / "gradle-evidence.json").read_text()))) != evidence_id):
            raise WorkflowError("评审期间交付物版本发生变化，请重新派单。")
        reports = [entry[phase] for entry in results for phase in ("baseline","rejected","candidate") if phase in entry]
        if "model_discovery" in report:
            if sha((run_dir/"gradle-model.json").read_bytes()) != report["model_discovery"]["sha256"]:
                raise WorkflowError("评审期间 Gradle 模型发生变化，请重新派单。")
        reports.extend(report.get("baseline_probe", []))
        for result in reports:
            for name, digest in result["xml_sha256"].items():
                if sha((run_dir / result["artifact_dir"] / name).read_bytes()) != digest:
                    raise WorkflowError("评审期间模块 XML 证据发生变化，请重新派单。")
        report["stages"][stage] = "passed"
        passed = gate and review["approved"]
        report["status"] = "passed" if passed else "needs_changes"
        if not passed:
            report["failed_stage"] = "gradle" if not gate else "reviewer"
            if any(r["candidate"] == "error" or (config.get("require_red") and r["baseline"] == "error")
                   for r in checks):
                report.update(status="blocked", failure_kind="build_or_runner_unavailable",
                              reason="构建或测试环境未产出可判定的基线/候选结果，暂不能归责给某个角色。")
            elif any(r["candidate"] == "tests_failed" for r in checks):
                report.update(failure_kind="failing_test",
                              reason="候选版有测试失败，请对照验收条件和断言判断应修源码还是测试。")
            elif any(not r["requested_tests_passed"] for r in checks):
                report.update(failure_kind="declared_tests_not_observed",
                              reason="未在候选版的通过记录中找齐测试者声明的测试方法。")
            elif not gate:
                report.update(failure_kind="regression_not_demonstrated",
                              reason="未在基线上观察到新编写用例的失败，未满足本项目要求的回归门槛。")
            else:
                report.update(failure_kind="review_changes_requested", reason=review["reason"])
    except Exception as error:
        report["status"] = "blocked"
        report["failed_stage"] = stage
        message = str(error) if isinstance(error, WorkflowError) else getattr(error, "public_message", None)
        if not isinstance(message, str) or not message:
            message = "阶段无法完成：" + type(error).__name__ + "。请核对项目配置和阶段产物。"
        if broker and any(broker.contains_note(r, canonical(message)) for r in ROLES):
            message = "含私有材料的诊断已拦截。"
        if stage == "discovery" and getattr(error, "candidates", None):
            candidates = error.candidates
            if not broker or not any(broker.contains_note(r, canonical(candidates)) for r in ROLES):
                report["candidates"] = candidates
        report["reason"] = message
        report["stages"][stage] = "blocked"
    save(run_dir / "report.json", report)
    return report
