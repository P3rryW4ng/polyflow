"""Build a pinned Android revision and read the real launcher UI on a disposable emulator."""
import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mixed-tabs"))
from device_check import adb_cmd, assemble, fresh_emulator
from common import canonical, git, read, save, sha
from gradle_runner import _paths

PACKAGE = "example.polyflow.favorites"
ACTIVITY = "example.favorites.MainActivity"
DATA = "files/favorites.json"
CASES = {"fresh": None, "empty": [], "saved": ["浮桥", "夜行", "浮桥"]}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def suite_digest():
    root = HERE.parents[1]
    files = [Path(__file__), HERE.parent / "mixed-tabs/device_check.py", root / "adapters/android/gradle_runner.py",
             HERE / "StoreProbe.java", HERE / "instrumentation.gradle"]
    return sha(canonical({f.name: sha(f.read_bytes()) for f in files}))


def revision_identity(repo, revision):
    commit = git(repo, "rev-parse", "--verify", revision + "^{commit}").stdout.decode().strip()
    tree = git(repo, "rev-parse", commit + "^{tree}").stdout.decode().strip()
    return commit, tree


def assert_store(adb, data):
    if data is None:
        adb_cmd([*adb, "shell", "run-as", PACKAGE, "test", "!", "-e", DATA])
        return
    # Only the constant application-private destination goes through the device shell.
    # Input JSON travels over stdin rather than being interpreted as a command.
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    adb_cmd([*adb, "shell", "run-as", PACKAGE, "mkdir", "-p", "files"])
    remote = "run-as " + PACKAGE + " sh -c 'cat > " + DATA + "'"
    subprocess.run([*adb, "shell", "-T", remote], input=body, capture_output=True, check=True, timeout=30)
    readback = adb_cmd([*adb, "exec-out", "run-as", PACKAGE, "cat", DATA])
    require(readback == body, "Device did not persist the requested fixture.")
    return readback


def foreground(raw):
    match = re.search(r"(?:topResumedActivity|mResumedActivity)[^\n]*?"
                      + re.escape(PACKAGE) + r"/([.\w]+)", raw)
    require(match and match[1] == ACTIVITY, "A different activity is in the foreground.")
    return match[1]


def visible(xml):
    root = ElementTree.fromstring(xml)
    app = [n for n in root.iter("node") if n.get("package") == PACKAGE]
    lists = [n for n in app if n.get("class") == "android.widget.ListView"]
    require(len(lists) == 1, "Cannot identify the displayed home list.")
    rows = [n.get("text") for n in lists[0].iter("node") if n.get("text")]
    # Account for all labeled controls outside the list; do not filter by expected titles.
    body = set(lists[0].iter("node"))
    tabs = [n.get("text") for n in app if n not in body and n.get("text")
            and (n.get("class") == "android.widget.Button" or n.get("clickable") == "true")]
    require(rows and tabs, "Home UI has not finished rendering.")
    return rows, tabs


def capture(adb, folder, name, titles):
    folder.mkdir()
    require(adb_cmd([*adb, "shell", "pm", "clear", PACKAGE]).strip() == b"Success", "Could not reset test app.")
    seed = assert_store(adb, titles)
    if seed is not None:
        (folder / "readback.json").write_bytes(seed)
    launch_and_observe(adb, folder)
    return scene(folder, name, titles)


