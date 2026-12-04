"""Rebuild the rejected homepage, capture RED, apply the fix, then verify the candidate."""
import argparse
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "adapters/android")]
from common import blobs, git, materialize, read, save, sha
from gradle_runner import run_gradle

HISTORY = "923982247d64cd7ece2ac76ffc23d836d2078b2d"
REQUEST = "打开首页时，有收藏就在「首页内容」下一行显示「已收藏 N 项」，每项计一次；没有收藏时只显示原来的一行。收藏来自示例本地持久库，只接读写接口，不加界面。"
JVM_SUITE = HERE / "checks/HomeFavoritesCountTest.java"
JVM_PATH = Path("app/src/test/java/example/favorites") / JVM_SUITE.name
TASK = {"gradle_task": ":app:testDebugUnitTest", "module_dir": "app", "gradle_version": "8.13"}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def rev(repo, obj):
    return git(repo, "rev-parse", "--verify", obj).stdout.decode().strip()


def commit(repo, title):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_DATE="2001-01-01T00:00:00Z", GIT_COMMITTER_DATE="2001-01-01T00:00:00Z")
    subprocess.run(["git", "-C", str(repo), "-c", "core.hooksPath=" + os.devnull,
                    "-c", "user.name=Polyflow Example", "-c", "user.email=fixture@example.invalid",
                    "commit", "-q", "-m", title], env=env, check=True)
    return rev(repo, "HEAD")


def prepare(root):
    check(not root.exists() or not any(root.iterdir()), "Choose a new experiment directory.")
    project = root / "project"
    project.mkdir(parents=True)
    fixture = rev(ROOT, HISTORY + ":examples/favorites/project")
    files = git(ROOT, "ls-tree", "-r", "--name-only", "-z", fixture).stdout.rstrip(b"\0").split(b"\0")
    materialize(project, blobs(ROOT, fixture, [p.decode() for p in files]))
    git(project, "init", "--template=", "-q", "-b", "main")
    git(project, "add", "-f", "--", ".")
    for file in ("examples/favorites-lifecycle/fixture.patch", "examples/scope-provenance/after-count.patch"):
        git(project, "apply", "--index", "-", data=git(ROOT, "show", HISTORY + ":" + file).stdout)
    base = commit(project, "Previously tested homepage with the hard-coded launcher input")
    tree = rev(project, "HEAD^{tree}")
    old = read(HERE.parent / "scope-provenance/observed.json")
    check(tree == old["count_navigation"]["after"]["production_tree"], "Previous count candidate tree differs.")
    save(root / "manifest.json", {"request": REQUEST, "base": base, "baseline_tree": tree})
    print("Baseline commit", base, "tree", tree, flush=True)


def restart(root, previous):
    from review import run as review, public_summary
    original = review(previous, verify_only=True)
    check(not original["approved"], "Rework requires a previous rejection.")
    summary = public_summary(original)
    summary.update(standards_met=original["review"]["standards_met"], test_brief=original["review"]["test_brief"])
    prepare(root)
    m = read(root / "manifest.json")
    check(m["base"] == summary["base"], "The old candidate belongs to another baseline.")
    patch_path = previous / "developer/entry-fix.patch"
    if not patch_path.exists():
        patch_path = HERE / "entry-fix.patch"
    patch = patch_path.read_bytes()
    check(sha(patch) == summary["patch_sha256"], "Prior candidate patch differs from its review.")
    (root / "prior-fix.patch").write_bytes(patch)
    save(root / "prior-review.json", summary)
    shutil.copytree(previous / "red", root / "red")
    save(root / "manifest.json", {**m, "prior_review": "prior-review.json"})


def verify_red(red):
    expected = ["首页内容", "已收藏 2 项"]
    scenes = red["scenarios"]
    check(not red["passed"] and set(scenes) == {"fresh", "empty", "saved"}
          and all(not v["passed"] and v["visible_rows"] == expected and v["tabs"] == ["首页"]
                  for v in scenes.values()), "RED must reproduce the fixed two-item count in the real launcher.")


def record_candidate(root):
    from device import load_evidence
    m = read(root / "manifest.json")
    project = root / "project"
    verify_red(load_evidence(root / "red", project, m["base"]))
    delivery = root / "developer/entry-fix.patch"
    mode = "live" if (root / "developer").exists() else "replay"
    patch = (delivery if mode == "live" else HERE / "entry-fix.patch").read_bytes()
    head = rev(project, "HEAD")
    if head == m["base"]:
        if not git(project, "status", "--porcelain").stdout:
            git(project, "apply", "--index", "-", data=patch)
        staged = git(project, "diff", "--cached", "--full-index", "--binary", m["base"]).stdout
        check(staged == patch and not git(project, "diff").stdout
              and not git(project, "ls-files", "--others", "--exclude-standard").stdout,
              "Candidate workspace does not match the developer patch.")
        head = commit(project, "Read homepage favorites from the application store")
    actual = git(project, "diff", "--full-index", "--binary", m["base"], head).stdout
    check(actual == patch and rev(project, "HEAD^") == m["base"]
          and not git(project, "status", "--porcelain").stdout, "Candidate differs from the delivery.")
    new = {"candidate": head, "candidate_tree": rev(project, "HEAD^{tree}"), "patch_sha256": sha(patch),
           "developer_mode": mode}
    check(all(key not in m or m[key] == value for key, value in new.items()),
          "A different candidate has already been recorded.")
    save(root / "manifest.json", {**m, **new})
    print("Candidate commit", head, "tree", new["candidate_tree"], flush=True)


