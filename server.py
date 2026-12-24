"""Project-local MCP control plane for Polyflow. Run without arguments for stdio."""
import contextlib
import errno
import fcntl
import json
import os
import re
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    # The -I stdio server and its workers import from this installation.
    sys.path.insert(0, str(HERE))
from common import project_binding as binding
import chat_session
import job_usage
import job_progress
import model_recovery
import lifecycle
from delivery import delivery_summary, StaleDelivery, MissingDeliveryEvidence
import job_handoff
import role_strategies
from coordinator_strategy import DEFAULT_STRATEGY, STRATEGIES, configured_strategy, describe_strategy, resolve_strategy

DEFAULT_STATE = HERE / "local-state"
ROLES = ("coordinator", "developer", "tester", "reviewer")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
STR = {"type":"string"}
RID = {"run_id":{"type":"string","format":"uuid"}}
DEFAULT_WORKFLOW = object()  # Omitting the ordinary workflow also permits specialist routes.
# Identity token for the bound Skill only. JSON callers cannot upgrade a preview.
AUTO_DOCUMENT = object()
WORKFLOWS = ("feature", "bugfix", "impact-preview")


def tool(name, desc, fields=None, required=(), read_only=False):
    schema = {"type":"object", "properties":fields or {}, "required":list(required), "additionalProperties":False}
    return {"name":name, "description":desc, "inputSchema":schema,
            "annotations":{"readOnlyHint":read_only}}


assignment = {"type":"object", "properties":{"backend":STR,"model":STR,
              "fallback_model":{"type":["string","null"]}}, "required":["backend","model"],
              "additionalProperties":False}
TOOLS = [
    tool("chat_on","确认当前控制台连接可用，并开启当前宿主聊天的自动派单。"),
    tool("chat_off","关闭当前宿主聊天的自动派单，保留绑定；已经派发的工单继续执行。"),
    tool("chat_status","查询当前宿主聊天的开关、工单绑定、模型重试进度、交付摘要和在岗角色。",read_only=True),
    tool("list_models","读取已安装后端的实时模型目录、隔离身份和模型可用性说明。",read_only=True),
    tool("inspect_project","识别当前项目、模块、受控测试入口及适配范围。",read_only=True),
    tool("get_roles","查看当前项目四个角色的后端、主模型和已授权的备用模型。",read_only=True),
    tool("set_role_strategy","仅替换指定岗位的已登记执行策略。下一张新工单生效。",
         {"role":{"type":"string","enum":list(ROLES)}, "strategy":STR}, ["role","strategy"]),
    tool("set_roles","按实时目录设置岗位模型，仅对新工单生效。仅在用户明确指定时授权同后端的 Codex 备用模型 fallback_model。传 null 清除，更换主模型默认清除。",
         {"roles":{"type":"object","properties":dict.fromkeys(ROLES,assignment),"minProperties":1,
                   "additionalProperties":False}},["roles"]),
    tool("get_coordinator_strategy","查看新派单将使用的需求分析流程及其可选版本。",read_only=True),
    tool("set_coordinator_strategy","为后续派单选择协调者的需求分析流程。每个作业及其所有子任务沿用派单时的版本。",
         {"strategy":{"type":"string","enum":list(STRATEGIES)}},["strategy"]),
    tool("start_job","派发需求和附件。普通单、分次提交、双子任务、依赖图和设备维护各用一个入口。重复传输沿用 request_id。",
         {"title":{"type":"string","maxLength":12000},"files":{"type":"array","maxItems":12,"items":STR},
          "workflow":{"type":"string","enum":list(WORKFLOWS),
                      "description":"普通单默认 feature，bugfix 先复现再开发，impact-preview 只预览调用方和历史测试影响。子任务和设备维护单省略本参数。"},
          "subtasks":{"type":"array","minItems":1,"maxItems":12,"uniqueItems":True,
                      "items":{"type":"string","minLength":1,"maxLength":2000}},
          "subtask_concurrency":{"type":"integer","enum":[1,2]},
          "graph_concurrency":{"type":"integer","enum":[1,2],"description":"依赖图调度。1 串行，2 允许两个就绪任务并行。"},
          "android_maintenance":{"type":"object","properties":{"module":STR,
              "source_paths":{"type":"array","items":STR,"minItems":1,"maxItems":24},
              "context_paths":{"type":"array","items":STR,"maxItems":24}},
              "required":["source_paths"],"additionalProperties":False,
              "description":"在指定 Android 产品文件上先复现设备断言并暂停，可在新会话按原编号续修。"},
          "request_id":{"type":"string","minLength":1,"maxLength":128}},[]),
    tool("resume_graph","继续失败或受阻的依赖图工单。expected_attempt 取自当前 graph_attempt，同一请求重传时保持不变。",
         dict(RID,expected_attempt={"type":"integer","minimum":1}),["run_id","expected_attempt"]),
    tool("resume_android_repair","从该 Android 维护单已冻结的设备失败继续修复、模块回归及同提交终审。失败后用当前 attempt 作为 retry_of 重试。",
         dict(RID,retry_of={"type":"integer","minimum":1}),["run_id"]),
    tool("resume_android_review","从普通 Android 工单的退回轮或中断轮续修。重试传同一个轮号。",
         dict(RID,expected_attempt={"type":"integer","minimum":1}),["run_id"]),
    tool("status","查看本次派单状态、岗位用量与公开产物。model_recovery 显示各岗位故障原因、尝试进度及下次调用时间。handoff.reply 是当前交付阶段、代码位置和原工作区写回状态的首轮答复。active_roles 来自尚未结束的岗位调用，空列表表示无，null 表示未知。step 可读取某笔子任务的实际 Git diff、测试和评审。running 时继续等待。",dict(RID,step={"type":"integer","minimum":1,"maximum":12},wait_seconds={
        "type":"integer","minimum":0,"maximum":15}),["run_id"],True),
    tool("get_usage","查看这张工单各岗位实际 token、耗时、模型调用、返工和失败次数。归档前可逐次查看；旧单或未报告的计数为未知。",RID,["run_id"],True),
    tool("answer_job","用用户的答复原话继续等待澄清的普通工单、双子任务或依赖图。question_id 来自该单当前状态。",
         dict(RID,question_id=STR,answer={"type":"string","minLength":1,"maxLength":12000}),["run_id","question_id","answer"]),
    tool("preview_change","预览已验收补丁对已登记目标的实际文件改动，返回确认所需的候选、测试证据和批准提交。",RID,["run_id"],True),
    tool("apply_change","明确确认后写回到预览的目标。版本单须传回预览中的候选提交、测试证据号和终审提交。",
         dict(RID,confirmed={"type":"boolean","const":True},candidate_commit=STR,evidence_id=STR,review_commit=STR,candidate_id=STR),
         ["run_id","confirmed"]),
    tool("create_worktree","需要临时 Git 工作树时，为指定作业创建并登记；同一用途重试沿用 key。返回独立的工作树路径。",
         dict(RID,key={"type":"string","pattern":"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$"}),["run_id","key"]),
    tool("archive_job","发布后按 Git 提交或标签预览本单的文件和工作树。确认时传完整发布提交号和 confirmed=true。副本版本单还须传用户批准的 cleanup_manifest_sha256，可用 release_tag 同时核对标签。",
         dict(RID,revision=STR,confirmed={"type":"boolean"},release_tag=STR,
              cleanup_manifest_sha256={"type":"string","pattern":"^[a-f0-9]{64}$"}),["run_id","revision"]),
]


def state_dir():
    state=Path(os.environ.get("POLYFLOW_STATE", DEFAULT_STATE)).expanduser().resolve()
    if state==Path.home() or any(p in {".codex",".claude",".ssh",".aws"} for p in state.parts):
        raise ValueError("状态目录须位于项目专用文件夹。")
    return state


def save_json(path, value):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as tmp:
        json.dump(value,tmp,ensure_ascii=False,indent=2)
        tmp.write("\n")
        tmp.flush()
        os.fsync(tmp.fileno())
    os.replace(tmp.name,path)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@contextlib.contextmanager
def assignment_lock():
    state = state_dir()
    state.mkdir(mode=0o700,parents=True,exist_ok=True)
    with (state/"config.lock").open("a+b") as stream:
        fcntl.flock(stream,fcntl.LOCK_EX)
        yield


def load_config():
    path = state_dir()/"config.json"
    if not path.is_file() or path.resolve()!=path:
        raise ValueError("没有找到项目登记，请先使用 manage.py init。")
    return read_json(path)


def list_models():
    from providers import list_providers
    return list_providers()


def select_roles(roles, catalog):
    if not isinstance(roles,dict) or not roles or set(roles)-set(ROLES):
        raise ValueError("请选择 coordinator、developer、tester 或 reviewer。")
    for role, spec in roles.items():
        if not isinstance(spec,dict) or set(spec)-{"backend","model","fallback_model"} or not all(
                isinstance(spec.get(key),str) and 0<len(spec[key])<=200 for key in ("backend","model")):
            raise ValueError("每个角色需要明确的 backend 和 model。")
        backend, model = spec["backend"], spec["model"]
        fallback = spec.get("fallback_model")
        if not model_recovery.valid_fallback(spec):
            raise ValueError(f"{role} 备用模型须为同一 Codex 后端中不同于主模型的具体模型。")
        provider = catalog.get(backend, {})
        if (provider.get("installed") is not True or provider.get("catalog_status")!="ok" or
                provider.get("isolation_status") not in {"checked","checked_on_call"} or
                provider.get("isolated_auth_status")!="signed_in"):
            raise ValueError(f"{role} 所选后端的独立执行环境、认证或实时目录尚不可用：{backend}。")
        for target in ([model, fallback] if fallback is not None else [model]):
            item = next((v for v in provider["models"] if v["id"]==target and v.get("kind")=="model"),None)
            if item is None or item.get("availability") in {"unavailable","denied"}:
                raise ValueError(f"{role} 的模型不是此后端可选的具体模型：{target}。请调用 list_models。")


