"""Project-local MCP control plane for Polyflow. Run without arguments for stdio."""
import contextlib
import errno
import fcntl
import json
import os
import re
from pathlib import Path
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
import job_handoff
from coordinator_strategy import DEFAULT_STRATEGY, STRATEGIES, configured_strategy, describe_strategy, resolve_strategy

DEFAULT_STATE = HERE / "local-state"
ROLES = ("coordinator", "developer", "tester", "reviewer")
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
STR = {"type":"string"}
RID = {"run_id":{"type":"string","format":"uuid"}}


def tool(name, desc, fields=None, required=(), read_only=False):
    schema = {"type":"object", "properties":fields or {}, "required":list(required), "additionalProperties":False}
    return {"name":name, "description":desc, "inputSchema":schema,
            "annotations":{"readOnlyHint":read_only}}


assignment = {"type":"object", "properties":{"backend":STR,"model":STR}, "required":["backend","model"],
              "additionalProperties":False}
TOOLS = [
    tool("chat_on","确认当前控制台连接可用，并开启当前宿主聊天的自动派单。"),
    tool("chat_off","关闭当前宿主聊天的自动派单，保留绑定；已经派发的工单继续执行。"),
    tool("chat_status","查询当前宿主聊天的开关、工单绑定、交付摘要和在岗角色。",read_only=True),
    tool("list_models","读取已安装后端的实时模型目录、隔离身份和模型可用性说明。",read_only=True),
    tool("inspect_project","识别当前项目、模块、受控测试入口及适配范围。",read_only=True),
    tool("get_roles","查看当前项目四个角色的后端和模型。",read_only=True),
    tool("set_roles","按实际隔离身份与目录，持久化指定角色的具体模型；已启动的任务继续使用派单时的配置。",
         {"roles":{"type":"object","properties":dict.fromkeys(ROLES,assignment),"minProperties":1,
                   "additionalProperties":False}},["roles"]),
    tool("get_coordinator_strategy","查看新派单将使用的需求分析流程及其可选版本。",read_only=True),
    tool("set_coordinator_strategy","为后续派单选择协调者的需求分析流程。每个作业及其所有子任务沿用派单时的版本。",
         {"strategy":{"type":"string","enum":list(STRATEGIES)}},["strategy"]),
    tool("start_job","派发需求和附件。subtasks 指定有序的分次提交。subtask_concurrency 选择自动拆为两个独立子任务，两项各自测试、提交后合并并终审。两种方式择一。重复传输沿用 request_id。",
         {"title":{"type":"string","maxLength":12000},"files":{"type":"array","maxItems":12,"items":STR},
          "subtasks":{"type":"array","minItems":1,"maxItems":12,"uniqueItems":True,
                      "items":{"type":"string","minLength":1,"maxLength":2000}},
          "subtask_concurrency":{"type":"integer","enum":[1,2]},
          "android_maintenance":{"type":"object","properties":{"module":STR,
              "source_paths":{"type":"array","items":STR,"minItems":1,"maxItems":24},
              "context_paths":{"type":"array","items":STR,"maxItems":24}},
              "required":["source_paths"],"additionalProperties":False,
              "description":"在指定 Android 产品文件上先复现设备断言并暂停，可在新会话按原编号续修。"},
          "request_id":{"type":"string","minLength":1,"maxLength":128}},[]),
    tool("resume_android_repair","从该 Android 维护单已冻结的设备失败继续修复、模块回归及同提交终审。失败后用当前 attempt 作为 retry_of 重试。",
         dict(RID,retry_of={"type":"integer","minimum":1}),["run_id"]),
    tool("status","查看本次派单状态、岗位用量与公开产物。handoff.reply 是当前交付阶段、代码位置和原工作区写回状态的首轮答复。active_roles 来自尚未结束的岗位调用，空列表表示无，null 表示未知。step 可读取某笔子任务的实际 Git diff、测试和评审。running 时继续等待。",dict(RID,step={"type":"integer","minimum":1,"maximum":12},wait_seconds={
        "type":"integer","minimum":0,"maximum":15}),["run_id"],True),
    tool("get_usage","查看这张工单各岗位实际 token、耗时、模型调用、返工和失败次数。归档前可逐次查看；旧单或未报告的计数为未知。",RID,["run_id"],True),
    tool("answer_job","用用户的答复原话继续等待澄清的普通工单或双子任务。question_id 来自该单当前状态。",
         dict(RID,question_id=STR,answer={"type":"string","minLength":1,"maxLength":12000}),["run_id","question_id","answer"]),
    tool("preview_change","预览已验收补丁对已登记目标的实际文件改动，返回确认所需的候选、测试证据和批准提交。",RID,["run_id"],True),
    tool("apply_change","明确确认后写回到预览的目标。版本单须传回预览中的候选提交、测试证据号和终审提交。",
         dict(RID,confirmed={"type":"boolean","const":True},candidate_commit=STR,evidence_id=STR,review_commit=STR),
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
        if not isinstance(spec,dict) or set(spec)!={"backend","model"} or not all(
                isinstance(val,str) and 0<len(val)<=200 for val in spec.values()):
            raise ValueError("每个角色需要明确的 backend 和 model。")
        backend, model = spec["backend"], spec["model"]
        provider = catalog.get(backend, {})
        if (provider.get("installed") is not True or provider.get("catalog_status")!="ok" or
                provider.get("isolation_status") not in {"checked","checked_on_call"} or
                provider.get("isolated_auth_status")!="signed_in"):
            raise ValueError(f"{role} 所选后端的独立执行环境、认证或实时目录尚不可用：{backend}。")
        item = next((v for v in provider["models"] if v["id"]==model and v.get("kind")=="model"),None)
        if item is None or item.get("availability") in {"unavailable","denied"}:
            raise ValueError(f"{role} 的模型不是此后端可选的具体模型：{model}。请调用 list_models。")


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
    return {"roles":load_config()["roles"], "availability":"目录允许选择，实际执行以每个角色的运行回执为准。"}


def set_roles(roles):
    select_roles(roles,list_models())
    with assignment_lock():
        conf=load_config()
        conf["roles"] = {**conf["roles"],**roles}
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


def start_job(title="",files=None,request_id=None,subtasks=None,subtask_concurrency=None,android_maintenance=None):
    from archive_job import archive_index, job_lock, matches_request
    files=[] if files is None else files
    if (not isinstance(title,str) or len(title)>12000 or not isinstance(files,list) or len(files)>12 or
            any(not isinstance(p,str) or not p.strip() or len(p)>2000 for p in files) or not (title.strip() or files)):
        raise ValueError("请提供有效需求或至多 12 个附件路径。")
    if request_id is not None and (not isinstance(request_id,str) or not 1<=len(request_id.strip())<=128):
        raise ValueError("request_id 须为 1–128 个字符。")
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
    initial = {"state":"running","run_id":run_id,"_meter":job_usage.initial()}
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
                with job_lock(job):
                    index = archive_index(job,config)
                    if index is not None:
                        if subtask_concurrency is None and matches_request(job,title,files,config,subtasks,android_maintenance):
                            return index
                    else:
                        old=read_json(job/"request.json")
                        if (old["title"]==title and old["files"]==files and old.get("subtasks")==subtasks
                                and old.get("subtask_concurrency")==subtask_concurrency
                                and old.get("android_maintenance")==android_maintenance
                                and binding(old["config"])==binding(config)):
                            return _current_status(job,config)
                    raise ValueError("该 request_id 已绑定其他输入或项目。请为不同派单使用不同的 request_id。")
            _launch_worker(job, active, initial)
    return status(run_id)


def _launch_worker(job, active, initial):
    try:
        env={**os.environ,"POLYFLOW_STATE":str(job.parent.parent)}
        subprocess.Popen([sys.executable,"-I",str(Path(__file__).resolve()),"--worker",job.name],
               pass_fds=(active.fileno(),),env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
               stderr=subprocess.DEVNULL,start_new_session=True)
    except OSError:
        initial["_meter"]["elapsed_ms"]=(time.monotonic_ns()-initial["_meter"]["started_ns"])//1_000_000
        save_json(job/"status.json",{**initial,"state":"failed","error":"未能启动后台进程。"})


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
            initial = {"state":"running", "run_id":run_id, "_meter":raw["_meter"],
                       "_android_attempt":prior_attempt+1, "_android_checkpoint":checkpoint}
            save_json(job/"status.json", initial)
            _launch_worker(job, active, initial)
    return status(run_id)


def resume_android_review(run_id):
    from android_review_repair import freeze
    from archive_job import archive_index, job_lock
    from common import utc_now

    job = job_dir(run_id)
    config = load_config()
    with job_lock(job):
        if archive_index(job,config) is not None:
            raise ValueError("已归档工单不能续修。")
        request = read_json(job/"request.json")
        if binding(request["config"]) != binding(config):
            raise ValueError("只能续修本聊天所绑定项目的工单。")
        current = read_json(job/"status.json")
        if "_review_repair" in current:
            return _live_status(job,config,request)
        checkpoint = freeze(job,request,current)
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active,fcntl.LOCK_EX)
            initial = {"state":"running","run_id":run_id,"_meter":job_usage.initial(),
                       "_review_repair":{**checkpoint,"started_at":utc_now()}}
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
            raise ValueError("答复只适用于当前项目的普通工单或双子任务。")
        reply = {"question_id":question_id,"answer":answer}
        current = read_json(job/"status.json")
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
        if "subtask_concurrency" not in request:
            from workflow import load_clarification
            checkpoint = result["clarification_checkpoint"]
            load_clarification(job/"artifacts", checkpoint)
            from common import utc_now
            reply.update(questions=result["questions"], source_ref=f"answer-{len(previous)+1}", answered_at=utc_now())
        with (job/"active.lock").open("r") as active:
            fcntl.flock(active,fcntl.LOCK_EX)
            initial = {"state":"running","run_id":run_id,"_meter":current["_meter"],"_answer":reply,
                       "_previous_answers":list(previous.values())}
            if checkpoint is not None:
                initial["_clarification_checkpoint"] = checkpoint
            save_json(job/"status.json",initial)
            _launch_worker(job,active,initial)
    return status(run_id)


class StaleDelivery(ValueError):
    def __init__(self, candidate, reviewed):
        super().__init__("测试或终审提交与候选提交不一致。")
        self.commits = (job_handoff._commit(candidate), job_handoff._commit(reviewed))


class MissingDeliveryEvidence(ValueError):
    pass


def _gradle_candidate_counts(evidence):
    """Read candidate JUnit counts from the verified runner evidence."""
    rows = evidence.get("tasks")
    if not isinstance(rows,list) or not rows:
        return None
    counts = {"executed":0,"failures":0,"skipped":0}
    for row in rows:
        run = row.get("candidate") if isinstance(row,dict) else None
        if (not isinstance(run,dict) or run.get("status")!="passed"
                or any(type(run.get(key)) is not int or run[key]<0 for key in counts)
                or run["executed"]==0 or run["failures"]!=0):
            return None
        for key in counts:
            counts[key] += run[key]
    return {"status":"passed",**counts,"errors":0}


def _patch_subject(report, evidence, review):
    from common import canonical, sha
    subject = {"kind":"patch_snapshot"}
    change = evidence.get("change_id")
    evidence_id = sha(canonical(evidence))
    if (isinstance(change,str) and re.fullmatch(r"[0-9a-f]{64}",change)
            and change==report.get("change_id")==review.get("change_id")
            and evidence_id==report.get("evidence_id")==review.get("evidence_id")):
        subject.update(candidate_id=change,evidence_id=evidence_id)
    return subject


def delivery_summary(folder,report):
    """Expose the accepted public evidence to a chat without filesystem permissions."""
    from archive_job import _data
    from common import canonical, sha
    def verified(name,raw=False):
        data=_data(folder/name)
        if sha(data)!=report["artifact_sha256"][name]:
            raise ValueError("公开交付材料在验收后有变化。")
        return data if raw else json.loads(data)
    contract=verified("contract.json")
    sources=verified("sources.json")
    verified("project.json")
    evidence=verified("evidence.json")
    review=verified("review.json")
    source_names={s["id"]:d["name"] for d in sources for s in d["segments"]}
    index=verified("public-symbols.json") if "public-symbols.json" in report["artifact_sha256"] else []
    targets={row["id"]:row for row in index}
    terms=[{**b,"target":targets.get(b["target_id"]),"documents":list(dict.fromkeys(source_names[r] for r in b["refs"]))}
           for b in contract["bindings"]]
    if report.get("profile") == "android-maintenance":
        checks = {"regression":evidence["regression"], "device":evidence["device"], "baseline":evidence["baseline"]}
    elif "candidate" in evidence:
        fields=("status","executed","failures","errors","skipped","tested_commit")
        counts={phase:{k:evidence[phase].get(k) for k in fields}
                for phase in ("original","baseline","candidate","targeted") if phase in evidence}
        checks={**counts,"cases":evidence["tests"]}
    else:
        checks={"gradle_tasks":evidence["checks"]["tasks"]}
        if candidate_counts := _gradle_candidate_counts(evidence):
            checks["candidate"] = candidate_counts
    patch=verified("change.patch",raw=True).decode("utf-8")
    delivery = {"summary":contract["summary"],"terms":terms,"acceptance":contract["acceptance"],
            "diff":{"text":patch[:16000],"complete":len(patch)<=16000,"path":"change.patch"},
            "actual_tests":checks,"review":review,"material_files":sorted(report["artifact_sha256"])}
    commit = evidence.get("candidate_commit")
    if report.get("candidate_commit") is not None and commit != report["candidate_commit"]:
        if commit is None:
            raise MissingDeliveryEvidence("缺少候选提交的测试证据。")
        raise StaleDelivery(report["candidate_commit"], review.get("commit"))
    if report.get("profile") == "polyflow-native-unittest":
        if (evidence.get("gate") is not True or report.get("evidence_passed") is not True
                or report.get("review_passed") is not True or evidence["candidate"].get("status") != "passed"
                or ("targeted" in evidence and evidence["targeted"].get("status") != "passed")):
            raise ValueError("当前候选的测试或终审尚未通过。")
    if commit is not None:
        if review.get("commit") is None or any(
            evidence[phase].get("tested_commit") is None for phase in ("candidate","targeted") if phase in evidence
        ):
            raise MissingDeliveryEvidence("缺少测试或终审绑定的提交。")
        if review.get("commit") != commit or any(
            evidence[phase].get("tested_commit") != commit for phase in ("candidate","targeted") if phase in evidence
        ):
            raise StaleDelivery(commit, review.get("commit"))
        if (not review.get("approved") or not review.get("standards_met")
                or not sha(canonical(evidence)) == review.get("evidence_id") == report.get("evidence_id")
                or not evidence.get("change_id") == review.get("change_id") == report.get("change_id")
                or not evidence.get("patch_sha256") == report.get("patch_sha256") == report["artifact_sha256"]["change.patch"]):
            raise ValueError("终审、测试证据或补丁与该提交的交付记录不一致。")
        delivery["candidate_commit"] = commit
        delivery["acceptance_subject"] = {"kind":"git_commit"}
    elif review.get("commit") is None:
        delivery["acceptance_subject"] = _patch_subject(report,evidence,review)
    if "review-context.json" in report["artifact_sha256"]:
        audit = verified("review-context.json")
        delivery["review_sources"] = {key: audit[key] for key in ("binding", "requests", "deliveries")}
    return delivery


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
            if matches and ("candidate_commit" in receipt or "evidence_id" in receipt):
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
    return {"writeback_target": {"kind": kind, "path": str(target)},
            **handoff_fields(receipts, report, delivery)}


def _status_delivery(job, config, version, folder, report, response, *, accepted):
    """An older approval remains visible but cannot authorize the current candidate."""
    delivery = mismatch = None
    if accepted:
        try:
            delivery = delivery_summary(folder, report)
        except StaleDelivery as error:
            mismatch = error.commits
        except (MissingDeliveryEvidence, FileNotFoundError, KeyError):
            pass
    for key in ("handoff", "delivery", "verification", "candidate_commit", "writeback", "writeback_target"):
        response.pop(key, None)
    fields = _writeback_handoff(job, config, version, report, delivery,folder=folder)
    header = {key: response[key] for key in ("run_id", "version", "state") if key in response}
    response = {**header, **fields, **response}
    if delivery is not None:
        response["delivery"] = delivery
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
    if res["state"]=="running":
        with (job/"active.lock").open("r") as active:
            try:
                fcntl.flock(active,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                res=read_json(job/"status.json")
                if res["state"]=="running":
                    res={**res,"state":"failed","error":"后台进程在交付结果前终止。"}
                    save_json(job/"status.json",res)
    usage = job_usage.summary(res, details=usage_only)
    if usage_only:
        return {"run_id":job.name, "state":res["state"], "outcome":job_usage.outcome(res),
                "problem":job_usage.problem(res, usage.get("operations",())), "usage":usage}
    active_roles = job_usage.active_roles(res)
    folder=job/"artifacts"
    if "_review_repair" in res:
        from android_review_repair import artifact_dir
        folder=artifact_dir(job,res)
    repair=res.pop("_review_repair",None)
    res.pop("_meter", None)
    res.pop("_answer", None)
    res.pop("_android_attempt", None)
    res.pop("_android_checkpoint", None)
    res.pop("_previous_answers", None)
    res.pop("_clarification_checkpoint", None)
    report=res.get("result",{})
    response={"run_id":job.name, "state":res["state"], **res,
              "usage":usage, "active_roles":active_roles, "coordinator_strategy":configured_strategy(request["config"]),
              "artifacts_dir":str(folder), "status_file":str(job/"status.json")}
    response = _status_delivery(job, config, 1, folder, report, response,
                               accepted=res["state"] == "finished" and report.get("status") == "passed"
                               and bool(report.get("artifact_sha256")))
    if repair:
        response["android_review_repair"] = {"attempts":1, "started_at":repair["started_at"],
             "first":{k:repair[k] for k in ("reason","change_id","evidence_id")},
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
    if "subtask_concurrency" in request and res["state"] in {"running","failed"}:
        progress=job/"artifacts"/"dual-subtasks.json"
        if progress.is_file() and progress.resolve()==progress:
            response["subtask_progress"]=read_json(progress)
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
    artifacts = folder/"artifacts"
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
    job=job_dir(run_id)
    req=read_json(job/"request.json")
    path=job/"status.json"
    running=read_json(path) if path.exists() else {}
    raw=running.get("_meter")
    meter=job_usage.JobMeter(raw,lambda: save_json(path,running)) if raw is not None else None
    try:
        if binding(req["config"])!=binding(load_config()):
            raise ValueError("工作区设置在派单后改变。")
        req["config"]["coordinator_strategy"] = configured_strategy(req["config"])
        if "android_maintenance" in req:
            from android_maintenance import run_android_maintenance
            result = run_android_maintenance(job, req, running.get("_android_attempt", 1),
                                             running.get("_android_checkpoint"), meter)
        elif "subtask_concurrency" in req:
            from dual_subtasks import run_dual_subtasks
            resume = {"answer":running["_answer"]} if "_answer" in running else {}
            result=run_dual_subtasks(job,req["config"],req["title"],req["files"],req["subtask_concurrency"],meter=meter,**resume)
        elif "subtasks" in req:
            from subtask_flow import run_subtasks
            result=run_subtasks(job,req["config"],req["title"],req["files"],req["subtasks"],meter=meter)
        elif "_review_repair" in running:
            from android_review_repair import resume
            result=resume(job,req,running["_review_repair"],meter)
        else:
            from workflow import run_ordinary_job
            result=run_ordinary_job(job,req,running,meter=meter)
        final={"state":"finished","result":result}
    except Exception as exc:
        final={"state":"failed","error":getattr(exc,"public_message",None) or f"后台任务失败（{type(exc).__name__}）。"}
    if "android_maintenance" in req:
        final.update(_android_attempt=running.get("_android_attempt", 1),
                     _android_checkpoint=running.get("_android_checkpoint"))
    if "_answer" in running:
        final.update(_answer=running["_answer"], _previous_answers=running["_previous_answers"])
    if "_review_repair" in running:
        final["_review_repair"]=running["_review_repair"]
    if meter is not None:
        meter.finish()
        final["_meter"]=raw
    save_json(path,{**final,"run_id":run_id})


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
        if not preview and (version>1 or any(value is not None for value in approval.values())):
            mismatched=[key for key,value in authorization.items() if not value or approval[key]!=value]
            if mismatched:
                raise ValueError(f"批准与当前 V{version} 的交付不一致，请核对预览中的 " + ", ".join(mismatched))

        folder=job if version==1 else job/f"revision-v{version}"
        target, receipts, kind=resolve_target(state_dir(),config,job,version)
        options={"preview":True} if preview else {}
        if kind=="copy":
            options.update(target_workspace=target,receipts=receipts)
        if version==1 and record.get("android_review_repair"):
            from android_review_repair import artifact_dir
            artifacts=artifact_dir(job,read_json(job/"status.json"))
        else:
            artifacts=folder/"artifacts"
        result=apply_job(config,artifacts,**options)
        return {**result,"run_id":run_id,"version":version,**authorization,
                "writeback_target":{"kind":kind,"path":str(target)}}


def preview_change(run_id):
    return _change(run_id,preview=True)


def apply_change(run_id,confirmed,candidate_commit=None,evidence_id=None,review_commit=None):
    if confirmed is not True:
        raise ValueError("此工具需要用户明确确认写回该版本。")
    return _change(run_id,preview=False,approval={"candidate_commit":candidate_commit,
                   "evidence_id":evidence_id,"review_commit":review_commit})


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
        if (job/"request.json").is_file() and "subtask_concurrency" in read_json(job/"request.json"):
            raise ValueError("双子任务工单暂不支持通过 archive_job 清理。")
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
        if state.get("state") not in {"running","finished"}:
            raise ValueError("该作业当前不能申请工作树。")
        return create(job,config,key)


HANDLERS={fn.__name__:fn for fn in (list_models,inspect_project,get_roles,set_roles,get_coordinator_strategy,
                                     set_coordinator_strategy,start_job,status,get_usage,answer_job,resume_android_repair,preview_change,apply_change,create_worktree,archive_job)}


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
