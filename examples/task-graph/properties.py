"""Freeze integer input plans, ask isolated testers, then seal without reading the exam."""
import argparse
from pathlib import Path
from time import perf_counter_ns

from transfer import NEW, MODES, WorkflowError, digest, dispatch, manifest, prepare, read, save
from property_testing import bind_cases, integer_cases, property_request

PROPERTY = "generated-v1"
ORDER = (("serial", NEW), ("serial", PROPERTY), ("parallel", PROPERTY), ("parallel", NEW))
SEEDS = (20261215, 20261216, 20261217)


def plans():
    # The sole disclosed gap in transfer.prepare is listing(3).
    return [dict(seed=s, values=list(integer_cases(s, maximum=1023, budget=96, examples=(3,))))
            for s in SEEDS]


def run(root, out, exam_sha):
    inputs, groups, config = prepare(root, out, exam_sha, order=ORDER, strategies=(NEW,))
    start = perf_counter_ns()
    batches = plans()
    generation_ns = perf_counter_ns() - start
    requests = {mode: property_request(request) for mode, request in inputs.items()}
    design = read(out/"design.json")
    design.update(data=batches, generation_ns=generation_ns, primary_seed=SEEDS[0],
                  generated_requests={mode: digest(req) for mode, req in requests.items()},
                  repeats=3, controls=5, evaluation="primary seed only; other seeds are sensitivity runs")
    save(out/"design.json", design)
    threads = set()
    for mode, arm in ORDER:
        folder = out/mode/arm
        generated = arm == PROPERTY
        request = requests[mode] if generated else inputs[mode]
        values = batches[0]["values"] if generated else None
        usage = dispatch(root, folder, groups[mode], config, request, NEW, threads, values=values)
        if generated:
            # Freeze ALL alternate tests before examining the first outcome.
            template = read(folder/"template.json")
            for batch in batches:
                response = bind_cases(template, batch["values"])
                if batch == batches[0] and response != read(folder/"response.json"):
                    raise WorkflowError("首批属性用例与补测不一致。")
                save(folder/"batches"/f"{batch['seed']}.json", response)
        print(mode, arm, usage["elapsed_ms"], usage["total_tokens"])
    save(out/"seal.json", manifest(out))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("exam_sha256")
    args = parser.parse_args()
    run(args.root.resolve(strict=True), args.out.resolve(), args.exam_sha256)