def default_roles(catalog):
    # Prefer the catalogued Codex default when both authenticated transports are available.
    for key in sorted(catalog,key=lambda k:(k!="codex",k)):
        provider = catalog[key]
        available = [item["id"] for item in provider.get("models",[]) if item.get("kind")=="model" and
                     item.get("availability") not in {"unavailable","denied"}]
        if not available:
            continue
        primary = next((v["id"] for v in provider["models"] if v.get("default") and v["id"] in available),available[0])
        reviewer = next((m for m in available if key=="codex" and m.endswith("-astra") and m!=primary),primary)
        roles = {r:{"backend":key, "model":reviewer if r in {"coordinator","reviewer"} else primary} for r in ROLES}
        try:
            select_roles(roles,catalog)
        except ValueError:
            continue
        return roles
    raise ValueError("没有已在独立执行环境认证且能列出具体模型的后端，请先核对 models 输出。")


def get_roles():
    roles = load_config()["roles"]
    return {"roles":roles, "availability":"目录允许选择，实际执行以每个角色的运行回执为准。",
            "strategies":{r: {"selected":roles[r].get("strategy","default-v1"),
                              "available":role_strategies.available(r)} for r in ROLES}}


def set_role_strategy(role, strategy):
    selected = role_strategies.resolve(role, strategy)
    with assignment_lock():
        config = load_config()
        config["roles"][role]["strategy"] = selected.id
        save_json(state_dir()/"config.json",config)
    return {"role": role, "strategy": selected.id}


def set_roles(roles):
    select_roles(roles,list_models())
    with assignment_lock():
        conf=load_config()
        for role, spec in roles.items():
            current = conf["roles"].setdefault(role, {})
            # A fallback is authorized only for this role's current backend and primary.
            if "fallback_model" in spec or any(current.get(k) != spec[k] for k in ("backend","model")):
                current.pop("fallback_model", None)
            current.update({key:value for key,value in spec.items() if value is not None})
        save_json(state_dir()/"config.json",conf)
        return {"roles":conf["roles"],"availability":"已核对目录与独立身份，模型实际可调用性以本次回执为准。"}


def get_coordinator_strategy():
    return {"coordinator_strategy": configured_strategy(load_config()),
            "available": [describe_strategy(key) for key in STRATEGIES]}


def set_coordinator_strategy(strategy):
    selected = resolve_strategy(strategy)
    with assignment_lock():
        config = load_config()
        config["coordinator_strategy"] = selected
        save_json(state_dir() / "config.json", config)
    return {"coordinator_strategy": selected}


def inspect_project():
    from workspace import view
    from project import inspect_project as inspect
    from extensions import route
    config=load_config()
    with view(config["workspace"]) as (repo, base, kind):
        plan,_=route(repo,base,inspect(repo,base),config)
        return {**plan,"workspace_type":kind}


def job_dir(run_id):
    try:
        good = isinstance(run_id,str) and str(uuid.UUID(run_id)) == run_id
    except ValueError:
        good = False
    if not good:
        raise ValueError("run_id 须为 start_job 返回的 UUID。")
    return state_dir() / "jobs" / run_id


