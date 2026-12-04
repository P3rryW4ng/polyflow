"""Have the isolated developer implement the source change after an observed launcher failure."""
import argparse
import fcntl
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(HERE.parent / "mixed-tabs")]
from common import DEV, canonical, git, materialize, read, save, sha
from review_device import receipt_ok
from rooms import Rooms
from workflow import DEV_GUIDE
from run import REQUEST, check, rev, verify_red
from device import load_evidence


MODEL = "gpt-6.2-sol"
SOURCE_DIR = "app/src/main/java/example/favorites/"
ALLOWED = {SOURCE_DIR + name for name in ("MainActivity.java", "FavoritesStore.java")}
STORE_API = ("示例没有账号/远端收藏服务，数据是当前 Android 用户拥有的本应用私有数据。"
             "提供 public final example.favorites.FavoritesStore，public FavoritesStore(Context context)，"
             "public List<String> readTitles() throws IOException 和 public void replaceTitles(List<String> titles) throws IOException。"
             "私有 files/favorites.json 存储 UTF-8 JSON 字符串数组；文件缺失为空，顺序、同名条目均保留。"
             "覆盖写入应原子提交；读取与写入保持一致；无法读取真实数据时勿写回默认数据。"
             "首页创建、恢复时读取真实数据并交给既有 HomePage。保留已有的按钮、导航和布局。")


def developer_materials(repo, base, red):
    paths = [SOURCE_DIR + n for n in ("MainActivity.java", "HomePage.java", "FavoritesList.java")]
    paths += ["app/src/main/AndroidManifest.xml", "app/build.gradle", "app/PUBLIC-API.md", "QUALITY.md"]
    sources = {path: git(repo, "show", base + ":" + path).stdout.decode() for path in paths}
    observations = {name: {"rows": s["visible_rows"], "tabs": s["tabs"]} for name, s in red["scenarios"].items()}
    packet = {"request": REQUEST, "role_contract": DEV_GUIDE, "base": base, "sources": sources,
            "team_standards": (ROOT / "standards.md").read_text(encoding="utf-8"),
            "public_store_contract": STORE_API, "owned_paths": sorted(ALLOWED),
            "red_observations": observations,
            "red_input_sizes": {"fresh": None, "empty": 0, "saved": 3},
            "delivery": "在规定路径交回完整的生产 Java 文件。保留原有首页行为与 Tab。不得添加界面、分享或只对测试生效的逻辑。"
                        "考虑 Activity 恢复或进程重启、数据源异常、空和重复条目。无需更改 HomePage 的既有计数实现。"}

    manifest = read(repo.parent / "manifest.json")
    if not manifest.get("prior_review"):
        return packet
    check(manifest["prior_review"] == "prior-review.json", "Unexpected prior review location.")
    prior = read(repo.parent / "prior-review.json")
    patch = (repo.parent / "prior-fix.patch").read_bytes()
    check(prior["base"] == base and prior["approved"] is False
          and prior["patch_sha256"] == sha(patch), "Rework must follow the rejected candidate.")
    with tempfile.TemporaryDirectory(prefix="count-entry-prior-") as directory:
        before = Path(directory) / "candidate"
        git(repo, "clone", "--no-local", "--quiet", "--no-checkout", "--", str(repo), str(before))
        git(before, "checkout", "--quiet", "--detach", base)
        git(before, "apply", "--index", "-", data=patch)
        check(git(before, "write-tree").stdout.decode().strip() == prior["tree"],
              "Previous patch does not reproduce the reviewed tree.")
        changed = git(before, "diff", "--cached", "--name-only", "-z", base).stdout.rstrip(b"\0").split(b"\0")
        check({p.decode() for p in changed} == ALLOWED, "Previous patch contains unexpected changes.")
        for path in sorted(ALLOWED):
            packet["sources"][path] = (before / path).read_text(encoding="utf-8")
    packet["prior_candidate_review"] = {k: prior[k] for k in
        ("commit", "tree", "patch_sha256", "reason", "checks", "standards_met", "test_brief")}
    packet["reviewed_production_patch"] = patch.decode("utf-8")
    packet["public_store_contract"] = STORE_API.replace(
        "首页创建、恢复时读取真实数据并交给既有 HomePage。", "打开首页时把真实收藏交给既有 HomePage。")
    packet["rework"] = ("以上 sources 是上一经过测试的候选。在它的基础上做满足原题的最小修复。"
                        "冷启动只加载一次；评审指出的恢复前台重复刷新不属于用户要求。"
                        "保留读写接口与界面，核对读取损坏和替换失败不会破坏之前的保存结果。"
                        "独立测试者负责补充执行证据。返回两个授权路径的完整生产源码，未变的文件保留原文。")
    return packet



