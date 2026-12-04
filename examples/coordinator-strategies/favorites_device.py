"""Instrument the actual favorites candidate on a fresh, disposable Android 35 emulator."""
import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import shutil
import sys
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "mixed-tabs"))
from device_check import adb_cmd, assemble, fresh_emulator
from common import canonical, git, read, save, sha
from gradle_runner import _paths

PACKAGE = "example.polyflow.favorites"
TEST_PACKAGE = PACKAGE + ".test"
SCENARIOS = {"empty": [], "saved": ["Zeta", "Alpha", "Mango"]}
TABS = ["首页", "发现", "我的", "收藏"]


def require(ok, message):
    if not ok:
        raise ValueError(message)


@contextmanager
def candidate(root):
    repo = root / "project"
    base = read(root / "manifest.json")["base"]
    folder = root / "handoff/android"
    report = read(folder / "report.json")
    patch = (folder / "production.patch").read_bytes()
    full = patch + (folder / "tests.patch").read_bytes()
    require(full == (folder / "change.patch").read_bytes() and sha(full) == report["patch_sha256"]
            and report["base_commit"] == base, "开发补丁、首次交付或实验基线不符。")
    with tempfile.TemporaryDirectory(prefix="polyflow-favorites-probe-") as tmp:
        tree = Path(tmp).resolve() / "project"
        git(repo, "clone", "--local", "--no-checkout", "-q", "--", str(repo), str(tree))
        git(tree, "checkout", "--detach", "-q", base)
        git(tree, "apply", "--index", "-", data=patch)
        paths = git(tree, "diff", "--cached", "--name-only", "-z").stdout.rstrip(b"\0").decode().split("\0")
        require(sorted(paths) == sorted(report["changed_production"])
                and all(p.startswith("app/src/main/") for p in paths), "生产补丁越过本示例代码范围。")
        yield tree, {"base_commit": base, "production_patch_sha256": sha(patch),
                     "production_tree": git(tree, "write-tree").stdout.decode().strip()}


def fixtures():
    folder = HERE / "device-test"
    return {name: (folder / name).read_bytes() for name in ("FavoritesProbe.java", "instrumentation.gradle")}


def parse_observation(raw, key):
    lines = raw.decode().splitlines()
    reports = [json.loads(line[len("INSTRUMENTATION_RESULT: observation="):])
               for line in lines if line.startswith("INSTRUMENTATION_RESULT: observation=")]
    require("INSTRUMENTATION_CODE: -1" in lines and len(reports) == 1, "设备用例没有成功：" + raw.decode()[-800:])
    actual = reports[0]
    expected = SCENARIOS[key]
    require(actual["tab_order"] == TABS and actual["home_visible_rows"] == ["首页内容"] and actual["touch_target"] == "收藏"
            and actual["input_titles"] == expected and actual["visible_rows"] == expected
            and actual["adapter_count"] == len(expected) and actual["empty_visible"] is (not expected)
            and actual["empty_text"] == "暂无收藏", "设备实际观察与验收不符：" + str(actual))
    return actual


def load_evidence(experiment):
    root = Path(experiment).resolve(strict=True)
    out = root / "device"
    record = read(out / "evidence.json")
    with candidate(root) as (_, identity):
        require(all(record[k] == v for k, v in identity.items()), "设备记录对应其他生产版本。")
    require(sha(canonical(app_payload(out / "app-debug.apk"))) == record["app_payload_sha256"],
            "生产 APK 的程序、资源或 Manifest 与记录不同。")
    for filename, hash_key, installed_key in (("app-debug.apk", "apk_sha256", "installed_apk_sha256"),
                                               ("probe.apk", "test_apk_sha256", "installed_test_apk_sha256")):
        require(sha((out / filename).read_bytes()) == record[hash_key] == record[installed_key], "设备 APK 摘要不同。")
        with ZipFile(out / filename) as apk:
            contains_probe = any(b"Lexample/probe/FavoritesProbe;" in apk.read(name)
                                 for name in apk.namelist() if name.endswith(".dex"))
            require(contains_probe == (filename == "probe.apk"), "设备测试类未隔离在测试 APK 中。")
    require(record["sdk"] == "35" and {k: sha(v) for k, v in fixtures().items()} == record["test_fixture_sha256"],
            "模拟器版本或已运行测试工装不同。")
    log = (out / "assemble.log").read_bytes()
    require(sha(log) == record["build_log_sha256"] and b"BUILD SUCCESSFUL" in log
            and b":app:assembleDebugAndroidTest" in log and b":app:assembleDebug" in log, "构建日志不能证明两个 APK 的来源。")
    for key in SCENARIOS:
        raw = (out / (key + ".txt")).read_bytes()
        png = (out / (key + ".png")).read_bytes()
        require(png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 4000, "缺少设备截图。")
        require(record["scenarios"][key] == {**parse_observation(raw, key), "report_sha256":sha(raw), "screenshot_sha256":sha(png)},
                "设备输出、截图或公开观察不匹配。")
    return record