def _document_workflow(workspace):
    """Read just the root manifest. The worker verifies the actual profile on its snapshot."""
    folder = Path(workspace)
    limit = 160_000  # Match project.inspect_project's maximum manifest size.
    if (folder / ".git").exists():
        from common import git
        entry = git(folder, "ls-tree", "-lz", "HEAD", "--", "package.json").stdout
        if not entry:
            return "feature"
        mode, kind, oid, size = entry.split(b"\t", 1)[0].split()
        if mode not in (b"100644", b"100755") or kind != b"blob" or int(size) > limit:
            raise ValueError("package.json 文件类型或大小不受支持。")
        data = git(folder, "cat-file", "blob", oid.decode("ascii")).stdout
    else:
        try:
            fd = os.open(folder / "package.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return "feature"
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError("package.json 需要是普通文件。")
            data = stream.read(limit + 1)
            if len(data) > limit:
                raise ValueError("package.json 文件过大。")
    package = json.loads(data)
    if not isinstance(package, dict):
        raise ValueError("package.json 需要是 JSON 对象。")
    for key in ("dependencies", "devDependencies"):
        dependencies = package.get(key, {})
        if not isinstance(dependencies, dict):
            raise ValueError("package.json 的依赖声明需要是 JSON 对象。")
        if "typescript" in dependencies or "vitest" in dependencies:
            return "impact-preview"
    return "feature"


def start_job(title="",files=None,request_id=None,subtasks=None,subtask_concurrency=None,android_maintenance=None,
              workflow=DEFAULT_WORKFLOW,graph_concurrency=None):
    from archive_job import archive_index, job_lock, matches_request
    files=[] if files is None else files
    if (not isinstance(title,str) or len(title)>12000 or not isinstance(files,list) or len(files)>12 or
            any(not isinstance(p,str) or not p.strip() or len(p)>2000 for p in files) or not (title.strip() or files)):
        raise ValueError("请提供有效需求或至多 12 个附件路径。")
    if request_id is not None and (not isinstance(request_id,str) or not 1<=len(request_id.strip())<=128):
        raise ValueError("request_id 须为 1–128 个字符。")
    auto = workflow is AUTO_DOCUMENT
    if auto:
        if not files or any(value is not None for value in
                            (subtasks, subtask_concurrency, android_maintenance, graph_concurrency)):
            raise ValueError("自动文档单需要需求附件，不能与其他调度模式同时使用。")
    elif workflow is DEFAULT_WORKFLOW:
        workflow = "feature"
    elif workflow not in WORKFLOWS:
        raise ValueError("普通工单的 workflow 须为 feature、bugfix 或 impact-preview。")
    elif any(value is not None for value in (subtasks, subtask_concurrency, android_maintenance, graph_concurrency)):
        raise ValueError("普通工单的 workflow 不能与子任务或设备维护同时使用。")
    if graph_concurrency is not None and (
            type(graph_concurrency) is not int or graph_concurrency not in (1,2)
            or any(value is not None for value in (subtasks, subtask_concurrency, android_maintenance))):
        raise ValueError("依赖图并发度须为 1 或 2，不能与分次提交、双子任务或设备维护同时使用。")
    if subtasks is not None and (not isinstance(subtasks,list) or not 1<=len(subtasks)<=12
            or any(not isinstance(step,str) or not step.strip() or len(step)>2000 for step in subtasks)
            or len({s.strip() for s in subtasks})!=len(subtasks)):
        raise ValueError("分次提交需要 1–12 个按顺序排列、各不相同的子任务，每项至多 2000 字。")
    if subtask_concurrency is not None and (subtasks is not None or type(subtask_concurrency) is not int
                                             or subtask_concurrency not in (1, 2)):
        raise ValueError("自动拆单并发度须为 1 或 2，且不能同时指定有序子任务。")
    if android_maintenance is not None:
        from android_maintenance import validate_scope
        if subtasks is not None or subtask_concurrency is not None:
            raise ValueError("设备复现维护单不能同时采用子任务调度。")
        android_maintenance = validate_scope(android_maintenance)
    config = load_config()
    config["coordinator_strategy"] = configured_strategy(config)
    state = state_dir()
    run_id = str(uuid.uuid4() if request_id is None else uuid.uuid5(uuid.NAMESPACE_URL,
                 "polyflow:"+str(state)+":"+request_id))
    job = job_dir(run_id)
    submitted = {"title":title, "files":files}
    if android_maintenance is not None:
        submitted["android_maintenance"] = android_maintenance
    if subtasks is not None:
        submitted["subtasks"]=subtasks
    if subtask_concurrency is not None:
        submitted["subtask_concurrency"]=subtask_concurrency
    if graph_concurrency is not None:
        submitted["graph_concurrency"]=graph_concurrency

    def replay():
        with job_lock(job):
            index = archive_index(job,config)
            if index is not None:
                selected = index.get("workflow", "feature") if auto else workflow
                if graph_concurrency is None and subtask_concurrency is None and matches_request(
                        job,title,files,config,subtasks,android_maintenance,selected,auto):
                    return index
            else:
                old=read_json(job/"request.json")
                if (old["title"]==title and old["files"]==files and old.get("subtasks")==subtasks
                        and old.get("automatic",False) is auto and (auto or old.get("workflow","feature")==workflow)
                        and old.get("subtask_concurrency")==subtask_concurrency
                        and old.get("graph_concurrency")==graph_concurrency
                        and old.get("android_maintenance")==android_maintenance
                        and binding(old["config"])==binding(config)):
                    return _current_status(job,config)
            raise ValueError("该 request_id 已绑定其他输入或项目。请为不同派单使用不同的 request_id。")

    if job.exists():
        return replay()
    if auto:
        workflow = _document_workflow(config["workspace"])
        submitted["automatic"] = True
    if workflow != "feature":
        submitted["workflow"] = workflow
    for role in ROLES:
        role_strategies.resolve(role, config["roles"][role].get("strategy","default-v1"))
    from role_notes import capture
    config["role_notes"] = capture(config)
    initial = {"state":"running","run_id":run_id,"_meter":job_usage.initial(),
               "_request_sha256":lifecycle.request_digest(dict(submitted,config=config))}
    if graph_concurrency is not None:
        initial["_graph_attempt"] = 1
    if job.parent.resolve()!=job.parent:
        raise ValueError("作业目录路径含有符号链接。")
    job.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    # Publish the locked, fully written job directory once across connection or process retries.
    with tempfile.TemporaryDirectory(prefix=".new-",dir=job.parent) as temp:
        pending=Path(temp)
        save_json(pending/"request.json",dict(submitted,config=config))
        save_json(pending/"status.json",initial)
        with (pending/"active.lock").open("w") as active:
            fcntl.flock(active,fcntl.LOCK_EX)
            try:
                pending.rename(job)
            except OSError as exc:
                if exc.errno not in {errno.EEXIST,errno.ENOTEMPTY}:
                    raise
                return replay()
            _launch_worker(job, active, initial)
    return status(run_id)


def _launch_worker(job, active, initial):
    try:
        env={**os.environ,"POLYFLOW_STATE":str(job.parent.parent)}
        subprocess.Popen([sys.executable,"-I",str(Path(__file__).resolve()),"--worker",job.name],
               pass_fds=(active.fileno(),),env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL,start_new_session=True)
    except OSError:
        job_usage.JobMeter(initial["_meter"], lambda: None).finish()
        save_json(job/"status.json",{**initial,"state":"failed","error":"未能启动后台进程。"})
        return False
    return True


def resume_coordinator(run_id, expected_attempt):
    """Resume only a stopped, timed-out initial Android coordinator call."""
    from archive_job import archive_index, job_lock
    from coordinator_resume import prepare
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("expected_attempt 须为已查看的协调者轮号。")
    job, config = job_dir(run_id), load_config()
    with job_lock(job):
        if archive_index(job, config) is not None:
            raise ValueError("已归档工单不能恢复。")
        request = read_json(job/"request.json")
        current = read_json(job/"status.json")
        lifecycle.check_request(current, request)
        if binding(request["config"]) != binding(config):
            raise ValueError("只能恢复当前项目的原工单。")
        attempt = current.get("_coordinator_attempt", 1)
        if expected_attempt < attempt:
            return _live_status(job, config, request)
        if expected_attempt != attempt or current["state"] == "running":
            raise ValueError("工单正在运行或协调者轮号不匹配。")
        with (job/"active.lock").open("r") as active:
            try:
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("原执行器仍在运行。") from None
            history = prepare(job, request, current)
            initial = lifecycle.continue_job(current, "technical_retry",
                _coordinator_attempt=attempt + 1, _coordinator_preflight=True, _coordinator_history=history)
            save_json(job/"status.json", initial)
            if _launch_worker(job, active, initial) is False:
                save_json(job/"status.json", current)
                raise ValueError("未能启动原单执行器，原轮次已保留。")
    return status(run_id)


def resume_graph(run_id, expected_attempt):
    """Resume one failed execution without dispatching successful siblings again."""
    from archive_job import archive_index, job_lock
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("expected_attempt 须为状态返回的依赖图执行轮号。")
    job = job_dir(run_id)
    config = load_config()
    with job_lock(job):
        if archive_index(job, config) is not None:
            raise ValueError("已归档工单不能重试。")
        request = read_json(job/"request.json")
        if "graph_concurrency" not in request:
            raise ValueError("仅依赖图工单使用 resume_graph。")
        current = _live_status(job, config, request)
        attempt = current["graph_attempt"]
        if expected_attempt < attempt:
            return current
        if expected_attempt != attempt or not current["can_resume_graph"]:
            raise ValueError("只可按当前执行轮号重试失败或受阻的依赖图。")
        raw = read_json(job/"status.json")
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            initial = lifecycle.continue_job(raw, "technical_retry",
                                             _graph_attempt=attempt+1, _graph_retry=True)
            save_json(job/"status.json", initial)
            _launch_worker(job, active, initial)
    return status(run_id)


def resume_android_repair(run_id, retry_of=None):
    from archive_job import archive_index, job_lock
    if retry_of is not None and (type(retry_of) is not int or retry_of < 1):
        raise ValueError("retry_of 须为状态返回的失败尝试编号。")
    job = job_dir(run_id)
    config = load_config()
    with job_lock(job):
        if archive_index(job, config) is not None:
            raise ValueError("已归档工单不能续修。")
        request = read_json(job/"request.json")
        if "android_maintenance" not in request or binding(request["config"]) != binding(config):
            raise ValueError("只能续修该控制台绑定的 Android 维护工单。")
        current = _live_status(job, config, request)
        if current["state"] == "running":
            return current
        raw = read_json(job/"status.json")
        result = raw.get("result", {})
        prior_attempt = result.get("attempt", raw.get("_android_attempt", 1))
        state = result.get("status")
        if state == "passed" or (retry_of is not None and retry_of < prior_attempt):
            return current
        if state == "paused_before_development":
            if retry_of is not None:
                return current
        elif state == "blocked" or raw["state"] == "failed":
            if retry_of != prior_attempt:
                raise ValueError(f"重试需要当前失败编号 retry_of={prior_attempt}。")
        else:
            raise ValueError("当前维护单尚无可接续的设备复现或失败记录。")
        checkpoint = result.get("checkpoint_id", raw.get("_android_checkpoint"))
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            reason = "device_resume" if state == "paused_before_development" else "technical_retry"
            initial = lifecycle.continue_job(raw, reason, _android_attempt=prior_attempt+1,
                                             _android_checkpoint=checkpoint)
            save_json(job/"status.json", initial)
            _launch_worker(job, active, initial)
    return status(run_id)


def resume_android_discovery(run_id, checkpoint_id=None, base_commit=None):
    """Preview, or pin this precise blocked job for a draft-only discovery retry."""
    from android_discovery_checkpoint import freeze
    from archive_job import archive_index, job_lock
    from common import git
    job, config = job_dir(run_id), load_config()
    if (checkpoint_id is None) != (base_commit is None):
        raise ValueError("须同时指定检查点与完整原基线。")
    with job_lock(job):
        if archive_index(job, config) is not None:
            raise ValueError("归档工单不能继续发现。")
        request, current = read_json(job/"request.json"), read_json(job/"status.json")
        lifecycle.check_request(current, request)
        if binding(request["config"]) != binding(config):
            raise ValueError("只能继续本项目的原工单。")
        if lifecycle.offline_stage(current):
            raise ValueError("当前已有 Android 子任务，不能重新启动模块发现。")
        prior = current.get("_discovery")
        if (prior and checkpoint_id and base_commit == prior["base_commit"]
                and checkpoint_id in (prior["checkpoint_id"], prior.get("retry_id"))):
            return _live_status(job, config, request)
        if current["state"] == "running":
            raise ValueError("工单正在运行，不得重复派单。")
        with (job/"active.lock").open("r") as active:
            try:
                fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("执行器仍在使用此工单。") from None
            if prior:
                from android_discovery_checkpoint import load_frozen
                if current["state"] != "failed" and current.get("result", {}).get("status") != "blocked":
                    raise ValueError("发现已完成，不能重复启动。")
                load_frozen(job, request, prior)
                # A technical retry must explicitly bind the new failure too.
                root = job/"android-discovery"/prior["checkpoint_id"]
                original = read_json(root/"prior-status.json")
                checkpoint = {**freeze(job, request, original), "attempt":prior["attempt"] + 1}
                if original["result"].get("scope_plan_sha256") and prior.get("reuse_scope"):
                    checkpoint["reuse_scope"] = True
            else:
                original = current
                checkpoint = {**freeze(job, request, current), "attempt":1}
            key = lifecycle.request_digest([checkpoint["checkpoint_id"], lifecycle.request_digest(current)])
            if prior:
                checkpoint["retry_id"] = key
            token = checkpoint.get("retry_id",checkpoint["checkpoint_id"])
            head = git(config["workspace"], "rev-parse", "HEAD").stdout.decode().strip()
            if checkpoint_id is None:
                return dict(run_id=run_id, checkpoint_id=token, head=head, draft_only=True,
                            **{k:checkpoint[k] for k in ("base_commit","acceptance_count","clarification_count","attempt")})
            if token != checkpoint_id or checkpoint["base_commit"] != base_commit:
                raise ValueError("发现检查点或基线不一致，请重新预览。")
            initial = _discovery_round(job, current, checkpoint, head, prior)
            save_json(job/"status.json", initial)
            _launch_worker(job, active, initial)
    return status(run_id)


def _discovery_round(job, current, checkpoint, head, prior=None):
    from common import utc_now
    checkpoint.update(started_at=utc_now(), head_at_start=head)
    folder = lifecycle.artifacts(job, {"_discovery":checkpoint})
    # An interrupted preparation may have persisted the inputs but not
    # the running status yet. Never reuse a directory with worker output.
    folder.mkdir(parents=True, exist_ok=True)
    expected = {"checkpoint.json","prior-failure.json"} if prior else {"checkpoint.json"}
    if any(p.name not in expected for p in folder.iterdir()):
        raise ValueError("发现目录已有执行结果，不能覆盖。")
    from archive_job import _data
    previous = folder/"prior-failure.json" if prior else folder.parent/"prior-status.json"
    if previous.exists() or previous.is_symlink():
        if json.loads(_data(previous)) != current:
            raise ValueError("发现目录中的原状态不一致。")
    else:
        save_json(previous, current)
    marker = folder/"checkpoint.json"
    if marker.exists() or marker.is_symlink():
        prepared = json.loads(_data(marker))
        if any(prepared.get(k) != v for k,v in checkpoint.items() if k not in ("started_at","head_at_start")):
            raise ValueError("发现目录中的准备记录不一致。")
    save_json(marker, checkpoint)
    initial = lifecycle.continue_job(current, "discovery_resume", _discovery=checkpoint)
    initial["_meter"].setdefault("events", [])
    return initial


def _coordinator_draft(job, request, final):
    """Still under the original worker lock. Publish no intermediate terminal state."""
    from android_discovery_checkpoint import freeze
    from common import base_of
    checkpoint = freeze(job, request, final)
    head = base_of(Path(request["config"]["workspace"]))
    if checkpoint["base_commit"] != head or binding(request["config"]) != binding(load_config()):
        raise ValueError("交给开发者前项目或基线已变化。")
    checkpoint.update(attempt=1, reuse_scope=True)
    return _discovery_round(job, final, checkpoint, head)


def resume_android_slice(run_id, pin_id=None, base_commit=None, focus_id=None):
    """Preview or run one offline slice of a frozen development draft under the same job."""
    return _resume_android_offline(run_id, pin_id, base_commit, "_android_slice", focus_id=focus_id)


def resume_android_batch(run_id, pin_id=None, base_commit=None):
    """Classify the remaining criteria and run the offline subset under one approval."""
    return _resume_android_offline(run_id, pin_id, base_commit, "_android_batch")


def resume_android_entry(run_id, pin_id=None, base_commit=None):
    """Select a real cross-module caller from the approved batch's pending integrations."""
    return _resume_android_offline(run_id, pin_id, base_commit, "_android_entry")


_BATCH_PIN_FIELDS = ("base_commit", "module", "acceptance_count", "clarification_count",
                     "prior_change_id", "prior_evidence_id")


_OFFLINE_FIELDS = {
    "_android_slice": ("focus_id", "base_commit", "module", "draft_sha256", "acceptance_ids",
                       "acceptance_count", "clarification_count", "changes", "test_route"),
    "_android_batch": _BATCH_PIN_FIELDS,
    "_android_entry": (*_BATCH_PIN_FIELDS, "integration_count"),
}
_OFFLINE_RESULT = {"_android_slice":"slice_passed", "_android_batch":"batch_passed", "_android_entry":"entry_passed"}
_NATIVE_DRAFT_RESULT = "native_draft_passed"
_ANDROID_VERIFIED = {*_OFFLINE_RESULT.values(), _NATIVE_DRAFT_RESULT}
_NEXT_ANDROID_STAGE = {"development_draft":"_android_slice", "slice_passed":"_android_batch",
                       "batch_passed":"_android_entry"}


def _next_android_stage(record):
    report = record.get("result", {})
    stage = _NEXT_ANDROID_STAGE.get(report.get("status"))
    if stage == "_android_entry" and not any(row["category"] == "integration" for row in report.get("coverage", ())):
        return None
    return stage


def continue_android_offline(run_id, expected_attempt=None):
    """Advance a verified offline checkpoint on the same job, without write-back."""
    if expected_attempt is not None and (type(expected_attempt) is not int or expected_attempt < 2):
        raise ValueError("重新验收须使用状态返回的轮号。")
    _resume_android_offline(run_id, None, None, None, sequence=True, expected_attempt=expected_attempt)
    return status(run_id)


def _offline_engine(stage):
    if stage == "_android_entry":
        import android_entry as engine
    elif stage == "_android_batch":
        import android_batch as engine
    elif stage == "_android_slice":
        import android_slice as engine
    else:
        raise ValueError("未知的 Android 离线验收阶段。")
    return engine


def _resume_android_offline(run_id, pin_id, base_commit, checkpoint, *, focus_id=None,
                            sequence=False, in_worker=False, expected_attempt=None):
    from android_draft_pin import freeze_draft, load_draft
    from archive_job import archive_index, job_lock, _json, _regular
    from common import utc_now

    if (pin_id is None) != (base_commit is None):
        raise ValueError("须同时指定子任务检查点和完整原基线。")
    job, config = job_dir(run_id), load_config()
    with job_lock(job):
        if archive_index(job, config) is not None or _revision_numbers(job):
            raise ValueError("归档或多版本工单不能从此入口继续。")
        request, current = _json(job/"request.json"), _json(job/"status.json")
        lifecycle.check_request(current, request)
        if binding(request["config"]) != binding(config) or current.get("run_id") != run_id:
            raise ValueError("工单与登记项目不一致。")
        if sequence:
            if expected_attempt is not None:
                checkpoint = lifecycle.offline_stage(current)
                native = (checkpoint == "_android_slice"
                          and current[checkpoint].get("test_route", {}).get("kind") == "gradle")
                if (checkpoint != "_android_entry" and not native) or not current.get("_android_sequence"):
                    raise ValueError("原单没有可按轮号重新验收的记录。")
                previous_attempt = current[checkpoint]["attempt"]
                if expected_attempt <= previous_attempt:
                    return
                if expected_attempt != previous_attempt + 1:
                    raise ValueError("重新验收的轮号已改变，请重新查看状态。")
            elif not in_worker and current.get("_android_sequence"):
                return  # The same continuation is a read, including after it finishes.
            else:
                if current["state"] != "finished":
                    raise ValueError("离线续办需要已完成并可核对的原单检查点。")
                checkpoint = _next_android_stage(current)
                if checkpoint is None or not current.get("_discovery"):
                    raise ValueError("原单没有可继续的 Android 离线检查点。")
        stages = lifecycle.OFFLINE_STAGES
        position = stages.index(checkpoint)
        earlier = stages[:position]
        if any(k in current for k in stages[position+1:]):
            raise ValueError("已有后续验收记录，不能通过旧入口重复启动。")
        prior = current.get(checkpoint)
        if prior:
            if not earlier and not sequence and focus_id != prior.get("focus_id"):
                raise ValueError("验收编号与已确认的子任务不一致。")
            if (pin_id and base_commit == prior["base_commit"]
                    and pin_id in (prior["pin_id"], prior.get("retry_id"))):
                return _live_status(job, config, request)
        if current["state"] == "running":
            raise ValueError("工单正在运行，不能重复启动。")
        _regular(job/"active.lock")
        with contextlib.nullcontext() if in_worker else (job/"active.lock").open("rb") as active:
            if not in_worker:
                try:
                    fcntl.flock(active, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise ValueError("执行器仍在使用此工单。") from None
            if prior:
                outcome = current.get("result", {}).get("status")
                if outcome in _ANDROID_VERIFIED:
                    # A fresh preview may restart invalidated evidence only. A replay of
                    # the old confirmation above remains a read, even if evidence is stale.
                    outcome = _live_status(job, config, request)["result"]["status"]
                if current["state"] != "failed" and outcome not in {"blocked", "needs_changes", "needs_revalidation"}:
                    raise ValueError("子任务已结束，不能重复启动。")
                root = lifecycle.artifacts(job, {checkpoint:dict(prior,attempt=1)}).parent
                original = _json((root.parent if earlier else root)/"prior-status.json")
            else:
                original = current
            if earlier:
                if (original["state"] != "finished" or lifecycle.offline_stage(original) != earlier[-1]
                        or original.get("result",{}).get("status") != _OFFLINE_RESULT[earlier[-1]]
                        or not all(original.get(k) for k in ("_discovery", *earlier))):
                    raise ValueError("只允许从原单已验收的上一离线阶段继续。")
                if prior and any(current.get(k) != original.get(k) for k in
                                 (*earlier,"_discovery","_answer","_previous_answers","_request_sha256")):
                    raise ValueError("前置验收、需求或澄清记录已改变，不能沿用旧验收。")
                frozen = _offline_engine(checkpoint).freeze(job, request, original)
                if prior and any(prior.get(k) != v for k,v in frozen.items()):
                    raise ValueError("离线验收的原始检查点已改变。")
            elif prior:
                load_draft(job, request, prior, original)
                frozen = prior
            else:
                if (current["state"] != "finished" or current.get("result",{}).get("status") != "development_draft"
                        or not current.get("_discovery")):
                    raise ValueError("只允许从 Android 原单的首步开发草稿继续。")
                frozen = freeze_draft(job, request, original, focus_id=focus_id)
            pin = dict(frozen, attempt=prior["attempt"] + 1 if prior else 1)
            if pin.get("test_route", {}).get("kind") == "gradle":
                from android_native_draft import build_config, identity

                build_digest = identity(build_config(config))
                if prior and prior.get("build_config_sha256") != build_digest:
                    raise ValueError("登记的 Gradle 环境已改变，不能沿用本轮验收。")
                pin["build_config_sha256"] = build_digest
            if prior:
                pin["retry_id"] = lifecycle.request_digest(current)
            token = pin.get("retry_id", pin["pin_id"])
            if pin_id is None and not sequence:
                fields = _OFFLINE_FIELDS[checkpoint]
                return dict(run_id=run_id, pin_id=token, attempt=pin["attempt"], writeback_allowed=False,
                            **{k:pin.get(k) for k in fields})
            if not sequence and (token != pin_id or pin["base_commit"] != base_commit
                                 or not earlier and pin.get("focus_id") != focus_id):
                raise ValueError("子任务检查点、验收编号或基线不一致，请重新预览。")
            pin.update(started_at=utc_now())
            out = lifecycle.artifacts(job, {checkpoint:pin})
            out.mkdir(parents=True, exist_ok=True)
            previous = out.parent/"prior-failure.json" if prior else (
                out.parent.parent if earlier else out.parent)/"prior-status.json"
            if any(out.iterdir()):
                raise ValueError("子任务目录已有结果，不能覆盖。")
            if previous.exists() or previous.is_symlink():
                if _json(previous) != current:
                    raise ValueError("子任务目录中的原状态与本轮不一致。")
            else:
                save_json(previous, current)
            context = {key:original[key] for key in ("_discovery", *earlier)}
            context[checkpoint] = pin
            if sequence:
                context["_android_sequence"] = True
            initial = lifecycle.continue_job(current, checkpoint[1:], **context)
            initial["_meter"].setdefault("events", [])
            save_json(job/"status.json", initial)
            if in_worker:
                return
            _launch_worker(job, active, initial)
            if sequence:
                return
    return status(run_id)


def resume_android_review(run_id, expected_attempt=1):
    from android_review_repair import freeze
    from archive_job import archive_index, job_lock

    job = job_dir(run_id)
    config = load_config()
    with job_lock(job):
        if archive_index(job,config) is not None:
            raise ValueError("已归档工单不能续修。")
        request = read_json(job/"request.json")
        if binding(request["config"]) != binding(config):
            raise ValueError("只能续修本聊天所绑定项目的工单。")
        public = _live_status(job,config,request)
        current = read_json(job/"status.json")
        action = lifecycle.next_review_action(current, expected_attempt)
        if not action:
            return public
        if action == "technical_retry":
            frozen = current["_review_repair"]
        else:
            frozen = freeze(job,request,current)
        checkpoint = lifecycle.repair_checkpoint(current, frozen)
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active,fcntl.LOCK_EX)
            initial = lifecycle.continue_job(current, action, _review_repair=checkpoint)
            save_json(job/"status.json",initial)
            _launch_worker(job,active,initial)
    return status(run_id)


def answer_job(run_id, question_id, answer):
    from archive_job import job_lock
    job = job_dir(run_id)
    if not isinstance(question_id,str) or not isinstance(answer,str) or not answer.strip() or len(answer)>12000:
        raise ValueError("需要本单的澄清编号和有效答复原话。")
    config = load_config()
    with job_lock(job):
        request = read_json(job/"request.json")
        if binding(request["config"]) != binding(config) or "subtasks" in request or "android_maintenance" in request:
            raise ValueError("答复只适用于当前项目的普通工单、双子任务或依赖图。")
        reply = {"question_id":question_id,"answer":answer}
        current = read_json(job/"status.json")
        lifecycle.check_request(current, request)
        result = current.get("result", {})
        decisions = [*current.get("_previous_answers", []), *result.get("clarifications", [])]
        if "_answer" in current:
            decisions.append(current["_answer"])
        previous = {decision["question_id"]: decision for decision in decisions}
        if question_id in previous:
            if previous[question_id]["answer"] != answer:
                raise ValueError("该澄清问题已收到其他答复。")
            return _live_status(job,config,request)
        if current["state"] != "finished" or result.get("status") != "needs_clarification" or result.get("question_id") != question_id:
            raise ValueError("工单当前没有这个待确认的问题。")
        checkpoint = None
        if "subtask_concurrency" not in request and "graph_concurrency" not in request:
            from workflow import load_clarification
            checkpoint = result["clarification_checkpoint"]
            load_clarification(job/"artifacts", checkpoint)
            from common import utc_now
            reply.update(questions=result["questions"], source_ref=f"answer-{len(previous)+1}", answered_at=utc_now())
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active,fcntl.LOCK_EX)
            initial = lifecycle.continue_job(current, "clarification", _answer=reply,
                                             _previous_answers=list(previous.values()))
            if "graph_concurrency" in request:
                initial["_graph_attempt"] = current.get("_graph_attempt",1)
            if checkpoint is not None:
                initial["_clarification_checkpoint"] = checkpoint
            save_json(job/"status.json",initial)
            _launch_worker(job,active,initial)
    return status(run_id)