def develop(root):
    from datetime import datetime, timezone
    manifest = read(root / "manifest.json")
    repo, base = root / "project", manifest["base"]
    check(manifest["request"] == REQUEST and rev(repo, base + "^{tree}") == manifest["baseline_tree"],
          "Developer baseline or request changed.")
    red = load_evidence(root / "red", repo, base)
    verify_red(red)
    docs = developer_materials(repo, base, red)
    folder = root / "developer"
    folder.mkdir(exist_ok=True)
    packet_id = sha(canonical(docs))
    with (folder / "developer.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = folder / "model.json"
        if not record.exists():
            rooms = Rooms(repo, {"developer": {"backend": "codex", "model": MODEL}})
            started = datetime.now(timezone.utc).isoformat()
            try:
                response = rooms.call("developer", docs, DEV)
            except Exception as error:
                failures = folder / "transport-failures.json"
                rows = read(failures) if failures.exists() else []
                rows.append({"model": MODEL, "started": started,
                             "finished": datetime.now(timezone.utc).isoformat(), "kind": type(error).__name__,
                             "reason": str(error), "usage": getattr(error, "usage", None)})
                save(failures, rows)
                raise
            save(record, {"input_sha256": packet_id, "base": base, "response": response, "calls": rooms.calls,
                          "started": started, "finished": datetime.now(timezone.utc).isoformat()})
        model = read(record)
        check(model["input_sha256"] == packet_id and model["base"] == base
              and len(model["calls"]) == 1, "A different developer request already used this directory.")
        receipt = model["calls"][0]["receipt"]
        check(receipt_ok(receipt, "developer", MODEL), "Developer isolation or model identity mismatch.")
        files = model["response"]["files"]
        check(len(files) == len(ALLOWED) and {f["path"] for f in files} == ALLOWED
              and all(isinstance(f["content"], str) and f["content"].strip() for f in files),
              "Developer delivery differs from the two authorized production paths.")
        with tempfile.TemporaryDirectory(prefix="count-entry-developer-") as scratch:
            checkout = Path(scratch) / "source"
            git(repo, "clone", "--no-local", "--quiet", "--no-checkout", "--", str(repo), str(checkout))
            git(checkout, "checkout", "--quiet", "--detach", base)
            materialize(checkout, {f["path"]: (f["content"].encode("utf-8"), False) for f in files})
            git(checkout, "add", "--", *sorted(ALLOWED))
            patch = git(checkout, "diff", "--cached", "--full-index", "--binary", "--no-renames", base, "--").stdout
            tree = git(checkout, "write-tree").stdout.decode().strip()
        check(patch and tree != manifest["baseline_tree"], "Developer delivered an empty patch.")
        (folder / "entry-fix.patch").write_bytes(patch)
        summary = {"role": "developer", "backend": receipt["backend"], "model": receipt["model"],
                   "base": base, "candidate_tree": tree, "patch_sha256": sha(patch),
                   "paths": sorted(ALLOWED), "input_sha256": packet_id, "red_apk_sha256": red["apk_sha256"],
                   "started": model["started"], "finished": model["finished"],
                   "usage": receipt.get("usage"), "environment_access": receipt["environment_access"],
                   "reachable_mcp_services": receipt["reachable_mcp_services"]}
        save(folder / "summary.json", summary)
    print("Developer candidate", tree, "patch", sha(patch))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    develop(parser.parse_args().output.resolve())
