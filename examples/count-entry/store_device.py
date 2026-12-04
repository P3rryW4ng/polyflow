"""Use the candidate's public writer and verify that the very same installed APK reads it after restart."""
import argparse
import json
from pathlib import Path
import shlex

import device
from device import ACTIVITY, CASES, DATA, PACKAGE, adb_cmd, fresh_emulator, load_evidence, now, read, require, save, sha

PROBE_PACKAGE = PACKAGE + ".test"
RUNNER = PROBE_PACKAGE + "/example.probe.StoreProbe"
ORDER = ("saved", "empty")


def returned_titles(raw):
    lines = raw.decode().splitlines()
    prefix = "INSTRUMENTATION_RESULT: titles="
    outputs = [json.loads(line[len(prefix):]) for line in lines if line.startswith(prefix)]
    require("INSTRUMENTATION_CODE: -1" in lines and len(outputs) == 1, "Store API probe failed.")
    return outputs[0]


def invoke(adb, method, titles=None):
    args = ["am", "instrument", "-w", "-e", "operation", method]
    if titles is not None:
        args += ["-e", "titles", json.dumps(titles, ensure_ascii=True, separators=(",", ":"))]
    return adb_cmd([*adb, "shell", shlex.join([*args, RUNNER])], timeout=90)


def observe(adb, out, scenario):
    folder = out / scenario
    folder.mkdir()
    titles = CASES[scenario]
    written = invoke(adb, "write", titles)
    (folder / "writer.txt").write_bytes(written)
    require(returned_titles(written) == titles, "Production writer did not round-trip all entries.")
    adb_cmd([*adb, "shell", "am", "force-stop", PACKAGE])
    reread = invoke(adb, "read")
    (folder / "reader.txt").write_bytes(reread)
    require(returned_titles(reread) == titles, "Persisted API result changed across processes.")
    (folder / "readback.json").write_bytes(adb_cmd([*adb, "exec-out", "run-as", PACKAGE, "cat", DATA]))
    device.launch_and_observe(adb, folder)
    return verified_scene(folder, scenario)


def verified_scene(folder, name):
    titles = CASES[name]
    written, reread = [(folder / fname).read_bytes() for fname in ("writer.txt", "reader.txt")]
    require(returned_titles(written) == returned_titles(reread) == titles, "Production API receipts do not match.")
    result = device.scene(folder, name, titles)
    require(result["passed"] and result["activity"] == ACTIVITY, "Launcher UI differs from the production store.")
    return {**result, "writer_sha256": sha(written), "reader_sha256": sha(reread),
            "stored_titles_after_restart": returned_titles(reread)}


def identity(green, repo, revision):
    tested = load_evidence(green, repo, revision)
    require(tested["passed"], "A passing launcher run is required for the additional writer check.")
    return {key: tested[key] for key in ("revision", "tree", "apk_sha256", "probe_apk_sha256", "suite_sha256")}


def load_store_evidence(out, green, repo, revision):
    out = Path(out)
    known = identity(green, repo, revision)
    record = read(out / "writer.json")
    require(all(record[k] == v for k, v in known.items()) and record["sdk"] == "35"
            and record["writer_suite_sha256"] == sha(Path(__file__).read_bytes()), "Store test inputs differ.")
    for pkg, key in ((PACKAGE, "apk_sha256"), (PROBE_PACKAGE, "probe_apk_sha256")):
        require((out / (pkg + ".sha256")).read_text().split()[0] == record["installed"][pkg] == known[key],
                "An installed APK differs from the green run.")
    require(record["order"] == list(ORDER) and record["scenarios"] == {
            name: verified_scene(out / name, name) for name in ORDER}, "Stored scenario evidence differs.")
    return record


def run(out, green, repo, revision):
    known = identity(green, repo, revision)
    out.mkdir(parents=True, exist_ok=False)
    tools = device._paths(repo, {"gradle_version": "8.13"})
    started = now()
    with fresh_emulator(tools[0]) as adb:
        adb_cmd([*adb, "shell", "input", "keyevent", "KEYCODE_WAKEUP"])
        adb_cmd([*adb, "shell", "wm", "dismiss-keyguard"])
        sdk = adb_cmd([*adb, "shell", "getprop", "ro.build.version.sdk"]).decode().strip()
        installed = {}
        for pkg, name, key in ((PACKAGE, "app-debug.apk", "apk_sha256"), (PROBE_PACKAGE, "probe.apk", "probe_apk_sha256")):
            adb_cmd([*adb, "install", "-t", green / name], timeout=120)
            path = adb_cmd([*adb, "shell", "pm", "path", pkg]).decode().strip()
            require(path.startswith("package:/data/app/") and path.endswith("/base.apk") and "\n" not in path, "Missing APK.")
            raw = adb_cmd([*adb, "shell", "sha256sum", path[8:]])
            (out / (pkg + ".sha256")).write_bytes(raw)
            installed[pkg] = raw.decode().split()[0]
            require(installed[pkg] == known[key], "Installed a different APK from the green run.")
        # Write populated, then clear it with the same API; never uninstall/reset between these steps.
        cases = {name: observe(adb, out, name) for name in ORDER}
    save(out / "writer.json", {**known, "installed": installed, "sdk": sdk, "order": list(ORDER),
         "writer_suite_sha256": sha(Path(__file__).read_bytes()), "scenarios": cases,
         "started_at": started, "finished_at": now()})
    return load_store_evidence(out, green, repo, revision)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("run", "verify"))
    for flag in ("repo", "green", "out"):
        parser.add_argument("--" + flag, type=Path, required=True)
    parser.add_argument("--revision", required=True)
    args = parser.parse_args()
    task = run if args.action == "run" else load_store_evidence
    print(json.dumps(task(args.out.resolve(), args.green.resolve(), args.repo.resolve(), args.revision),
                     ensure_ascii=False, indent=2))
