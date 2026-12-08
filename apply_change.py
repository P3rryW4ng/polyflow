"""Explicitly apply an accepted patch to the same workspace without staging it."""
import fcntl
from pathlib import Path
import stat
from common import WorkflowError, git, read, safe_path, save, sha
from workspace import view


def apply_job(config,out):
    out=Path(out).resolve();folder=Path(config["workspace"]).resolve(strict=True)
    report=read(out/"report.json")
    if report.get("status")!="passed" or not report.get("evidence_passed") or not report.get("review_passed"):
        raise WorkflowError("只可写回已测试且评审通过的交付。")
    if report["workspace_id"]!=sha(str(folder).encode()):raise WorkflowError("作业属于另一个工作目录。")
    for name in ("contract.json","project.json","sources.json","standards.json","evidence.json","review.json","change.patch"):
        if sha((out/name).read_bytes())!=report["artifact_sha256"].get(name):raise WorkflowError("交付产物已改变，请重新派单。")
    for name in ("public-symbols.json","developer.patch","tester.patch","review-context.json"):
        if name in report["artifact_sha256"] and sha((out/name).read_bytes())!=report["artifact_sha256"][name]:
            raise WorkflowError("公开交付材料已改变，请重新派单。")
    frozen_rules=read(out/"standards.json")
    from common import HERE
    from policy import load_policy
    if (Path(config.get("standards",HERE/"standards.md")).read_text(encoding="utf-8")!=frozen_rules["user"]
            or load_policy(config)!=frozen_rules["machine_rules"]):
        raise WorkflowError("用户标准或硬性规则在派单后已改变，请重新验收。")
    execution=read(out/"evidence.json")
    if report["profile"]=="android-maintenance":
        from android_maintenance import validate_delivery
        validate_delivery(out,report)
    elif report["profile"]=="android":
        for row in execution["tasks"]:
            for phase in ("baseline","candidate"):
                if row.get(phase):
                    result=row[phase]
                    for name,digest in result["xml_sha256"].items():
                        xml=out/"android"/safe_path(result["artifact_dir"])/safe_path(name)
                        if xml.resolve()!=xml or sha(xml.read_bytes())!=digest: raise WorkflowError("JUnit 原始报告已改变。")
    else:
        for phase in ("baseline","candidate"):
            result=execution[phase]
            if artifact:=result.get("case_artifact"):
                raw=out/phase/safe_path(artifact)
                if raw.resolve()!=raw or sha(raw.read_bytes())!=result["case_artifact_sha256"]:
                    raise WorkflowError("测试用例的原始证据已改变。")
    patch=(out/"change.patch").read_bytes()
    review=read(out/"review.json")
    if (not review.get("approved") or not review.get("standards_met") or
        review.get("change_id")!=report["change_id"] or review.get("evidence_id")!=report["evidence_id"] or
        sha(patch)!=report["patch_sha256"]):raise WorkflowError("评审和补丁版本不一致。")
    expected=set(report["changed_sources"]+report["changed_tests"])
    if expected!=set(report["postimages"]):raise WorkflowError("交付文件清单不符。")
    def is_applied():
        for n,digest in report["postimages"].items():
            p=folder/safe_path(n)
            if p.resolve()!=p or not p.is_file() or sha(p.read_bytes())!=digest:return False
        return True
    is_repo=(folder/".git").exists()
    if is_repo:
        lockdir=Path(git(folder,"rev-parse","--absolute-git-dir").stdout.decode().strip())
    else:
        lockdir=out.parents[1]
    lockfile=lockdir/("polyflow-"+report["workspace_id"][:16]+".lock")
    with lockfile.open("a+b") as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        if is_repo and git(folder,"rev-parse","HEAD").stdout.decode().strip()!=report["base_commit"]:
            raise WorkflowError("工作区提交已经变化。")
        if (out/"applied.json").exists() or (out/"applying.json").exists():
            if is_applied():
                save(out/"applied.json",{"patch_sha256":sha(patch)})
                return {"status":"already_applied","files":sorted(expected)}
            if (out/"applied.json").exists():raise WorkflowError("已应用的文件后续发生变化，请重新派单。")
        with view(folder) as (source,base,kind):
            if base!=report["base_commit"] or kind!=report["workspace_type"]:raise WorkflowError("工作区基线已变化，请重新派单。")
            # --work-tree binds a non-Git folder without modifying its metadata.
            args=[] if is_repo else ["--git-dir="+str(source/".git"),"--work-tree="+str(folder)]
            for name in expected:
                p=folder/safe_path(name)
                if p.resolve()!=p:raise WorkflowError("写入路径含有符号链接。")
            stats=git(folder,*args,"apply","--numstat","-z","-",data=patch).stdout
            paths={safe_path(s.split(b"\t",2)[2].decode()) for s in stats.rstrip(b"\0").split(b"\0") if s}
            if paths!=expected:raise WorkflowError("实际补丁涉及未评审文件。")
            git(folder,*args,"apply","--check","-",data=patch)
            save(out/"applying.json",{"patch_sha256":sha(patch)})
            git(folder,*args,"apply","--whitespace=nowarn","-",data=patch)
            if not is_applied():raise WorkflowError("写回后的文件内容与所评审版本不一致。")
            save(out/"applied.json",{"patch_sha256":sha(patch)})
    return {"status":"applied","files":sorted(expected)}