def confirm_preview(run_id, preview_id):
    """Skill-only transition. The caller holds the bound chat lock."""
    from archive_job import job_lock
    from common import utc_now
    from impact_execution import verify_confirmation
    job = job_dir(run_id)
    config = load_config()
    with job_lock(job):
        request = read_json(job/"request.json")
        current = read_json(job/"status.json")
        lifecycle.check_request(current, request)
        if (current.get("run_id") != run_id or not current.get("_request_sha256")
                or request.get("automatic") or request.get("workflow") != "impact-preview"
                or binding(request["config"]) != binding(config)):
            raise ValueError("只能确认当前项目中已核验的影响预览。")
        prior = current.get("_confirmed_preview")
        if prior:
            if prior["preview_id"] != preview_id:
                raise ValueError("确认与原工单预览不一致。")
            return _live_status(job, config, request)
        report = current.get("result", {})
        if current["state"] != "finished" or report.get("status") != "impact_preview":
            raise ValueError("工单没有可确认的明确预览。")
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active, fcntl.LOCK_EX)
            verify_confirmation(job, request, report, preview_id)
            checkpoint = dict(preview_id=preview_id, confirmed_at=utc_now(), report=report)
            initial = lifecycle.continue_job(current, "preview_confirmation", _confirmed_preview=checkpoint)
            save_json(job/"status.json", initial)
            _launch_worker(job, active, initial)
    return status(run_id)


