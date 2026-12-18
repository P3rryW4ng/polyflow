"""Reconcile the two execution clocks and one coordinator bill against real provider receipts."""
from datetime import datetime
from pathlib import Path
import argparse

from live_pair import MODELS, check, read, save, task_graph


def overlap(a, b, prefix=""):
    start, end = prefix+"started_at", prefix+"ended_at"
    left = max(datetime.fromisoformat(row[start]) for row in (a,b))
    right = min(datetime.fromisoformat(row[end]) for row in (a,b))
    return max(0, round((right-left).total_seconds()*1000,3))


def role_stats(stats):
    return {key: stats[key] for key in ("calls","elapsed_ms","input_tokens","output_tokens",
            "cached_input_tokens","total_tokens","known_tokens","missing_usage_calls","rework_calls")}


def reconcile(calls, raw, threads):
    by_instance = {(c["instance"], c["attempt"]):c for c in calls}
    for op in raw["calls"]:
        if op["status"] != "succeeded":
            continue
        call=by_instance[op["instance"],op["attempt"]]
        check(call["requested_model"] == call["model"] == MODELS[call["role"]], "Model changed")
        check(call["model_source"] == "thread/start.model" and call["reachable_mcp_services"]==0,
              "Unverified or connected provider")
        check(call["thread_sha256"] not in threads, "Context reused")
        threads.add(call["thread_sha256"])
        check(call.get("usage") == op.get("usage"), "Provider and worker token receipts disagree")


def summarize(root):
    plan = read(root/"plan.json")
    inputs = read(root/"inputs.json")
    threads = set()
    reconcile(plan["calls"],read(root/"plan-meter.json"),threads)
    common=role_stats(plan["usage"]["roles"]["coordinator"])
    check(common["calls"]==1, "Expected one coordinator")
    summary={"plan_digest":plan["plan_digest"],"baseline":inputs["base"],"models":MODELS,
             "coordinator":common,"planning_ms":plan["elapsed_ms"]}
    actual = [common]
    for name,limit in (("serial",1),("parallel",2)):
        folder=root/name
        record=read(folder/"result.json")
        result=record["result"]
        job=root/"state/jobs"/record["run_id"]
        raw=read(folder/"meter.json")
        usage=read(folder/"usage.json")
        total=role_stats(usage["total"])
        actual.append(total)
        check(result["base_commit"]==inputs["base"] and result["plan_digest"]==plan["plan_digest"]
              and result["split"]==plan["split"] and result["concurrency"]==limit, "Different input")
        first={}
        for task in result["split"]:
            path=job/"artifacts"/task["id"]/"branch.json"
            if path.exists():
                first[task["id"]]=read(path)
        calls = [call for node in first.values() for call in node["model_calls"]]
        calls += result["model_calls"] + result["resolution_calls"]
        if not result.get("recoveries"):
            reconcile(calls,raw,threads)
        roles={role:role_stats(row) for role,row in usage["roles"].items() if row["calls"]}
        check("coordinator" not in roles,"Unexpected second plan")
        roles["coordinator"]=common
        timeline=[dict(instance=op["instance"], offset_ms=round((op["started_ns"]-raw["started_ns"])/1e6,3),
                       duration_ms=op["elapsed_ms"], status=op["status"]) for op in raw["calls"]]
        elapsed=round(record["elapsed_ns"]/1e6,3)
        approved=result["status"]=="dual_subtasks_passed"
        reworks=result["rework_rounds"]
        retries=result["technical_retries"]
        nodes_passed=sum(n["status"]=="passed" for n in first.values())
        row=summary[name]=dict(run_id=job.name, status=result["status"], roles=roles, timeline=timeline,
             execution_ms=elapsed, comparable_ms=elapsed+plan["elapsed_ms"],
             execution_tokens=total["total_tokens"], comparable_tokens=None, first_pass_nodes=nodes_passed,
             first_pass_job=approved and nodes_passed==3 and not (reworks or retries or total["rework_calls"]),
             rework_rounds=reworks, technical_retries=retries, rework_calls=total["rework_calls"],
             branch_ms={k:round((datetime.fromisoformat(v["ended_at"])-datetime.fromisoformat(v["started_at"])).total_seconds()*1000,3)
                        for k,v in first.items()})
        if total["total_tokens"] is not None and common["total_tokens"] is not None:
            row["comparable_tokens"]=common["total_tokens"]+total["total_tokens"]
        if "B" in first and "C" in first:
            row["branches_overlap_ms"]=overlap(first["B"],first["C"])
            row["provider_overlap_ms"]=round(sum(overlap(b,c,"turn_")
                for b in first["B"]["model_calls"] for c in first["C"]["model_calls"]
                if "turn_started_at" in b and "turn_started_at" in c),3)
        if approved:
            task_graph.verify_delivery(job, inputs["config"], result)
            row["final_commit"]=result["final_commit"]
            row["regression_cases"]=result["final_regression"]["executed"]
            row["approved"]=result["review"]["approved"]
    summary.update(actual_calls=sum(part["calls"] for part in actual),verified_contexts=len(threads),
                   actual_known_tokens=sum(part["known_tokens"] for part in actual),
                   missing_usage=sum(part["missing_usage_calls"] for part in actual))
    return summary


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("root",type=Path)
    root=p.parse_args().root.resolve(strict=True)
    save(root/"metrics.json",summarize(root))
