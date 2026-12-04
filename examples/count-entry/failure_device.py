"""Verify read and write errors on the same launcher APK, using its existing production API probe."""
import argparse
import json
import re
import subprocess
from pathlib import Path

import device
from device import ACTIVITY, CASES, DATA, PACKAGE, adb_cmd, fresh_emulator, now, read, require, save, sha
from store_device import PROBE_PACKAGE, identity, invoke, returned_titles

BROKEN = b'["unterminated'
REPLACEMENT = ["新条目"]


def private_bytes(adb):
    return adb_cmd([*adb, "exec-out", "run-as", PACKAGE, "cat", DATA])


def mode(adb):
    bits = adb_cmd([*adb, "shell", "run-as", PACKAGE, "stat", "-c", "%a", "files"]).decode().strip()
    require(re.fullmatch(r"[0-7]{3,4}", bits), "Could not read app-directory permissions.")
    return bits


def reproduce(adb, out):
    corrupt = out / "corrupt_read"
    corrupt.mkdir()
    adb_cmd([*adb, "shell", "am", "force-stop", PACKAGE])
    adb_cmd([*adb, "shell", "run-as", PACKAGE, "mkdir", "-p", "files"])
    subprocess.run([*adb, "shell", "-T", "run-as " + PACKAGE + " sh -c 'cat > " + DATA + "'"],
                   input=BROKEN, capture_output=True, check=True, timeout=30)
    (corrupt / "before.bin").write_bytes(private_bytes(adb))
    (corrupt / "read.txt").write_bytes(invoke(adb, "read"))
    device.launch_and_observe(adb, corrupt)
    (corrupt / "after.bin").write_bytes(private_bytes(adb))

    failed = out / "failed_replace"
    failed.mkdir()
    (failed / "initial-write.txt").write_bytes(invoke(adb, "write", CASES["saved"]))
    (failed / "before.json").write_bytes(private_bytes(adb))
    original = mode(adb)
    try:
        adb_cmd([*adb, "shell", "run-as", PACKAGE, "chmod", "500", "files"])
        before_call = mode(adb)
        (failed / "replace.txt").write_bytes(invoke(adb, "write", REPLACEMENT))
        after_call = mode(adb)
    finally:
        adb_cmd([*adb, "shell", "run-as", PACKAGE, "chmod", original, "files"])
    save(failed / "permissions.json", {"original": original, "during": [before_call, after_call], "restored": mode(adb)})
    adb_cmd([*adb, "shell", "am", "force-stop", PACKAGE])
    (failed / "read-restart.txt").write_bytes(invoke(adb, "read"))
    device.launch_and_observe(adb, failed)
    (failed / "after.json").write_bytes(private_bytes(adb))


def failure_message(path):
    lines = path.read_text().splitlines()
    matches = [row.split("=", 1)[1] for row in lines if row.startswith("INSTRUMENTATION_RESULT: failure=")]
    # The unchanged StoreProbe exposes the invocation exception, not its nested Java cause.
    require(matches == ["java.lang.reflect.InvocationTargetException"] and "INSTRUMENTATION_CODE: 0" in lines
            and not any(row.startswith("INSTRUMENTATION_RESULT: titles=") for row in lines),
            "The production method did not report the expected failure.")
    return matches[0]


def launcher(folder):
    rows, tabs = device.visible((folder / "screen.xml").read_bytes())
    actual = device.foreground((folder / "foreground.txt").read_text())
    require(PACKAGE + "/" + ACTIVITY in (folder / "resolver.txt").read_text().splitlines()
            and "Status: ok" in (folder / "launch.txt").read_text() and tabs == ["首页"],
            "The same single-tab launcher must be available.")
    png = (folder / "screen.png").read_bytes()
    require(png.startswith(b"\x89PNG\r\n\x1a\n") and len(png) > 4000, "Missing device capture.")
    return {"activity": actual, "visible_rows": rows, "tabs": tabs,
            "xml_sha256": sha((folder / "screen.xml").read_bytes()), "png_sha256": sha(png)}


