"""Register a project-local Codex console or drive the same workflow from a terminal."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

HERE=Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
import server


def runtime_version():
    marker = HERE / "VERSION"
    return marker.read_text(encoding="utf-8").strip() if marker.is_file() else "dev"


# Only update unmodified factory instructions in an existing console.
LEGACY_INSTRUCTIONS_SHA256={
    "67cedb0da567213a4e9219eefa0e98b7c040b79155ed55270c6bb3808cf09398",
    "9bdc59a96da5b52b2898fb67b754ea3544abe5fc177cbed2b102bb566ba4d235",
    "606e1811be41d306bde78dd1c70115032fe2d6d1e6d4c6ca461dee9823e8833c",
    "d3df44f3586247d719049d7e79e2f53a10698bee5f6548680b41f56913f47324",
    "f678ad4d1a6c964bf5e64136de8dc0c78146e16a2619673b1120615f47b248e3",
    "fb92d269cf6a2571cad5482d5de44a4c6575f660f611868e876a9715a38fbde4",
    "168bb5fc318ac1a145ecdecdeda118744534ebefd3ba15a151668db40adbbd6d",
    "0461535d7b4c6db5edb998b8389f8249c4816d9c1dfadd3b0607e1dc9837d0a2",
    "8e35ce699d563c69e2e2e66be9bc2c77aa8ae00e31bdb57ffb2e302365801ee1",
    "e584ec6997033eda0b6fad400122e6b447aa8eeb89017bb86db7df42a386d70c",
    "a424e2c0e4ac60ec92ebadd255edd676ecb5ac902a247929747c16de1c1d491e",
    "8808765086ea9f612bdca093aa9e33e870c810b9f42b914109e19f711b3cfe7e",
    "668269ac73259b18471b4556cdbabee9bebfa8c0540f19c1bf5fa3902c899ddb",
}


def _existing(path, *, directory):
    path=Path(path).expanduser().resolve(strict=True)
    if path.is_dir()!=directory or not (path.is_dir() or path.is_file()):
        raise ValueError("需要"+("文件夹" if directory else "普通文件")+"："+str(path))
    return path


def init(workspace=None,input_root=None,standards=None,policy=None,require_red=False,adapters=None,private_root=None,
         writeback_copy=None, *, headless=False):
    state=server.state_dir()
    repo=_existing(workspace or HERE/"sample-project",directory=True)
    inputs=_existing(input_root or (repo if workspace is not None else HERE/"sample-inputs"),directory=True)
    conf={"workspace":str(repo),"input_root":str(inputs),"require_red":require_red}
    private_dirs = {(HERE / "private-roles").resolve()}
    if private_root is not None:
        private = _existing(private_root, directory=True)
        conf["private_root"] = str(private)
        private_dirs.add(private)
    for arg,key in ((standards,"standards"),(policy,"policy_file")):
        if arg:
            conf[key]=str(_existing(arg,directory=False))
    # This standalone setup command runs before any provider or project code is loaded.
    # An ancestor may be a shared input root; individual attachments are checked at delivery.
    shared = [repo, inputs, *(Path(conf[key]) for key in ("standards", "policy_file") if key in conf)]
    for path in shared:
        if (any(part.casefold() in {"private-roles", "role-docs", ".git", ".codex", ".claude"} for part in path.parts)
                or any(path.is_relative_to(private) or (private.exists() and any(private.samefile(p)
                       for p in (path, *path.parents))) for private in private_dirs)):
            raise ValueError("源码、需求与规则的共享路径不能指向角色私有目录或工具配置目录。")
    if any(private.is_relative_to(repo) or (private.exists() and any(repo.samefile(p)
           for p in (private, *private.parents))) for private in private_dirs):
        raise ValueError("业务仓库与角色私有目录必须独立。")
    if private_root is not None:
        for name in server.ROLES:
            note = Path(conf["private_root"]) / (name + ".md")
            if not note.is_file() or note.is_symlink() or note.stat().st_nlink != 1:
                raise ValueError("独立角色目录需要四份独立的 Markdown 笔记，未能验证 " + note.name)
    if adapters:
        from extensions import register
        conf["adapters"]=register(adapters,conf)
    if state.is_relative_to(repo) or state.is_relative_to(inputs):
        raise ValueError("状态目录包含配置和每次交付的材料，请将它放在源码目录和共享资料目录以外。")
    if state in (Path.home(),Path.home()/".codex",Path.home()/".claude") or any(
            name in {".codex",".claude",".ssh",".aws"} for name in state.parts):
        raise ValueError("状态目录应是本项目独立目录。")
    project=state/"console"
    if any(repo.is_relative_to(p) or inputs.is_relative_to(p) for p in (project,state/"jobs",state/"worktrees")):
        raise ValueError("业务源码、需求资料和控制台/作业目录须独立。")
    config=state/"config.json"
    target = None
    if writeback_copy is not None:
        from writeback_target import copy_binding
        target = copy_binding(writeback_copy, state, conf)
    with server.assignment_lock():
        if config.exists():
            current=server.load_config()
            if server.binding(current)!=conf:
                raise ValueError("该状态目录已绑定另一份配置，请为不同项目使用独立的 --state 目录。")
            if target is not None and current.get("writeback_copy") != target:
                if project.exists() or "writeback_copy" in current:
                    raise ValueError("该控制台已登记写回目标。请为其他目标初始化独立的状态副本。")
                server.save_json(config, {**current, "writeback_copy": target})
        else:
            if target is not None:
                conf["writeback_copy"] = target
            conf["roles"]=server.default_roles(server.list_models())
            conf["coordinator_strategy"]=server.DEFAULT_STRATEGY
            server.save_json(config,conf)
        if headless:
            return {"workspace": str(repo), "state": str(state), "roles": server.load_config()["roles"]}
        project.mkdir(mode=0o700,parents=True,exist_ok=True)
        if not (project/".git").exists():
            env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
            env.update(GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
            subprocess.run(["git","-C",str(project),"init","-q","--template="],check=True,env=env)
        instructions=project/"AGENTS.md"
        expected=(HERE/"AGENTS.md").read_bytes()
        if instructions.is_symlink() or instructions.resolve()!=instructions:
            raise ValueError("console/AGENTS.md 已存在其他指令，请选择独立的状态目录。")
        installed = instructions.read_bytes() if instructions.exists() else None
        if installed is not None and installed!=expected and hashlib.sha256(installed).hexdigest() not in LEGACY_INSTRUCTIONS_SHA256:
            raise ValueError("console/AGENTS.md 已存在其他指令，请选择独立的状态目录。")
        dest=project/".codex"/"config.toml"
        dest.parent.mkdir(exist_ok=True)
        if dest.resolve()!=dest:
            raise ValueError("控制台配置路径包含符号链接。")
        old=dest.read_text(encoding="utf-8") if dest.exists() else ""
        env={"POLYFLOW_STATE":str(state)}
        # GUI sessions may have a shorter PATH than the terminal used to register the console.
        for flag,cli in (("ROLE_CODEX_BIN","codex"),("ROLE_CLAUDE_BIN","claude")):
            executable=shutil.which(cli)
            if executable:
                env[flag]=str(Path(executable).absolute())
        desired={"command":sys.executable,"args":["-I",str(HERE/"server.py")],
                 "startup_timeout_sec":20,"tool_timeout_sec":180,"env":env}
        previous=tomllib.loads(old).get("mcp_servers",{}).get("polyflow")
        if previous is not None and previous!=desired:
            raise ValueError("控制台已有指向其他服务或运行时的 polyflow 配置。")
        if previous is None:
            q=lambda x:json.dumps(x,ensure_ascii=False)
            body=f"[mcp_servers.polyflow]\ncommand = {q(desired['command'])}\nargs = {q(desired['args'])}\n"
            body+="startup_timeout_sec = 20\ntool_timeout_sec = 180\n[mcp_servers.polyflow.env]\n"
            body+="".join(f"{key} = {q(value)}\n" for key,value in env.items())
            content=old+("\n\n" if old else "")+body
            tomllib.loads(content)
            with dest.open("a",encoding="utf-8") as stream:
                stream.write(content[len(old):])
        if installed!=expected:
            with tempfile.NamedTemporaryFile(dir=project,delete=False) as draft:
                draft.write(expected)
            os.replace(draft.name,instructions)
    registered=server.load_config()
    return {"console":str(project),"config":str(config),"roles":registered["roles"],
            "coordinator_strategy":server.configured_strategy(registered),
            "next":"在 Codex 中打开并信任 console 目录，通过同一聊天发送需求和附件路径。"}


def register_android_gradle(profile_path):
    from android_bridge import validate_gradle_profile

    path = _existing(profile_path, directory=False)
    raw = path.read_bytes()
    if len(raw) > 16000:
        raise ValueError("Gradle 项目配置过大。")
    profile = json.loads(raw)
    with server.assignment_lock():
        conf = server.load_config()
        evidence = validate_gradle_profile(Path(conf["workspace"]), profile)
        server.save_json(server.state_dir()/"config.json", {**conf, "android_gradle":profile})
    return {"workspace":conf["workspace"], "profile_source":str(path),
            "profile_sha256":hashlib.sha256(raw).hexdigest(), "environment":evidence}


class _SelectWorkflow(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not server.DEFAULT_WORKFLOW:
            parser.error("一次派单只能指定一个 workflow。")
        setattr(namespace, self.dest, values)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version",action="version",version=runtime_version())
    parser.add_argument("--state",type=Path,help="本项目的独立状态目录")
    subs=parser.add_subparsers(dest="action",required=True)
    def cmd(name,aliases=()):
        p=subs.add_parser(name,aliases=aliases)
        p.add_argument("--state",type=Path,default=argparse.SUPPRESS)
        return p
    p=cmd("init")
    for k in ("workspace","input-root","standards","policy","private-root","writeback-copy"):
        p.add_argument("--"+k,type=Path)
    p.add_argument("--require-red",action="store_true")
    p.add_argument("--headless",action="store_true",help="只登记项目，供普通 Codex 聊天中的 Skill 使用。")
    p.add_argument("--adapter",type=Path,action="append",default=[],
                   help="登记操作者审核过的 Python 适配器绝对路径，可多次提供")
    cmd("models")
    cmd("roles")
    p=cmd("set-role-strategy")
    p.add_argument("role", choices=server.ROLES)
    p.add_argument("strategy")
    cmd("strategy")
    p=cmd("set-strategy")
    p.add_argument("strategy", choices=list(server.STRATEGIES))
    cmd("inspect")
    p=cmd("register-android-gradle")
    p.add_argument("profile",type=Path,help="操作者确认的离线 Android Gradle 项目配置 JSON")
    p=cmd("set",["set-roles"])
    p.add_argument("role",choices=server.ROLES)
    p.add_argument("backend")
    p.add_argument("model")
    fallback = p.add_mutually_exclusive_group()
    fallback.add_argument("--fallback-model", help="为新工单明确授权该岗位可用的另一个 Codex 模型。")
    fallback.add_argument("--clear-fallback", action="store_true", help="清除该岗位的备用模型授权。")
    p=cmd("run")
    p.add_argument("--workflow", choices=server.WORKFLOWS, action=_SelectWorkflow, default=server.DEFAULT_WORKFLOW,
                   help="普通工单默认 feature。bugfix 先复现再开发。impact-preview 只预览测试影响。")
    p.add_argument("--title",default="")
    p.add_argument("--file",action="append",default=[])
    p.add_argument("--request-id")
    p.add_argument("--subtask",action="append",help="按执行顺序重复提供，每项独立测试、提交和评审")
    p.add_argument("--subtask-concurrency",type=int,choices=(1,2),help="让协调者拆为两个独立子任务并合并终审")
    p.add_argument("--graph-concurrency",type=int,choices=(1,2),help="按依赖图调度，指定并发上限")
    p.add_argument("--android-module", help="Android 维护模块，例如 :feature:home")
    p.add_argument("--android-source", action="append", help="受控维护的生产文件相对路径，可重复")
    p.add_argument("--android-context", action="append", help="供岗位只读的相关源码路径，可重复")
    p=cmd("chat")
    p.add_argument("operation",choices=("on","off","status","start","answer","confirm-preview",
                                        "preview-copy","confirm-copy","retry-copy","repair-android",
                                        "resume-graph","resume-coordinator","continue-offline","roles","set-role-strategy"))
    p.add_argument("--graph-concurrency",type=int,choices=(1,2))
    p.add_argument("--workflow", choices=(*server.WORKFLOWS, "auto"), action=_SelectWorkflow, default=server.DEFAULT_WORKFLOW)
    p.add_argument("--role",choices=server.ROLES)
    p.add_argument("--strategy")
    p.add_argument("--title")
    p.add_argument("--request-id")
    p.add_argument("--file",action="append",default=[])
    p.add_argument("--question-id")
    p.add_argument("--answer")
    p.add_argument("--run-id",action="append",help="已展示的工单号。")
    p.add_argument("--preview-id",action="append",help="该次预览的完整标识。")
    p.add_argument("--approval-id",action="append",help="已展示的副本写回确认标识。")
    p.add_argument("--expected-attempt", type=int, action="append",
                   help="续办所依据的执行轮号。协调者、依赖图和副本回归重试必须传入，Android 终审续修默认 1。")
    p=cmd("resume-coordinator")
    p.add_argument("run_id")
    p.add_argument("--expected-attempt",required=True,type=int,action="append",
                   help="公开状态中已结束的协调者轮号 coordinator_attempt")
    p=cmd("resume-graph")
    p.add_argument("run_id")
    p.add_argument("--expected-attempt",required=True,type=int)
    for name in ("resume-android-batch", "resume-android-entry"):
        p=cmd(name)
        p.add_argument("run_id")
        p.add_argument("--pin-id")
        p.add_argument("--base-commit")
    p=cmd("resume-android-slice")
    p.add_argument("run_id")
    p.add_argument("--pin-id")
    p.add_argument("--base-commit")
    p.add_argument("--focus-id",help="已有合同中的验收编号，确认时需与预览一致。")
    p=cmd("resume-android-discovery")
    p.add_argument("run_id")
    p.add_argument("--base-commit")
    p.add_argument("--checkpoint-id")
    p=cmd("resume-android")
    p.add_argument("run_id")
    p.add_argument("--retry-of", type=int)
    p=cmd("status")
    p.add_argument("run_id")
    p.add_argument("--wait",type=int,default=0)
    p.add_argument("--step",type=int,help="查看一笔子任务提交的 Git 差异、测试和评审")
    p=cmd("usage")
    p.add_argument("run_id")
    p=cmd("answer")
    p.add_argument("run_id")
    p.add_argument("question_id")
    p.add_argument("answer")
    p=cmd("apply")
    p.add_argument("run_id")
    p.add_argument("--confirmed",action="store_true")
    for k in ("candidate-commit", "evidence-id", "review-commit", "candidate-id"):
        p.add_argument("--"+k)
    p=cmd("preview-change")
    p.add_argument("run_id")
    p=cmd("worktree")
    p.add_argument("run_id")
    p.add_argument("--key",required=True,help="本单内的工作树用途，例如 favorites-list")
    p=cmd("archive")
    p.add_argument("run_id")
    p.add_argument("--revision",required=True,help="包含本次交付的 Git 提交号或发布标签")
    p.add_argument("--confirmed",action="store_true",help="确认发布并清理预览中的任务材料")
    p.add_argument("--cleanup-manifest-sha256",help="副本版本单归档预览中的清单摘要")
    p.add_argument("--release-tag",help="副本版本单确认时一并核对的发布标签")
    args=parser.parse_args()
    if args.state is not None:
        os.environ["POLYFLOW_STATE"]=str(args.state.expanduser().resolve())
    try:
        if args.action=="init":
            result=init(args.workspace,args.input_root,args.standards,args.policy,args.require_red,args.adapter,
                        args.private_root,args.writeback_copy,headless=args.headless)
        elif args.action=="register-android-gradle":
            result=register_android_gradle(args.profile)
        elif args.action=="models":
            result=server.list_models()
        elif args.action=="roles":
            result=server.get_roles()
        elif args.action=="set-role-strategy":
            result=server.set_role_strategy(args.role,args.strategy)
        elif args.action=="strategy":
            result=server.get_coordinator_strategy()
        elif args.action=="set-strategy":
            result=server.set_coordinator_strategy(args.strategy)
        elif args.action=="inspect":
            result=server.inspect_project()
        elif args.action in {"set","set-roles"}:
            spec = {"backend":args.backend, "model":args.model}
            if args.clear_fallback or args.fallback_model is not None:
                spec["fallback_model"] = args.fallback_model
            result=server.set_roles({args.role:spec})
        elif args.action=="run":
            scope = None
            if args.android_source or args.android_module or args.android_context:
                scope = {"source_paths": args.android_source or [], "context_paths": args.android_context or []}
                if args.android_module:
                    scope["module"] = args.android_module
            result=server.start_job(args.title,args.file,args.request_id,args.subtask,args.subtask_concurrency,scope,
                                    workflow=args.workflow, graph_concurrency=args.graph_concurrency)
        elif args.action=="resume-graph":
            result=server.resume_graph(args.run_id, args.expected_attempt)
        elif args.action=="resume-coordinator":
            if len(args.expected_attempt) != 1 or args.expected_attempt[0] < 1:
                raise ValueError("重试协调者须提供一次 --expected-attempt，轮号须为正整数。")
            result=server.resume_coordinator(args.run_id, expected_attempt=args.expected_attempt[0])
        elif args.action=="resume-android-entry":
            result=server.resume_android_entry(args.run_id, args.pin_id, args.base_commit)
        elif args.action=="resume-android-batch":
            result=server.resume_android_batch(args.run_id, args.pin_id, args.base_commit)
        elif args.action=="resume-android-slice":
            result=server.resume_android_slice(args.run_id, args.pin_id, args.base_commit, args.focus_id)
        elif args.action=="resume-android-discovery":
            result=server.resume_android_discovery(args.run_id, args.checkpoint_id, args.base_commit)
        elif args.action=="resume-android":
            result=server.resume_android_repair(args.run_id,args.retry_of)
        elif args.action=="chat":
            from chat_session import (answer_bound_job, chat_id, confirm_bound_copy, confirm_bound_preview, continue_offline_job, control,
                                      dispatch_job, preview_bound_copy, resume_bound_coordinator, resume_bound_job,
                                      request_uuid, retry_bound_copy)
            identity=chat_id(os.environ.get("CODEX_THREAD_ID"))
            config=server.load_config()
            state=server.state_dir()
            if args.operation not in ("repair-android","continue-offline","resume-graph","resume-coordinator","retry-copy") and args.expected_attempt is not None:
                raise ValueError("只有 Android 续修、跨模块入口重验、协调者重试、依赖图重试和副本回归重试支持 --expected-attempt。")
            if len(args.expected_attempt or []) > 1:
                raise ValueError("只能提供一次 --expected-attempt。")
            attempt = args.expected_attempt[0] if args.expected_attempt else None
            if args.operation!="answer" and (args.question_id is not None or args.answer is not None):
                raise ValueError("只有答复支持问题编号和答复原话。")
            if args.operation!="confirm-preview" and args.preview_id:
                raise ValueError("只有确认预览支持 --preview-id。")
            if args.operation not in ("confirm-copy", "retry-copy") and args.approval_id:
                raise ValueError("只有确认写回副本和继续副本回归支持 --approval-id。")
            if args.operation not in ("confirm-preview", "preview-copy", "confirm-copy", "retry-copy",
                                      "resume-coordinator", "continue-offline") and args.run_id:
                raise ValueError("该聊天命令不支持 --run-id。")
            if args.operation!="start" and (args.title is not None or args.request_id is not None or args.file
                                             or args.workflow is not server.DEFAULT_WORKFLOW or args.graph_concurrency is not None):
                raise ValueError("只有派单支持 title、request_id、workflow、graph_concurrency 和附件。")
            if args.operation!="set-role-strategy" and (args.role is not None or args.strategy is not None):
                raise ValueError("只有设置岗位策略支持 --role 和 --strategy。")
            if args.operation=="roles":
                result=server.get_roles()
            elif args.operation=="set-role-strategy":
                if not control("chat_status",state,identity,server.status)["enabled"]:
                    raise ValueError("请先开启本聊天。")
                result=server.set_role_strategy(args.role,args.strategy)
            elif args.operation=="start":
                request_id = request_uuid(args.request_id)
                result=dispatch_job(state,identity,None,{"title":args.title or "", "files":args.file,
                    "request_id":f"codex-cli:{identity}:{request_id}",
                    "workflow":server.AUTO_DOCUMENT if args.workflow == "auto" else args.workflow,
                    "graph_concurrency":args.graph_concurrency},server.start_job)
            elif args.operation=="answer":
                result=answer_bound_job(state,identity,args.question_id,args.answer,server.answer_job)
            elif args.operation=="confirm-preview":
                if len(args.run_id or [])!=1 or len(args.preview_id or [])!=1:
                    raise ValueError("确认预览须各提供一次 --run-id 和 --preview-id。")
                result=confirm_bound_preview(state, identity, args.run_id[0], args.preview_id[0], server.confirm_preview)
            elif args.operation=="preview-copy":
                if len(args.run_id or [])!=1:
                    raise ValueError("查看改动须提供一次 --run-id。")
                result=preview_bound_copy(state, identity, args.run_id[0], server.preview_copy)
            elif args.operation in ("confirm-copy", "retry-copy"):
                if len(args.run_id or [])!=1 or len(args.approval_id or [])!=1:
                    raise ValueError("须各提供一次 --run-id 和 --approval-id。")
                if args.operation == "retry-copy":
                    if attempt is None:
                        raise ValueError("继续副本回归须提供一次 --expected-attempt。")
                    result=retry_bound_copy(state, identity, args.run_id[0], args.approval_id[0], attempt, server.retry_copy)
                else:
                    result=confirm_bound_copy(state, identity, args.run_id[0], args.approval_id[0], server.confirm_copy)
            elif args.operation=="resume-graph":
                result=resume_bound_job(state,identity,server.resume_graph,expected_attempt=attempt)
            elif args.operation=="resume-coordinator":
                if len(args.run_id or []) != 1 or attempt is None:
                    raise ValueError("重试协调者须各提供一次 --run-id 和 --expected-attempt。")
                result=resume_bound_coordinator(state,identity,args.run_id[0],attempt,server.resume_coordinator)
            elif args.operation=="continue-offline":
                if len(args.run_id or []) != 1:
                    raise ValueError("续办须提供一次原工单号。")
                result=continue_offline_job(state,identity,args.run_id[0],server.continue_android_offline,
                                            expected_attempt=attempt)
            elif args.operation=="repair-android":
                result=resume_bound_job(state,identity,server.resume_android_review,
                    expected_attempt=1 if attempt is None else attempt)
            else:
                result=control(f"chat_{args.operation}",state,identity,server.status,allow_preview_confirmation=True)
            result={**result,"chat_id":identity,"workspace":config["workspace"],"version":runtime_version()}
        elif args.action=="status":
            result=server.status(args.run_id,args.wait,args.step)
        elif args.action=="usage":
            result=server.get_usage(args.run_id)
        elif args.action=="answer":
            result=server.answer_job(args.run_id,args.question_id,args.answer)
        elif args.action=="preview-change":
            result=server.preview_change(args.run_id)
        elif args.action=="apply":
            result=server.apply_change(args.run_id,args.confirmed,args.candidate_commit,args.evidence_id,args.review_commit,args.candidate_id)
        elif args.action=="worktree":
            result=server.create_worktree(args.run_id,args.key)
        elif args.action=="archive":
            result=server.archive_job(args.run_id,args.revision,args.confirmed,
                                      cleanup_manifest_sha256=args.cleanup_manifest_sha256,release_tag=args.release_tag)
    except (ValueError,OSError,subprocess.SubprocessError,RuntimeError) as exc:
        parser.exit(1,str(exc)+"\n")
    print(json.dumps(result,ensure_ascii=False,indent=2))


if __name__=="__main__":
    main()