def jvm(root):
    m = read(root / "manifest.json")
    out = root / "jvm"
    check(not out.exists(), "JVM evidence already exists.")
    with tempfile.TemporaryDirectory() as temp:
        source = Path(temp) / "candidate"
        git(root / "project", "clone", "--no-local", "-q", "--", str(root / "project"), str(source))
        git(source, "checkout", "-q", "--detach", m["candidate"])
        check(rev(source, "HEAD^{tree}") == m["candidate_tree"] and not (source/JVM_PATH).exists(),
              "JVM suite needs the exact candidate and an unused test path.")
        (source / JVM_PATH).write_bytes(JVM_SUITE.read_bytes())
        result = run_gradle(source, TASK, out)
    check(result["status"] == "passed" and result["executed"] == 5
          and result["skipped"] == result["failures"] == 0, "JVM regression failed.")
    save(out / "identity.json", {"candidate": m["candidate"], "candidate_tree": m["candidate_tree"],
                                 "test_source_sha256": sha(JVM_SUITE.read_bytes()),
                                 "gradle_sha256": sha((out / "gradle.json").read_bytes())})
    print("Five JVM regression checks passed.", flush=True)


def all_stages(root, live_developer):
    from device import run as exercise
    from store_device import run as exercise_store
    from review import run as review
    from failure_device import run as exercise_failures
    prepare(root)
    project = root / "project"
    manifest = read(root / "manifest.json")
    verify_red(exercise(project, manifest["base"], root / "red"))
    prior = read(HERE / "prior-review.json")
    check(prior["base"] == manifest["base"] and prior["approved"] is False
          and sha((HERE / "prior-fix.patch").read_bytes()) == prior["patch_sha256"],
          "The historical review and patch must match the baseline.")
    for name in ("prior-review.json", "prior-fix.patch"):
        shutil.copyfile(HERE / name, root / name)
    save(root / "manifest.json", {**manifest, "prior_review": "prior-review.json"})
    if live_developer:
        subprocess.run([sys.executable, "-B", str(HERE / "develop.py"), "--output", str(root)], check=True)
    record_candidate(root)
    candidate = read(root / "manifest.json")["candidate"]
    jvm(root)
    green = exercise(project, candidate, root / "green")
    check(green["passed"], "Candidate does not pass the launcher acceptance.")
    exercise_store(root / "writers", root / "green", project, candidate)
    exercise_failures(root / "failures", root / "green", project, candidate)
    check(review(root)["approved"], "Reviewer requested changes.")


def public_report(root):
    from review import run as review, public_summary
    from device import load_evidence
    from store_device import load_store_evidence
    from failure_device import load_failures
    m = read(root / "manifest.json")
    project = root / "project"
    checked = review(root, verify_only=True)
    check(checked["approved"], "An accepted delivery requires approval of the tested version.")
    def device_summary(path, revision):
        data = load_evidence(path, project, revision)
        return {"commit": data["revision"], "tree": data["tree"], "apk_sha256": data["apk_sha256"],
                "tester_sha256": data["suite_sha256"], "sdk": data["sdk"],
                "passed": data["passed"], "scenarios": data["scenarios"]}
    api = load_store_evidence(root / "writers", root / "green", project, m["candidate"])
    grade = read(root / "jvm/gradle.json")
    report = {"request": m["request"], "red": device_summary(root / "red", m["base"]),
            "green": device_summary(root / "green", m["candidate"]), "store_api": api["scenarios"],
            "jvm": {k: grade[k] for k in ("task", "status", "executed", "failures", "skipped")},
            "review": public_summary(checked)}
    if "prior_review" in m:
        prior = read(root / m["prior_review"])
        report["prior_review"] = {k: prior[k] for k in ("commit", "approved", "patch_sha256", "reason")}
        faults = load_failures(root / "failures", root / "green", project, m["candidate"])
        report["failure_paths"] = faults["scenarios"]
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["prepare", "restart", "candidate", "jvm", "live", "replay", "report"])
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--previous", type=Path, help="Existing rejected run used for restart.")
    p.add_argument("--check", type=Path, help="Compare freshly verified evidence to the published report.")
    args = p.parse_args()
    root = args.output.resolve()
    if args.action == "restart":
        if args.previous is None:
            p.error("restart requires --previous")
        restart(root, args.previous.resolve())
    elif args.action in ("live", "replay"):
        all_stages(root, live_developer=args.action == "live")
    elif args.action == "report":
        record = public_report(root)
        if args.check:
            check(record == read(args.check), "Public report differs from the original evidence.")
            if args.check.resolve() == HERE / "observed.json":
                check((HERE / "prior-review.json").read_bytes() == (root / "prior-review.json").read_bytes()
                      and sha((HERE / "prior-fix.patch").read_bytes()) == record["prior_review"]["patch_sha256"],
                      "Published first attempt differs from the rejection used for rework.")
                check(sha((HERE / "entry-fix.patch").read_bytes()) == record["review"]["patch_sha256"],
                      "Published fix differs from the reviewed production patch.")
                for stage, case in (("red", "empty"), ("green", "empty"), ("green", "saved")):
                    image = HERE / "screens" / f"{stage}-{case}.png"
                    check(sha(image.read_bytes()) == record[stage]["scenarios"][case]["png_sha256"],
                          f"Published screenshot differs from the {stage}/{case} device observation.")
            print("Verified launcher observations, production store, JVM regression and bound review.")
        else:
            print(json.dumps(record, ensure_ascii=False, indent=2))
    else:
        {"prepare": prepare, "candidate": record_candidate, "jvm": jvm}[args.action](root)


if __name__ == "__main__":
    main()
