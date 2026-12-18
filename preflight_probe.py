"""Check a discovered compatibility case before the first review or writeback."""
from pathlib import Path

import business_diagnosis
from common import WorkflowError, canonical
import copy_business
from typescript_trace import require


def _root(out, retry):
    out = Path(out).absolute()
    require(type(retry) is bool and out.resolve() == out and out.is_dir(), "写回前核对目录或轮次无效。")
    return out/("preflight-retry" if retry else "preflight-probe")


def check(runner, original, files, case, out, *, retry=False):
    """Both snapshots include the same new tests. Only the subject's source may change."""
    try:
        path = case["file"]
        require(files.keys() == original.keys() and files[path][1] == original[path][1]
                and {p for p in files if files[p] != original[p]} == {path},
                "写回前兼容核对仅允许指定的生产文件与旧版不同。")
        root = _root(out, retry)
        root.mkdir()

        def observe(name, snapshot, neutral=False):
            row = copy_business.run(runner, snapshot, root/name, neutral=neutral, case=case)
            copy_business.verify(snapshot, root/name, row, neutral=neutral, case=case)
            return row

        control = observe("control", original)
        require(control["status"] == "passed", "旧源码未通过补建的兼容用例，不能确认保留规则。")
        candidate = observe("candidate", files)
        observed = dict(control=control, candidate=candidate)
        failed = candidate["status"] == "failed"
        if failed:
            require(not retry, "返工后同一兼容用例仍未通过，停止送审。")
            for key, _, prior, neutral in business_diagnosis.EXPERIMENTS:
                if key not in observed:
                    observed[key] = observe(key, original if prior else files, neutral)
        receipt = dict(status="code" if failed else "passed", actual=candidate["actual"], case=case,
                       retry=retry, observed=observed)
        verify(out, receipt)
        return receipt
    except WorkflowError:
        raise
    except copy_business.INVALID as exc:
        raise WorkflowError("未能完成写回前的独立兼容核对。") from exc


def verify(out, receipt):
    """Re-read every observed return and verify the diagnosis without executing project code."""
    try:
        root = _root(out, receipt["retry"])
        rows = receipt["observed"]
        candidate, control = rows["candidate"], rows["control"]
        failed = candidate["status"] == "failed"
        expected = {"candidate":False, "control":False}
        if failed:
            expected.update({name:neutral for name, _, _, neutral in business_diagnosis.EXPERIMENTS})
        require(rows.keys() == expected.keys() and len({r["cwd"] for r in rows.values()}) == len(rows)
                and receipt["actual"] == candidate["actual"] and control["status"] == "passed"
                and receipt["status"] == ("code" if failed else "passed")
                and all(candidate[k] == control[k] for k in ("lock_sha256", "command", "spec",
                                                            "spec_sha256", "config_sha256"))
                and all(candidate[k] != control[k] for k in ("source_sha256", "snapshot_sha256")),
                "写回前的兼容用例、原版对照或候选凭据不一致。")
        for name, neutral in expected.items():
            row = rows[name]
            require(row["neutral"] is neutral and canonical(row["case"]) == canonical(receipt["case"]),
                    "写回前核对的用例或配置已改变。")
            copy_business.verify_record(root/name, row)
        if failed:
            require(not receipt["retry"] and business_diagnosis.classify(dict(rows, original_error=candidate)) == "code",
                    "不能排除配置干扰或结果不稳定，停止自动返工。")
        return True
    except WorkflowError:
        raise
    except copy_business.INVALID as exc:
        raise WorkflowError("无法核实写回前兼容核对的原始回执。") from exc