def handoff_fields(folder, report, delivery=None):
    """Compact public facts for the requested candidate, ahead of long diff or logs."""
    from archive_job import _json
    writeback = "not_applied"
    for name, state in (("applied.json", "applied"), ("applying.json", "started_without_completion")):
        path = folder / name
        if os.path.lexists(path):
            try:
                receipt = _json(path)
            except (OSError, ValueError):
                receipt = None
            digest = report.get("patch_sha256")
            matches = digest and isinstance(receipt, dict) and receipt.get("patch_sha256") == digest
            if matches and "candidate_id" in receipt:
                matches = (report.get("change_id") == receipt["candidate_id"]
                           and report.get("evidence_id") == receipt.get("evidence_id"))
            elif matches and ("candidate_commit" in receipt or "evidence_id" in receipt):
                matches = all(report.get(key) and receipt.get(key)==report[key]
                              for key in ("candidate_commit","evidence_id"))
            writeback = state if matches else "unverified_receipt"
            break
    if delivery is None:
        return {"writeback": writeback}
    checks = delivery["actual_tests"]
    tests = {phase: checks[phase] for phase in ("targeted","candidate","regression") if phase in checks}
    if "device" in checks:
        device = checks["device"]
        cases = device["cases"].values()
        tests["device"] = {"status":device["status"], "count":len(cases),
                           "failures":sum(case["status"]=="failed" for case in cases),
                           "skipped":sum(case["status"]=="skipped" for case in cases)}
    if "gradle_tasks" in checks:
        tests["gradle_tasks"] = [{k: task[k] for k in ("task","candidate","passed") if k in task}
                                 for task in checks["gradle_tasks"]]
    review = {k:delivery["review"].get(k) for k in ("approved","commit")}
    return {"candidate_commit":delivery.get("candidate_commit"), "verification":{"tests":tests, "review":review},
            "writeback":writeback}


def _writeback_handoff(job, config, version, report, delivery, *, folder=None):
    from writeback_target import resolve_target
    target, receipts, kind = resolve_target(state_dir(), config, job, version)
    if folder is not None and kind == "workspace":
        receipts = folder
    fields = handoff_fields(receipts, report, delivery)
    if kind == "copy" and report.get("workflow") == "impact-preview" and fields["writeback"] != "not_applied":
        from impact_writeback import copy_status
        fields.update(copy_status(job, config, folder, report, delivery, target, receipts))
    return {"writeback_target": {"kind": kind, "path": str(target)}, **fields}


def _status_delivery(job, config, version, folder, report, response, *, accepted):
    """An older approval remains visible but cannot authorize the current candidate."""
    delivery = mismatch = None
    if report.get("graph") and report.get("status") == "dual_subtasks_passed":
        from task_graph import verify_delivery
        try:
            response["artifacts_dir"] = str(verify_delivery(job, config, report))
        except (OSError, ValueError, KeyError, TypeError):
            mismatch = (None, job_handoff._commit(report.get("review",{}).get("commit")))
    if accepted:
        try:
            delivery = delivery_summary(folder, report)
            if response.get("copy_repair"):
                from impact_writeback import checked_patch
                from writeback_target import resolve_target
                target, _, _ = resolve_target(state_dir(), config, job, version)
                _, _, evidence, _ = checked_patch(job, dict(response, delivery=delivery), config, target)
                response["copy_repair"] = dict(response["copy_repair"],
                    diagnosis=evidence["repair_diagnosis"]["reason"], typecheck=evidence["typecheck"]["status"])
                if "business" in evidence:
                    response["copy_repair"]["business"] = evidence["business"]["status"]
            if response.get("impact_confirmation") and (
                    delivery.get("confirmed_plan", {}).get("preview_id") != response["impact_confirmation"]["preview_id"]):
                raise ValueError("受测方案与已确认的预览不一致。")
        except StaleDelivery as error:
            mismatch = error.commits
        except (MissingDeliveryEvidence, FileNotFoundError, KeyError):
            if response.get("impact_confirmation"):
                delivery, mismatch = None, (None, None)
        except (ValueError, OSError):
            if not response.get("impact_confirmation"):
                raise
            delivery, mismatch = None, (None, None)
    for key in ("handoff", "delivery", "verification", "candidate_commit", "writeback", "writeback_target",
                "copy_regression"):
        response.pop(key, None)
    fields = _writeback_handoff(job, config, version, report, delivery,folder=folder)
    header = {key: response[key] for key in ("run_id", "version", "state") if key in response}
    response = {**header, **fields, **response}
    if delivery is not None:
        response["delivery"] = delivery
    if response.get("copy_diagnosis"):
        from copy_repair import public_finding
        response["copy_diagnosis"] = public_finding(job, config, response)
    original = handoff_fields(folder, report)["writeback"] if delivery is not None else None
    handoff = job_handoff.summarize(
        job, config, response, original_writeback=original, review_mismatch=mismatch)
    return {**header, "handoff": handoff, **response}