def launch_and_observe(adb, folder):
    adb_cmd([*adb, "shell", "am", "force-stop", PACKAGE])
    action = ["-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER"]
    resolve = adb_cmd([*adb, "shell", "cmd", "package", "resolve-activity", "--brief", *action, PACKAGE])
    (folder / "resolver.txt").write_bytes(resolve)
    launchable = PACKAGE + "/" + ACTIVITY
    require(launchable in resolve.decode().splitlines(), "Package manager did not resolve MainActivity as the launcher.")
    launch = subprocess.run([*adb, "shell", "am", "start", "-W", *action, "-n", launchable],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
    (folder / "launch.txt").write_bytes(launch.stdout)
    require(launch.returncode == 0, "Launcher could not start: " + launch.stdout.decode())
    for attempt in range(5):
        adb_cmd([*adb, "shell", "uiautomator", "dump", "/sdcard/count-entry.xml"])
        xml = adb_cmd([*adb, "exec-out", "cat", "/sdcard/count-entry.xml"])
        try:
            visible(xml)
            break
        except (ValueError, ElementTree.ParseError):
            if attempt == 4:
                raise
            time.sleep(1)
    (folder / "screen.xml").write_bytes(xml)
    (folder / "screen.png").write_bytes(adb_cmd([*adb, "exec-out", "screencap", "-p"]))
    (folder / "foreground.txt").write_bytes(adb_cmd([*adb, "shell", "dumpsys", "activity", "activities"]))


def scene(folder, name, titles):
    xml = (folder / "screen.xml").read_bytes()
    png = (folder / "screen.png").read_bytes()
    launch = (folder / "launch.txt").read_text()
    resumed = (folder / "foreground.txt").read_text()
    require(PACKAGE + "/" + ACTIVITY in (folder / "resolver.txt").read_text().splitlines(),
            "Saved package manager response points to another launcher.")
    require("Status: ok" in launch and ACTIVITY in launch, "The launcher did not start the expected activity.")
    require(png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 4000, "Missing emulator screenshot.")
    saved = folder / "readback.json"
    require((not saved.exists()) if titles is None else (read(saved) == titles), "Stored input evidence differs.")
    rows, tabs = visible(xml)
    expected = ["首页内容"] + (["已收藏 " + str(len(titles)) + " 项"] if titles else [])
    return {"seed_titles": titles, "activity": foreground(resumed), "visible_rows": rows, "tabs": tabs,
            "passed": tabs == ["首页"] and rows == expected, "xml_sha256": sha(xml), "png_sha256": sha(png),
            "storage_sha256": sha(saved.read_bytes()) if saved.exists() else None}


def load_evidence(out, repo, revision):
    out = Path(out)
    data = read(out / "device.json")
    commit, tree = revision_identity(repo, revision)
    require((data["revision"], data["tree"]) == (commit, tree), "Evidence is for another source revision.")
    require(data["suite_sha256"] == suite_digest(), "Acceptance program changed since the device run.")
    apk_sha = sha((out / "app-debug.apk").read_bytes())
    require(apk_sha == data["apk_sha256"] == data["installed_apk_sha256"]
            == (out / "installed.sha256").read_text().split()[0], "Built, installed and reported APK must match.")
    require(data["probe_apk_sha256"] == sha((out / "probe.apk").read_bytes()), "Test APK differs.")
    for name in ("app-debug.apk", "probe.apk"):
        with ZipFile(out / name) as apk:
            has_probe = any(b"Lexample/probe/StoreProbe;" in apk.read(blob) for blob in apk.namelist() if blob.endswith(".dex"))
            require(has_probe == (name == "probe.apk"), "The probe must exist exclusively in the test APK.")
    log = (out / "assemble.log").read_bytes()
    require(sha(log) == data["build_log_sha256"] and b"BUILD SUCCESSFUL" in log
            and b":app:assembleDebug" in log and data["sdk"] == "35", "Missing successful APK build or SDK evidence.")
    states = {key: scene(out / key, key, titles) for key, titles in CASES.items()}
    require(states == data["scenarios"] and all(s["passed"] for s in states.values()) == data["passed"],
            "Reported outcome differs from device observations.")
    return data


def run(repo, revision, out):
    commit, tree = revision_identity(repo, revision)
    out.mkdir(parents=True, exist_ok=False)
    started = now()
    with tempfile.TemporaryDirectory(prefix="count-entry-build-") as tmp:
        checkout = Path(tmp).resolve() / "project"
        git(repo, "clone", "--no-local", "--no-checkout", "--quiet", "--", str(repo), str(checkout))
        git(checkout, "checkout", "--detach", "--quiet", commit)
        require(not git(checkout, "status", "--porcelain").stdout and revision_identity(checkout, "HEAD") == (commit, tree),
                "Build checkout differs from frozen source.")
        probe_source = checkout / "app/src/androidTest/java/example/probe/StoreProbe.java"
        require(not probe_source.exists(), "Test probe source collides with a project file.")
        probe_source.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(HERE / "StoreProbe.java", probe_source)
        with (checkout / "app/build.gradle").open("ab") as script:
            script.write((HERE / "instrumentation.gradle").read_bytes())
        tools = _paths(checkout, {"gradle_version": "8.13"})
        shutil.copyfile(assemble(checkout, tools, out), out / "app-debug.apk")
        shutil.copyfile(checkout / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk", out / "probe.apk")
    apk_sha = sha((out / "app-debug.apk").read_bytes())
    with fresh_emulator(tools[0]) as adb:
        adb_cmd([*adb, "shell", "input", "keyevent", "KEYCODE_WAKEUP"])
        adb_cmd([*adb, "shell", "wm", "dismiss-keyguard"])
        adb_cmd([*adb, "install", "-t", out / "app-debug.apk"], timeout=120)
        sdk = adb_cmd([*adb, "shell", "getprop", "ro.build.version.sdk"]).decode().strip()
        path = adb_cmd([*adb, "shell", "pm", "path", PACKAGE]).decode().strip()
        require(path.startswith("package:/data/app/") and path.endswith("/base.apk") and "\n" not in path, "Unexpected package.")
        installed = adb_cmd([*adb, "shell", "sha256sum", path[8:]])
        (out / "installed.sha256").write_bytes(installed)
        require(installed.decode().split()[0] == apk_sha, "Installed APK differs from the tested build.")
        cases = {k: capture(adb, out / k, k, v) for k, v in CASES.items()}
    data = {"revision": commit, "tree": tree, "apk_sha256": apk_sha, "installed_apk_sha256": apk_sha,
            "suite_sha256": suite_digest(), "sdk": sdk, "started_at": started, "finished_at": now(),
            "build_log_sha256": sha((out / "assemble.log").read_bytes()), "probe_apk_sha256": sha((out / "probe.apk").read_bytes()),
            "scenarios": cases,
            "passed": all(v["passed"] for v in cases.values())}
    save(out / "device.json", data)
    return load_evidence(out, repo, revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "verify"))
    parser.add_argument("--repo", required=True, type=Path, help="Frozen Android project Git repository.")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--out", required=True, type=Path, help="Fresh device evidence directory for run, or existing for verify.")
    args = parser.parse_args()
    result = (run(args.repo.resolve(), args.revision, args.out.resolve()) if args.action == "run"
              else load_evidence(args.out, args.repo, args.revision))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if result["passed"] else 1)