def findings(out):
    corrupt = out / "corrupt_read"
    c = launcher(corrupt)
    require((corrupt / "before.bin").read_bytes() == (corrupt / "after.bin").read_bytes() == BROKEN,
            "Reading or launching with malformed data overwrote the stored input.")
    c.update(operation="readTitles", error=failure_message(corrupt / "read.txt"), bytes_unchanged=True,
             malformed_bytes_sha256=sha(BROKEN))
    failed = out / "failed_replace"
    r = launcher(failed)
    states = read(failed / "permissions.json")
    require(states["during"] == ["500", "500"] and states["restored"] == states["original"]
            and int(states["original"], 8) & 0o200, "Write fault was not active throughout the operation.")
    prior = (failed / "before.json").read_bytes()
    titles = CASES["saved"]
    require(json.loads(prior) == titles and prior == (failed / "after.json").read_bytes()
            and returned_titles((failed / "initial-write.txt").read_bytes()) == titles
            and returned_titles((failed / "read-restart.txt").read_bytes()) == titles
            and r["visible_rows"] == ["首页内容", "已收藏 3 项"], "Previous favorites did not survive the failed write.")
    r.update(operation="replaceTitles", replacement=REPLACEMENT, error=failure_message(failed / "replace.txt"),
             bytes_unchanged=True, original_bytes_sha256=sha(prior), restored_titles_after_restart=titles,
             directory_mode_during_write="500")
    return {"corrupt_read": c, "failed_replace": r}


def load_failures(out, green, repo, revision):
    out = Path(out)
    known = identity(green, repo, revision)
    result = read(out / "failures.json")
    require(all(result[k] == v for k, v in known.items())
            and result["sdk"] == "35" and result["failure_suite_sha256"] == sha(Path(__file__).read_bytes()),
            "Failure evidence inputs differ.")
    for pkg, key in ((PACKAGE, "apk_sha256"), (PROBE_PACKAGE, "probe_apk_sha256")):
        require((out / (pkg + ".sha256")).read_text().split()[0] == known[key] == result["installed"][pkg],
                "Failure scenario used different APK bytes.")
    require(result["scenarios"] == findings(out), "Failure evidence differs from raw device receipts.")
    return result


def run(out, green, repo, revision):
    known = identity(green, repo, revision)
    out.mkdir(parents=True, exist_ok=False)
    started = now()
    sdk_path = device._paths(repo, {"gradle_version": "8.13"})[0]
    with fresh_emulator(sdk_path) as adb:
        sdk = adb_cmd([*adb, "shell", "getprop", "ro.build.version.sdk"]).decode().strip()
        adb_cmd([*adb, "shell", "input", "keyevent", "KEYCODE_WAKEUP"])
        adb_cmd([*adb, "shell", "wm", "dismiss-keyguard"])
        installed = {}
        for pkg, name, key in ((PACKAGE, "app-debug.apk", "apk_sha256"), (PROBE_PACKAGE, "probe.apk", "probe_apk_sha256")):
            adb_cmd([*adb, "install", "-t", green / name], timeout=120)
            path = adb_cmd([*adb, "shell", "pm", "path", pkg]).decode().strip()
            require(path.startswith("package:/data/app/") and path.endswith("/base.apk") and "\n" not in path, "Missing APK.")
            raw = adb_cmd([*adb, "shell", "sha256sum", path[8:]])
            (out / (pkg + ".sha256")).write_bytes(raw)
            installed[pkg] = raw.decode().split()[0]
            require(installed[pkg] == known[key], "Installed APK differs from the green run.")
        reproduce(adb, out)
    result = {**known, "sdk": sdk, "installed": installed, "scenarios": findings(out),
              "failure_suite_sha256": sha(Path(__file__).read_bytes()), "started_at": started, "finished_at": now()}
    save(out / "failures.json", result)
    return load_failures(out, green, repo, revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "verify"))
    for flag in ("repo", "green", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    task = run if args.action == "run" else load_failures
    print(json.dumps(task(args.out.resolve(), args.green.resolve(), args.repo.resolve(), args.revision), ensure_ascii=False, indent=2))