def installed_sha(adb, package):
    path = adb_cmd([*adb, "shell", "pm", "path", package]).decode().strip()
    require(path.startswith("package:") and "\n" not in path, "没有唯一的已安装 APK。")
    return adb_cmd([*adb, "shell", "sha256sum", path[8:]]).decode().split()[0]


def app_payload(apk):
    with ZipFile(apk) as package:
        return {name: sha(package.read(name)) for name in package.namelist()
                if not (name.upper().startswith("META-INF/") and
                        (name.upper().endswith((".SF", ".RSA", ".EC", ".DSA")) or name.upper() == "META-INF/MANIFEST.MF"))}


def run(experiment, modules_cache):
    root = Path(experiment).resolve(strict=True)
    out = root / "device"
    out.mkdir(exist_ok=False)
    with candidate(root) as (tree, identity):
        fixture = fixtures()
        source = tree / "app/src/androidTest/java/example/probe/FavoritesProbe.java"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(fixture["FavoritesProbe.java"])
        with (tree / "app/build.gradle").open("ab") as f:
            f.write(fixture["instrumentation.gradle"])
        config = {"gradle_version": "8.13"}
        if modules_cache:
            config["readonly_modules_cache"] = str(modules_cache)
        tools = _paths(tree, config)
        target = assemble(tree, tools, out)
        probe = tree / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
        shutil.copyfile(target, out / "app-debug.apk")
        shutil.copyfile(probe, out / "probe.apk")
    payload = app_payload(out / "app-debug.apk")
    previous = root / "device-first-capture/app-debug.apk"
    if previous.is_file():
        require(app_payload(previous) == payload, "补充截图的生产 APK 内容与首轮不同。")
    observed = {}
    with fresh_emulator(tools[0]) as adb:
        adb_cmd([*adb, "shell", "input", "keyevent", "KEYCODE_WAKEUP"])
        adb_cmd([*adb, "shell", "wm", "dismiss-keyguard"])
        for apk in ("app-debug.apk", "probe.apk"):
            adb_cmd([*adb, "install", "-t", out / apk], timeout=120)
        installed = {"installed_apk_sha256": installed_sha(adb, PACKAGE),
                     "installed_test_apk_sha256": installed_sha(adb, TEST_PACKAGE)}
        sdk = adb_cmd([*adb, "shell", "getprop", "ro.build.version.sdk"]).decode().strip()
        for key in SCENARIOS:
            raw = adb_cmd([*adb, "shell", "am", "instrument", "-w", "-e", "scenario", key,
                           TEST_PACKAGE + "/example.probe.FavoritesProbe"], timeout=90)
            (out / (key + ".txt")).write_bytes(raw)
            observation = parse_observation(raw, key)
            png = adb_cmd([*adb, "exec-out", "run-as", PACKAGE, "cat", "files/probe-" + key + ".png"])
            (out / (key + ".png")).write_bytes(png)
            observed[key] = {**observation, "report_sha256": sha(raw), "screenshot_sha256": sha(png)}
    record = {**identity, "sdk": sdk, **installed, "apk_sha256":sha((out / "app-debug.apk").read_bytes()),
              "app_payload_sha256":sha(canonical(payload)),
              "test_apk_sha256":sha((out / "probe.apk").read_bytes()), "scenarios":observed,
              "test_fixture_sha256":{k: sha(v) for k,v in fixture.items()},
              "build_log_sha256":sha((out / "assemble.log").read_bytes())}
    save(out / "evidence.json", record)
    return load_evidence(root)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="包含首次真实交付 handoff/ 的实验目录")
    parser.add_argument("--modules-cache", type=Path, help="可选：modules-2 离线依赖缓存")
    parser.add_argument("--verify", action="store_true", help="只核验已有证据")
    args = parser.parse_args()
    record = load_evidence(args.output) if args.verify else run(args.output, args.modules_cache)
    print(json.dumps(record, ensure_ascii=False, indent=2))