def _live_status(job, config, request=None, *, usage_only=False):
    if request is None:
        if not (job/"request.json").is_file():
            raise ValueError("当前状态目录中没有这个任务。")
        request=read_json(job/"request.json")
    if binding(request["config"])!=binding(config):
        raise ValueError("作业所属工作区配置已改变。")
    res=read_json(job/"status.json")
    lifecycle.check_request(res, request)
    sequence = res.get("_android_sequence")
    advancing = sequence and not res.get("_android_sequence_error") and _next_android_stage(res)
    if res["state"]=="running" or advancing:
        with (job/"active.lock").open("r") as active:
            try:
                fcntl.flock(active,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                if advancing:
                    res = {**res, "state":"running", "_android_advancing":True}
            else:
                res=read_json(job/"status.json")
                if res["state"]=="running":
                    res={**res,"state":"failed","error":"后台进程在交付结果前终止。"}
                    save_json(job/"status.json",res)
                elif advancing and _next_android_stage(res):
                    res["_android_sequence_error"] = "执行器在启动下一离线阶段前停止。"
                    save_json(job/"status.json",res)
    # Offline approvals must match the current stage, even for usage and confirmation replays.
    stage = lifecycle.offline_stage(res)
    outcome = res.get("result", {}).get("status")
    if outcome in _ANDROID_VERIFIED:
        try:
            if outcome == _NATIVE_DRAFT_RESULT:
                from android_native_draft import verify_current

                valid = (stage == "_android_slice" and res.get("_discovery") and res["state"] == "finished"
                         and verify_current(job, request, res))
            else:
                valid = (stage and res.get("_discovery") and (res["state"] == "finished" or res.get("_android_advancing"))
                     and outcome == _OFFLINE_RESULT[stage]
                     and all(res.get(k) for k in lifecycle.OFFLINE_STAGES[:lifecycle.OFFLINE_STAGES.index(stage)+1])
                     and _offline_engine(stage).verify(lifecycle.artifacts(job, res), res["result"]) is True)
        except (ValueError, OSError, TypeError, KeyError):
            valid = False
        if not valid:
            res["result"] = dict(status="needs_revalidation", failed_stage="verify_version",
                                 reason="子任务候选、测试或独立评审证据不一致，须重新验收。")
    usage = job_usage.summary(res, details=usage_only)
    if usage_only:
        return {"run_id":job.name, "state":res["state"], "outcome":job_usage.outcome(res),
                "problem":job_usage.problem(res, usage.get("operations",())), "usage":usage}
    active_roles = job_usage.active_roles(res)
    recovery = model_recovery.progress(res)
    if lifecycle.review_action(res):
        res["next_review_attempt"] = lifecycle.review_attempt(res)
    from coordinator_resume import eligible
    resumable = eligible(request, res)
    attempt = res.pop("_coordinator_attempt", None)
    res.pop("_coordinator_preflight", None)
    res.pop("_coordinator_preflight_failed", None)
    res.pop("_coordinator_history", None)
    if resumable or attempt:
        res.update(can_resume_coordinator=resumable, coordinator_attempt=attempt or 1)
    folder = lifecycle.artifacts(job, res)
    confirmation = res.pop("_confirmed_preview", None)
    copy_repair = res.pop("_copy_repair", None)
    discovery=res.pop("_discovery",None)
    offline_pin = res.get(stage)
    for key in lifecycle.OFFLINE_STAGES:
        res.pop(key, None)
    repair=res.pop("_review_repair",None)
    meter = res.pop("_meter", None)
    res.pop("_request_sha256", None)
    res.pop("_answer", None)
    res.pop("_android_attempt", None)
    res.pop("_android_checkpoint", None)
    graph_attempt = res.pop("_graph_attempt", 1)
    res.pop("_graph_retry", None)
    res.pop("_previous_answers", None)
    res.pop("_clarification_checkpoint", None)
    res.pop("_android_advancing", None)
    res.pop("_android_sequence", None)
    sequence_error = res.pop("_android_sequence_error", None)
    report=res.get("result",{})
    response={"run_id":job.name, "state":res["state"], **res,
              "usage":usage, "active_roles":active_roles, "coordinator_strategy":configured_strategy(request["config"]),
              "artifacts_dir":str(folder), "status_file":str(job/"status.json")}
    if request.get("automatic"):
        response["automatic"] = True
    if discovery or stage:
        if discovery:
            response["android_discovery"] = {k:discovery[k] for k in
                ("base_commit","attempt","started_at","head_at_start","acceptance_count","clarification_count")}
        if stage:
            public_pin = {k:offline_pin.get(k) for k in (*_OFFLINE_FIELDS[stage], "attempt", "started_at")}
            if stage == "_android_slice" and offline_pin.get("test_route") and discovery:
                public_pin["draft_file"] = str(lifecycle.artifacts(job, {"_discovery":discovery})/"draft.patch")
            response[stage[1:]] = dict(public_pin, writeback_allowed=False)
        response["android_offline"] = {"sequence":bool(sequence), "stopped_reason":sequence_error}
        if stage == "_android_entry" and sequence and (res["state"] == "failed"
                or report.get("status") in {"blocked", "needs_changes"}):
            response["android_offline"]["retry_entry_attempt"] = offline_pin["attempt"] + 1
        if (stage == "_android_slice" and sequence and offline_pin.get("test_route", {}).get("kind") == "gradle"
                and (res["state"] == "failed" or report.get("status") in {"blocked","needs_changes","needs_revalidation"})):
            response["android_offline"]["retry_draft_attempt"] = offline_pin["attempt"] + 1
        if stage == "_android_entry" and sequence and report.get("status") != "needs_revalidation":
            from archive_job import _json
            try:
                batch = _json(folder.parents[1]/"prior-status.json")["result"]
                if (batch["change_id"], batch["evidence_id"]) == (offline_pin["prior_change_id"], offline_pin["prior_evidence_id"]):
                    response["android_offline"]["batch"] = {k:batch[k] for k in ("tasks", "coverage", "tests")}
            except (ValueError, OSError, KeyError):
                pass
        response["writeback"] = "not_applied"
        response["handoff"] = job_handoff.summarize(job,config,response,original_writeback="not_applied")
    elif request.get("workflow") == "impact-preview" and not confirmation:
        from impact_preview import handoff
        response["handoff"] = handoff(folder, response)
        response["writeback"] = "not_applied"
    else:
        if confirmation:
            response["impact_confirmation"] = {k:confirmation[k] for k in
                ("preview_id", "confirmed_at", "checked_at", "source") if k in confirmation}
        if copy_repair:
            response.update(copy_repair=copy_repair, version=2)
        response = _status_delivery(job, config, 2 if copy_repair else 1, folder, report, response,
                                   accepted=res["state"] == "finished" and report.get("status") == "passed"
                                   and bool(report.get("artifact_sha256")))
        if confirmation and "delivery" in response:
            response["impact_confirmation"].update(response["delivery"]["confirmed_plan"])
    if repair:
        attempt = repair.get("attempt", 2)
        first = (repair.get("history") or [repair])[0]
        response["android_review_repair"] = {"attempts":attempt-1, "attempt":attempt, "started_at":repair["started_at"],
            "first":{k:first[k] for k in ("reason","change_id","evidence_id")},
             "first_artifacts_dir":str(job/"artifacts"),
             "current":{k:report[k] for k in ("status","reason","change_id","evidence_id","changed_sources","changed_tests","review_reason") if k in report}}
        decision=report.get("developer_context",{}).get("decision")
        if decision:
            response["android_review_repair"]["current"]["development"]=decision
    if "android_maintenance" in request:
        progress = job/"artifacts"/"android-maintenance"/"progress.json"
        if progress.is_file() and progress.resolve() == progress:
            public = read_json(progress)
            if public.get("status") == "passed" and not (res["state"] == "finished" and report.get("status") == "passed"):
                public = {"status":res["state"], "phase":"finalizing", "attempt":public["attempt"]}
            response["maintenance"] = public
            response["maintenance"]["worktree_written_back"] = response["writeback"] == "applied"
    if request.get("subtasks") and res["state"] in {"running","failed"}:
        progress=job/"artifacts"/"subtasks.json"
        if progress.is_file() and progress.resolve()==progress:
            response["subtask_progress"]=read_json(progress)
    if ("subtask_concurrency" in request or "graph_concurrency" in request) and res["state"] in {"running","failed"}:
        progress=job/"artifacts"/"dual-subtasks.json"
        if progress.is_file() and progress.resolve()==progress:
            response["subtask_progress"]=read_json(progress)
    if recovery:
        response["model_recovery"] = recovery
        response["handoff"]["reply"] += "\n" + "\n".join(model_recovery.lines(recovery, chat_session.ROLES))
    progress_view = job_progress.view(meter, response)
    if progress_view is not None:
        response["progress"] = progress_view
    response["execution"] = lifecycle.progress(response)
    if "graph_concurrency" in request:
        response.update(graph_concurrency=request["graph_concurrency"], graph_attempt=graph_attempt,
                        can_resume_graph=res["state"] == "failed" or (
                            res["state"] == "finished" and report.get("status") == "blocked"))
    elif not any(key in request for key in ("subtasks","subtask_concurrency","android_maintenance")):
        response["workflow"] = request.get("workflow","feature")
    response["role_strategies"] = {role:spec.get("strategy", "default-v1")
                                   for role,spec in request["config"].get("roles",{}).items()}
    response["private_notes_pinned"] = "role_notes" in request["config"]
    return response


def _revision_numbers(job):
    """Registered revisions have canonical names revision-v2, revision-v3, ..."""
    numbers = []
    for folder in job.glob("revision-v[0-9]*"):
        suffix = folder.name.removeprefix("revision-v")
        if not suffix.isascii() or not suffix.isdecimal():
            continue
        number = int(suffix)
        if number < 2 or str(number) != suffix or folder.is_symlink() or not folder.is_dir():
            raise ValueError("工单的版本目录无效。")
        numbers.append(number)
    numbers.sort()
    if numbers and numbers[-1] != len(numbers) + 1:
        raise ValueError("工单缺少已登记的中间版本。")
    return numbers


def _current_status(job, config, *, usage_only=False):
    """Select the current revision under the job lock and verify its public delivery."""
    from archive_job import _json as read_record
    from common import sha
    versions = _revision_numbers(job)
    if not versions:
        return _live_status(job, config, usage_only=usage_only)
    if (binding(read_record(job/"request.json")["config"]) != binding(config)
            or read_record(job/"status.json").get("run_id") != job.name):
        raise ValueError("版本工单与请求编号或项目配置不一致。")
    workspace_id = sha(str(Path(config["workspace"]).resolve()).encode())
    folder = job
    for version in versions:
        previous = read_record(folder/"artifacts"/"report.json")
        folder = job / f"revision-v{version}"
        registration = read_record(folder/"request.json")
        if version == 2 and "parent_version" not in registration:
            parent = (1, registration["v1_commit"], registration["v1_evidence_id"])
        else:
            parent = (registration["parent_version"], registration["parent_commit"],
                      registration["parent_evidence_id"])
        if (previous.get("status") != "passed" or previous.get("workspace_id") != workspace_id
                or previous.get("version", 1) != version - 1 or registration["base_commit"] != previous["base_commit"]
                or parent != (version - 1, previous["candidate_commit"], previous["evidence_id"])):
            raise ValueError("版本登记与同一工单的上一版本不一致。")

    item = read_record(folder/"status.json")
    state = item["state"]
    header = {"run_id": job.name, "version": versions[-1], "state": state}
    if usage_only:
        return {**header, "outcome": job_usage.outcome(item), "usage": job_usage.summary(item, details=True)}
    report = item.get("result", {})
    artifacts = lifecycle.artifacts(job, item, versions[-1])
    accepted = state == "finished" and report.get("status") == "passed"
    if accepted:
        if (read_record(artifacts/"report.json") != report or report.get("version") != versions[-1]
                or report.get("base_commit") != registration["base_commit"] or report.get("workspace_id") != workspace_id
                or not report.get("candidate_commit") or item.get("candidate_commit") != report["candidate_commit"]):
            raise ValueError("工单版本、候选提交与交付记录不一致。")
    response = {**header, "phase": item.get("phase"),
                "request": registration, "result": report, "usage": job_usage.summary(item),
                "active_roles": job_usage.active_roles(item)}
    return _status_delivery(job, config, versions[-1], artifacts, report, response, accepted=accepted)


def status(run_id,wait_seconds=0,step=None):
    from archive_job import archive_index, job_lock
    job=job_dir(run_id)
    if type(wait_seconds) is not int or not 0<=wait_seconds<=15:
        raise ValueError("wait_seconds 应为 0–15 的整数。")
    if step is not None and (type(step) is not int or not 1<=step<=12):
        raise ValueError("step 应为 1–12 的子任务序号。")
    config=load_config()
    limit=time.monotonic()+wait_seconds
    while True:
        with job_lock(job):
            index=archive_index(job,config)
            response=index if index is not None else _current_status(job,config)
            if index is not None:
                response["handoff"] = job_handoff.summarize(job,config,response)
                response["active_roles"] = job_usage.active_roles(response)
        if response["state"]!="running" or time.monotonic()>=limit:
            if step is not None and index is None:
                batch=response.get("subtask_progress",response.get("result",{}))
                steps=batch.get("steps",[])
                if step>len(steps):
                    raise ValueError("当前尚无这个子任务的交付记录。")
                item=steps[step-1]
                details={"step":step, **item}
                if item.get("commit"):
                    from workflow import checkpoint_diff
                    diff=checkpoint_diff(config["workspace"],item["parent_commit"],item["commit"])
                    details["diff"]={"text":diff[:16000],"complete":len(diff)<=16000}
                response["subtask"]=details
            return response
        time.sleep(min(0.2,max(0,limit-time.monotonic())))


def get_usage(run_id):
    from archive_job import archive_index, job_lock
    job=job_dir(run_id)
    config=load_config()
    with job_lock(job):
        index=archive_index(job,config)
        if index is not None:
            return {"run_id":run_id, "state":index["state"], "usage":index.get("usage",dict(job_usage.UNAVAILABLE))}
        return _current_status(job,config,usage_only=True)


def work(run_id):
    while True:
        final = _work_stage(run_id)
        if final["state"] == "running" and final.get("_discovery"):
            continue
        if not (final.get("_android_sequence") and _next_android_stage(final)):
            return
        try:
            _resume_android_offline(run_id, None, None, None, sequence=True, in_worker=True)
        except (ValueError, OSError) as exc:
            final["_android_sequence_error"] = str(exc) if isinstance(exc, ValueError) else "无法读取下一阶段的已登记材料。"
            save_json(job_dir(run_id)/"status.json", final)
            return


def _work_stage(run_id):
    job=job_dir(run_id)
    req=read_json(job/"request.json")
    path=job/"status.json"
    running=read_json(path) if path.exists() else {}
    # A clarification may have intervened between the explicit retry and discovery.
    recovering = (req.get("automatic") is True and bool(running.get("_coordinator_history"))
                  and "_discovery" not in running and "_review_repair" not in running)
    raw=running.get("_meter")
    meter=job_usage.JobMeter(raw,lambda: save_json(path,running)) if raw is not None else None
    try:
        lifecycle.check_request(running, req)
        if binding(req["config"])!=binding(load_config()):
            raise ValueError("工作区设置在派单后改变。")
        if "_review_repair" not in running and "_discovery" not in running:
            req["config"]["coordinator_strategy"] = configured_strategy(req["config"])
        if stage := lifecycle.offline_stage(running):
            if stage == "_android_slice" and running[stage].get("test_route", {}).get("kind") == "gradle":
                from android_native_draft import resume

                sys.path.insert(0, str(HERE/"adapters/android"))
                try:
                    result = resume(job, req, running[stage], meter, load_config())
                finally:
                    sys.path.pop(0)
            else:
                result = _offline_engine(stage).resume(job, req, running[stage], meter)
        elif "_discovery" in running:
            from android_scope import resume
            result = resume(job, req, running["_discovery"], meter)
        elif "android_maintenance" in req:
            from android_maintenance import run_android_maintenance
            result = run_android_maintenance(job, req, running.get("_android_attempt", 1),
                                             running.get("_android_checkpoint"), meter)
        elif "subtask_concurrency" in req or "graph_concurrency" in req:
            from dual_subtasks import run_dual_subtasks
            resume = {"answer":running["_answer"]} if "_answer" in running else {}
            if "graph_concurrency" in req:
                if running.get("_graph_retry"):
                    # A worker can fail to start before the journal records an accepted answer.
                    journal = job/"artifacts"/"dual-subtasks.json"
                    from archive_job import _json
                    saved = _json(journal) if "answer" in resume and journal.is_file() else {}
                    awaiting = (saved.get("status") == "needs_clarification" and
                                saved.get("question_id") == resume["answer"]["question_id"])
                    if not awaiting:
                        resume = {"retry":True}
                resume["graph"] = True
            limit = req.get("graph_concurrency", req.get("subtask_concurrency"))
            result=run_dual_subtasks(job,req["config"],req["title"],req["files"],limit,meter=meter,**resume)
        elif "subtasks" in req:
            from subtask_flow import run_subtasks
            result=run_subtasks(job,req["config"],req["title"],req["files"],req["subtasks"],meter=meter)
        elif "_review_repair" in running:
            from android_review_repair import resume
            result=resume(job,req,running["_review_repair"],meter)
        elif "_copy_repair" in running:
            import copy_repair
            result, diagnosis = copy_repair.run(job, load_config(), running["_copy_repair"], meter)
            if result is None:
                from archive_job import _json
                from common import canonical, sha
                result = _json(job/"confirmed"/"artifacts"/"report.json")
                if sha(canonical(result)) != running["_copy_repair"]["report_sha256"]:
                    raise ValueError("原回执已变化。")
                running.pop("_copy_repair")
                running["copy_diagnosis"] = diagnosis
        elif "_confirmed_preview" in running:
            from impact_execution import run_confirmed
            result=run_confirmed(job,req,running,meter)
        else:
            from workflow import run_ordinary_job
            result=run_ordinary_job(job,req,running,meter=meter)
            if (req.get("automatic") is True and req.get("workflow") == "impact-preview"
                    and result["status"] == "impact_preview"):
                # Stay in this worker. Never expose a confirmable interval or acquire
                # the chat/job lock while holding active.lock.
                from impact_execution import run_automatic
                lifecycle.check_request(running, read_json(job/"request.json"))
                if binding(req["config"]) != binding(load_config()):
                    raise ValueError("自动分析期间项目配置已改变。")
                result = run_automatic(job, req, running, meter, result)
        final={"state":"finished","result":result}
    except Exception as exc:
        final={"state":"failed","error":getattr(exc,"public_message",None) or f"后台任务失败（{type(exc).__name__}）。"}
    if running.get("_coordinator_preflight") and final["state"] == "failed":
        final["_coordinator_preflight_failed"] = True
        final["error"] = "协调者执行前复核失败，未调用模型。请检查冻结资料和原基线，恢复后一并核对工单号和新轮次。"
    if "_request_sha256" in running:
        final["_request_sha256"] = running["_request_sha256"]
    if "graph_concurrency" in req:
        final["_graph_attempt"] = running.get("_graph_attempt", 1)
    if "android_maintenance" in req:
        final.update(_android_attempt=running.get("_android_attempt", 1),
                     _android_checkpoint=running.get("_android_checkpoint"))
    if "_answer" in running:
        final.update(_answer=running["_answer"], _previous_answers=running["_previous_answers"])
    if "_review_repair" in running:
        final["_review_repair"]=running["_review_repair"]
    if "_confirmed_preview" in running:
        final["_confirmed_preview"]=running["_confirmed_preview"]
    for key in ("_coordinator_attempt", "_coordinator_history", "_copy_repair", "copy_diagnosis", "_discovery", "_android_sequence", *lifecycle.OFFLINE_STAGES):
        if key in running:
            final[key] = running[key]
    if meter is not None:
        if final.get("_android_sequence") and _next_android_stage(final):
            job_progress.append(raw, "checkpoint_passed", "本阶段已完成，核对下一阶段所需的原单证据。")
        meter.finish()
        final["_meter"]=raw
    final["run_id"] = run_id
    report = final.get("result", {})
    if (recovering and report.get("scope_plan_sha256") and report.get("profile") == "android"
            and report.get("status") == "blocked" and report.get("failed_stage") == "discovery"):
        try:
            final = _coordinator_draft(job, req, final)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            # Keep the original discovery report verifiable and allow manual checkpoint checks.
            final["error"] = "多模块首步交接核验失败，已保留发现记录，未派发开发者。"
    save_json(path,final)
    return final


def _start_copy_diagnosis(job, meta, response):
    """Caller holds the job lock. Preserve the applied V1 if spawning the worker failed."""
    current = read_json(job/"status.json")
    with (job/"active.lock").open("r") as active:
        fcntl.flock(active, fcntl.LOCK_EX)
        initial = lifecycle.continue_job(current, "copy_repair",
            _confirmed_preview=current["_confirmed_preview"], _copy_repair=meta)
        save_json(job/"status.json", initial)
        if _launch_worker(job, active, initial) is False:
            message = "未能启动对照诊断，保留原版本和失败回执。"
            save_json(job/"status.json", dict(current, copy_diagnosis=dict(classification="uncertain", reason=message)))
            return dict(response, reply=response["reply"] + "\n" + message)
    failure = job_handoff.copy_regression_lines(response["regression"], retry_hint=False)
    return dict(response, status="repair_started", reply="\n".join([
        f"工单：{job.name}", f"V1 已写回副本：{response['writeback_target']['path']}", *failure,
        "已在原工单启动对照诊断。仅在确认代码缺陷后返工，修正版本须重新终审和确认写回。"]))


def _copy_action(run_id, approval_id, *, retry_of=None):
    """The Skill holds the enabled chat binding. Never accept a path from a confirmation."""
    from archive_job import archive_index, job_lock
    from impact_writeback import process
    job = job_dir(run_id)
    with job_lock(job):
        config = load_config()
        if archive_index(job, config) is not None:
            raise ValueError("已归档工单不能写回。")
        record = _current_status(job, config)
        if (record.get("workflow") != "impact-preview" or not record.get("impact_confirmation")
                or record["state"] != "finished" or record.get("result", {}).get("status") != "passed"
                or "delivery" not in record or record.get("run_id") != run_id):
            raise ValueError("仅限已确认开发、测试与独立终审通过且证据完整的原工单。")
        if retry_of is not None:
            from impact_writeback import retry
            return retry(job, config, record, approval_id, retry_of)
        response = process(job, config, record, approval_id)
        if approval_id is not None and (response.get("regression") or {}).get("typecheck"):
            from copy_repair import checkpoint
            meta = checkpoint(record, response)
            if meta:
                return _start_copy_diagnosis(job, meta, response)
        return response


def preview_copy(run_id):
    return _copy_action(run_id, None)


def confirm_copy(run_id, approval_id):
    if not isinstance(approval_id, str) or not re.fullmatch(r"[a-f0-9]{64}", approval_id):
        raise ValueError("请使用已展示的完整副本写回确认标识。")
    return _copy_action(run_id, approval_id)


def retry_copy(run_id, approval_id, expected_attempt):
    """Retry the regression only. A missing attempt must never become a write."""
    if type(expected_attempt) is not int or expected_attempt < 1:
        raise ValueError("请使用已显示的副本回归轮号。")
    if not isinstance(approval_id, str) or not re.fullmatch(r"[a-f0-9]{64}", approval_id):
        raise ValueError("请使用原副本写回确认标识。")
    return _copy_action(run_id, approval_id, retry_of=expected_attempt)


def _change(run_id, *, preview, approval=None):
    from archive_job import archive_index, job_lock
    from apply_change import apply_job
    from writeback_target import resolve_target
    job=job_dir(run_id)
    with job_lock(job):
        config=load_config()
        if archive_index(job,config) is not None:
            raise ValueError("该任务已进入归档，交付内容可在发布提交中查看。")
        record=_current_status(job,config)
        report=record.get("result",{})
        if any(stage[1:] in record for stage in lifecycle.OFFLINE_STAGES):
            raise ValueError("离线子任务结果仅用于核对，未验收整单，不能预览写回或应用。")
        if record.get("workflow") == "impact-preview":
            if record.get("impact_confirmation"):
                raise ValueError("仅凭开发确认不能写回。请在原聊天单独查看实际改动并确认写回已登记的副本。")
            raise ValueError("只读影响预览不产生可写回的补丁。")
        if record["handoff"]["phase"] == "needs_revalidation":
            raise ValueError("当前候选待重新验收，旧批准不能用于写回。")
        if report.get("artifact_sha256") and "delivery" not in record:
            raise ValueError("当前工单缺少已核验的交付证据。")
        if report.get("status") in {"subtasks_passed", "dual_subtasks_passed"}:
            raise ValueError("子任务已经提交到本地功能分支，请按整体回归通过的完整提交号进行合并。")
        if record["state"]!="finished" or report.get("status")!="passed":
            raise ValueError("只有当前版本已通过验收的工单可以预览或写回。")

        version=record.get("version",1)
        authorization={
            "candidate_commit":record.get("candidate_commit"),
            "evidence_id":report.get("evidence_id"),
            "review_commit":record.get("verification",{}).get("review",{}).get("commit"),
        }
        if version>1 and not all(authorization.values()):
            raise ValueError("当前版本缺少已核验的候选提交、测试证据或终审提交。")
        subject = record.get("delivery", {}).get("acceptance_subject", {})
        snapshot = subject.get("kind") == "patch_snapshot"
        if snapshot:
            authorization = {"candidate_id": subject.get("candidate_id"), "evidence_id": subject.get("evidence_id")}
        if not preview and (version>1 or record.get("android_review_repair") or any(value is not None for value in approval.values())):
            mismatched=[key for key,value in authorization.items() if not value or approval.get(key)!=value]
            mismatched.extend(key for key in approval if key not in authorization and approval[key] is not None)
            if mismatched:
                raise ValueError(f"批准与当前 V{version} 的交付不一致，请核对预览中的 " + ", ".join(mismatched))

        target, receipts, kind=resolve_target(state_dir(),config,job,version)
        options={"preview":True} if preview else {}
        if kind=="copy":
            options.update(target_workspace=target,receipts=receipts)
        artifacts = lifecycle.artifacts(job, read_json(job/"status.json"), version)
        if report.get("artifact_sha256") and read_json(artifacts/"report.json") != report:
            raise ValueError("有效交付报告已改变，请重新验收。")
        result=apply_job(config,artifacts,**options)
        return {**result,"run_id":run_id,"version":version,**authorization,
                "writeback_target":{"kind":kind,"path":str(target)}}


def preview_change(run_id):
    return _change(run_id,preview=True)


def apply_change(run_id,confirmed,candidate_commit=None,evidence_id=None,review_commit=None,candidate_id=None):
    if confirmed is not True:
        raise ValueError("此工具需要用户明确确认写回该版本。")
    return _change(run_id,preview=False,approval={"candidate_commit":candidate_commit,
                   "evidence_id":evidence_id,"review_commit":review_commit,"candidate_id":candidate_id})


def archive_job(run_id,revision,confirmed=False,*,cleanup_manifest_sha256=None,release_tag=None):
    from archive_job import archive, archive_index, job_lock
    job=job_dir(run_id)
    with job_lock(job):
        config = load_config()
        index = archive_index(job, config)
        versions = _revision_numbers(job) if index is None else []
        if versions or (index and "version" in index):
            if "writeback_copy" not in config:
                raise ValueError("版本工单归档需要独立写回副本。")
            from revision_archive import archive_copy
            return archive_copy(job, config, revision, confirmed, versions=versions, current=_current_status,
                                cleanup_manifest_sha256=cleanup_manifest_sha256, release_tag=release_tag)
        if cleanup_manifest_sha256 is not None or release_tag is not None:
            raise ValueError("清单摘要和附加标签校验只适用于独立副本版本单。")
        if (job/"request.json").is_file() and {"subtask_concurrency","graph_concurrency"}.intersection(read_json(job/"request.json")):
            raise ValueError("双子任务和依赖图工单暂不支持通过 archive_job 清理。")
        return archive(job,config,revision,confirmed)

def create_worktree(run_id,key):
    from archive_job import archive_index, job_lock
    from managed_worktrees import create
    job=job_dir(run_id)
    config=load_config()
    with job_lock(job):
        if archive_index(job,config) is not None:
            raise ValueError("已进入归档的作业不能创建工作树。")
        request=read_json(job/"request.json")
        state=read_json(job/"status.json")
        if binding(request["config"])!=binding(config) or state.get("run_id")!=run_id:
            raise ValueError("工作树申请与登记的作业或项目不符。")
        if request.get("workflow") == "impact-preview":
            raise ValueError("只读影响预览不能创建工作树。")
        if state.get("state") not in {"running","finished"}:
            raise ValueError("该作业当前不能申请工作树。")
        return create(job,config,key)


HANDLERS={fn.__name__:fn for fn in (list_models,inspect_project,get_roles,set_roles,get_coordinator_strategy,
                                     set_coordinator_strategy,set_role_strategy,start_job,status,get_usage,answer_job,resume_graph,resume_android_repair,resume_android_review,preview_change,apply_change,create_worktree,archive_job)}


def dispatch(message):
    rid=message.get("id")
    def error(code,msg):
        return {"jsonrpc":"2.0","id":rid,"error":{"code":code,"message":msg}}
    method=message.get("method")
    if message.get("jsonrpc")!="2.0" or not isinstance(method,str):
        return error(-32600,"Invalid Request")
    if "id" not in message:
        return None
    params=message.get("params",{})
    if not isinstance(params,dict):
        return error(-32602,"Invalid params")
    if method=="initialize":
        version=params.get("protocolVersion")
        result={"protocolVersion":version if version in VERSIONS else VERSIONS[0],
                "capabilities":{"tools":{}},"serverInfo":{"name":"polyflow","version":"1.0"}}
    elif method=="ping":
        result={}
    elif method=="tools/list":
        result={"tools":TOOLS}
    elif method=="tools/call":
        name=params.get("name")
        args=params.get("arguments",{})
        if (not isinstance(name,str) or name not in HANDLERS and name not in chat_session.COMMANDS
                or not isinstance(args,dict)):
            return error(-32602,"Unknown tool or invalid arguments")
        try:
            meta=params.get("_meta",{})
            if not isinstance(meta,dict):
                raise ValueError("MCP 请求元数据无效。")
            if name in chat_session.COMMANDS:
                if args:
                    raise ValueError("聊天命令不接收参数。")
                identity=chat_session.chat_id(meta.get("threadId"))
                load_config()
                value=chat_session.control(name,state_dir(),identity,status)
            elif name=="start_job" and "threadId" in meta:
                identity=chat_session.chat_id(meta["threadId"])
                turn=meta.get("x-codex-turn-metadata")
                turn_id=turn.get("turn_id") if isinstance(turn,dict) else None
                value=chat_session.dispatch_job(state_dir(),identity,turn_id,args,start_job)
            else:
                value=HANDLERS[name](**args)
            result={"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}]}
        except Exception as exc:
            message=str(exc) if isinstance(exc,(TypeError,ValueError)) else getattr(exc,"public_message",None)
            result={"isError":True,"content":[{"type":"text","text":message or "服务未能完成这次请求。"}]}
    else:
        return error(-32601,"Method not found")
    return {"jsonrpc":"2.0","id":rid,"result":result}


def serve():
    for line in sys.stdin:
        try:
            request=json.loads(line)
            reply=dispatch(request) if isinstance(request,dict) else {"jsonrpc":"2.0","id":None,
                   "error":{"code":-32600,"message":"Invalid Request"}}
        except (ValueError,TypeError):
            reply={"jsonrpc":"2.0","id":None,"error":{"code":-32700,"message":"Parse error"}}
        if reply is not None:
            print(json.dumps(reply,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--worker":
        work(sys.argv[2])
    elif len(sys.argv)==1:
        serve()
    else:
        raise SystemExit("usage: python3 server.py")
