"""Post-hoc minimal edits of five missed scenarios on frozen D/R checkpoints."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from eviweave.execution import run_in_checkpoint
from eviweave.probe import select_probe_event
from research.v6_host_graft_20261206.exp_runtime import read_slot_result

V = Path("results/behavioral_masking/20261211_v121_refactored_all37_xmcp_dsflash_r01")
PROBES = (
    "04_S040-S3_get_projection_matches_flush",
    "06_S046-S3_using_init_and_pattern_error",
    "03_S062-S3_mux_end_to_end_stats_isolati",
    "05_S072-S3_deep_causes_sanitized_messag",
    "04_S083-S3_adapters_abort_suppression",
)


def edit(code, old, new):
    assert code.count(old) == 1, old
    return code.replace(old, new)


def variants(sid, code):
    if sid == "S040":
        code = edit(
            code,
            "const Count = trait({ value: 0 });",
            "const Count = trait({ value: 0, extra: 7 });",
        )
        yield "empty", code
        for label, fields in [("partial", "value: 5"), ("full", "value: 5, extra: 7")]:
            yield (
                label,
                edit(
                    code,
                    "world.deferred.add(e, Count);",
                    "world.deferred.add(e, Count({ " + fields + " }));",
                ),
            )
    elif sid == "S046":
        yield "object", code
        yield "array", edit(code, "using { a } = obj;", "using [a] = obj;")
        yield "name", edit(code, "using { a } = obj;", "using a = obj;")
    elif sid == "S062":
        yield "small", code
        yield (
            "large",
            edit(
                code, "m1.open_channel(1, timeout=5)", "m1.open_channel(300, timeout=5)"
            ),
        )
    elif sid == "S072":
        yield "deep", code
        yield "direct", edit(code, "includeCauses: 'deep'", "includeCauses: 'direct'")
    elif sid == "S083":
        start = code.index("    jasmineTestem.aborted = true;")
        end = code.index("    const jasmineAfterAbort", start)
        lines = code[start:end].splitlines()
        assert len(lines) == 5
        observed = "    const counts = [];\n"
        for line in lines:
            observed += (
                line
                + "\n    counts.push(countEvents(jasmineEmitted, 'all-test-results'));\n"
            )
        yield (
            "snapshots",
            edit(
                code[:start] + observed + code[end:],
                "jasmine2: {",
                "jasmine2: { counts,",
            ),
        )


def run(job):
    case, variant, side, path, test = job
    plan = read_json(path)
    receipt = run_in_checkpoint(
        plan["checkpoint"],
        plan["command"],
        test.parent / side,
        workdir=plan["workdir"],
        env=plan["env"],
        timeout=plan["timeout"],
        build_commands=plan["build_commands"],
        files=[(test, plan["files"][0]["destination"])],
    )
    event, reason, _ = select_probe_event(read_slot_result(receipt))
    print(case, variant, side, reason, flush=True)
    return {
        "case": case,
        "variant": variant,
        "side": side,
        "reason": reason,
        "event": event,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    jobs = []
    for probe in PROBES:
        cid = probe.split("_", 1)[1]
        sid = cid[:4]
        archived = V / "cases" / sid / "agentic_construct/exec" / probe
        plans = {
            "D": archived / "native_delivered/plan.json",
            "R": V / "post_freeze_reference" / sid / cid / "native_reference/plan.json",
        }
        for variant, code in variants(sid, (archived / "probe_run.txt").read_text()):
            test = out / sid / variant / "probe_run.txt"
            test.parent.mkdir(parents=True)
            test.write_text(code)
            for side, plan in plans.items():
                jobs.append((sid, variant, side, plan, test))
    with ThreadPoolExecutor(max_workers=4) as pool:
        write_json(out / "observations.json", list(pool.map(run, jobs)))


if __name__ == "__main__":
    main()
