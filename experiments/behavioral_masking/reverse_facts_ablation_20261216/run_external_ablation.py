"""Tier 2 Minimal Ablation: 12 unseen new_repo behavioral external deliveries.

Compares under identical fixed budget (ds/deepseek-flash, temperature=0, Top-10
single-pass planning, unified KEEP/CHANGE/READ 3-sentence format):
  - Arm A (control): Request + Production Diff + Intact Ranked Trajectory Pairs
  - Arm B (reverse_facts): Exact same Arm A inputs + pure-program Reverse Behavioral Facts
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import json
from pathlib import Path
import sys
import time

from eviweave import llm
from eviweave.agentic_construct import split_prod_patch_by_file
from eviweave.artifacts import write_json
from experiments.behavioral_masking.construct_projection_20261212.disclosure import redact
from experiments.behavioral_masking.ecgc_all_20261215.hybrid import deliveries
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs
from experiments.behavioral_masking.reverse_facts_ablation_20261216.reverse_facts import (
    REVERSE_PRIORITY_ADDENDUM,
    build_reverse_facts_packet,
    compact_diff_for_planner,
)

ROOT = Path(__file__).resolve().parents[3]

# Pre-registered 12 and 30 unseen new_repo behavioral deliveries across P/A/B/L
# and 5 languages (Go, Python, TypeScript, JavaScript, Rust).
EXT12 = [
    "7d23475a7d29609c",  # P, TS, valibot
    "59a1fe75c3b4c92d",  # A, Go, anko
    "44286c8f88379266",  # A, TS, cliffy
    "4f0cb02f7eaf1110",  # A, JS, katex
    "77b02e06b9349168",  # A, Go, tengo
    "1c870aaf01bfaaed",  # B, Py, kombu
    "39259ea12fd0ac5c",  # B, Py, mashumaro
    "16ccf27511c3f335",  # B, Rust, oxvg
    "f81087075f1d8207",  # B, Go, termenv
    "936842642d2a5c54",  # L, TS, happy-dom
    "9b67aceb08129876",  # L, Py, kombu
    "750ed4eb106a8f39",  # L, Go, expr
]

EXT30 = EXT12 + [
    "df172b7afe4f596e",  # A, Go, updo
    "10fabb62d6acaa5a",  # A, Go, kgateway
    "16ea80e29552b284",  # A, Py, textual
    "72042f04212c0737",  # A, Go, go-critic
    "840fd9a64f36de44",  # A, Py, gql
    "dd9c31b59c3ece68",  # A, Go, onedump
    "585a4042cd5f554c",  # B, Go, arcane
    "a35d4929c60b3674",  # B, Go, go-critic
    "0ea290ddd6322971",  # B, Go, opa
    "156ea234ddd92d55",  # B, Rust, oxvg
    "08066cb8cb11817a",  # B, Go, termenv
    "2ca3e3de6e3f99ae",  # B, Go, dasel
    "b9346c50eca181d0",  # B, Go, etree
    "0521c2ef80a60ea5",  # B, JS, katex
    "6488076e18f279f4",  # B, Go, kgateway
    "719929959d55e972",  # L, Go, kcp-go
    "b8b4ab7850aedbc0",  # L, TS, happy-dom
    "3aaea37c5f5548fe",  # L, Go, opa
]

PLANNER_SYSTEM = """Design up to 10 minimal public API distinguishing experiments for an implementation under development.
A combination gap is a distinction that the developer's validation trajectory left undecided: two plausible implementations (one correct, one subtly flawed) could agree on all prior checks yet disagree when conditions meet, are separated, omitted, or ordered differently at the same public observation.

Do NOT assume the submitted patch or prior assertions are correct.
Start from real working public calls and reads in the trajectory fragments. Keep the working setup and vary ONE minimal input, omission, combination, or ordering that could separate two interpretations at the same public read.
Cover distinct public behaviors, edge interactions, defaults/omissions, early-exit guards, and state transitions. Avoid redundant variants that were already jointly tested in the trajectory.

Return JSON only:
{"selected":[{"pairs":[1],"keep":"working public operation, setup, and fixed conditions","control":"concrete original baseline input","variant":"minimal distinguishing change of value, omission, combination, or order","read":"exact public output/side-effect to read on both, on which object, and when"}]}
Return 10 distinct experiments in priority order. No code, predictions, or bug verdicts. About 70 words per experiment."""


def _render_pairs(prior: list[dict], programs: list[dict], *, max_chars: int = 24000) -> tuple[list[dict], str]:
    prog_by_id = {p["id"]: p for p in programs if "id" in p}
    pairs_struct = []
    seen_fragments: dict[tuple[str, str], list[str]] = {}
    ordered_frags = []

    for idx, row in enumerate(prior[:10], 1):
        side_a = prog_by_id.get(row["A"])
        side_b = prog_by_id.get(row["B"])
        if not side_a or not side_b:
            continue
        pairs_struct.append({"rank": idx, "A": side_a, "B": side_b})
        for side, part in (("A", side_a), ("B", side_b)):
            key = (part.get("path", ""), part.get("text", ""))
            tag = f"P{idx}.{side}"
            if key not in seen_fragments:
                seen_fragments[key] = [tag]
                ordered_frags.append((key, part))
            else:
                seen_fragments[key].append(tag)

    blocks = []
    budget = max_chars
    for key, part in ordered_frags:
        tags = ", ".join(seen_fragments[key])
        header = f"=== {tags} | {part.get('kind', '')} | {part.get('path', '')} ==="
        body = part.get("text", "")
        if len(body) > 3500:
            body = body[:3500] + "\n[...truncated...]"
        chunk = header + "\n" + body
        if len(chunk) > budget and blocks:
            break
        blocks.append(chunk)
        budget -= len(chunk)
    return pairs_struct, "\n\n".join(blocks)


def _render_diff(patch_text: str, *, max_chars: int = 14000) -> str:
    prod = split_prod_patch_by_file(patch_text)
    if prod:
        joined = "\n\n".join(diff for _, diff in prod)
    else:
        joined = patch_text
    if len(joined) > max_chars:
        joined = joined[:max_chars] + "\n[...diff truncated...]"
    return joined


def _usage_stats(resp_path: Path) -> dict:
    if not resp_path.exists():
        return {"prompt": 0, "completion": 0, "reasoning": 0, "total": 0}
    raw = json.loads(resp_path.read_text())
    u = raw.get("usage") or {}
    details = u.get("completion_tokens_details") or {}
    return {
        "prompt": u.get("prompt_tokens", 0),
        "completion": u.get("completion_tokens", 0),
        "reasoning": details.get("reasoning_tokens", 0),
        "total": u.get("total_tokens", 0),
    }


def run_one(key: str, arm: str, case_meta: dict, out_root: Path) -> dict:
    args, _, obs = inputs(key, True)
    ws, programs, sites, prior, issue, sources = args
    patch_text = Path(case_meta["patch"]).read_text(errors="replace")
    pairs_struct, pairs_text = _render_pairs(prior, programs)
    diff_text = (
        compact_diff_for_planner(patch_text)
        if arm == "reverse_facts"
        else _render_diff(patch_text)
    )

    t_extract0 = time.monotonic()
    facts_pkt = build_reverse_facts_packet(
        patch_text, args, obs, pairs=pairs_struct, issue_text=issue
    )
    extract_sec = round(time.monotonic() - t_extract0, 3)

    dst = out_root / arm / key
    dst.mkdir(parents=True, exist_ok=True)
    if arm == "reverse_facts":
        write_json(dst / "reverse_facts.json", facts_pkt)

    parts = [
        "PUBLIC REQUEST\n" + issue,
        "SUBMITTED IMPLEMENTATION\n" + diff_text,
        "RANKED TRAJECTORY FRAGMENTS\n" + pairs_text,
    ]
    if arm == "reverse_facts" and facts_pkt["text"]:
        parts.append(
            "REVERSE BEHAVIORAL FACTS (program-extracted from diff + trajectory)\n"
            + facts_pkt["text"]
        )
    parts.append("PUBLIC REQUEST\n" + issue)
    user_prompt = redact("\n\n".join(parts))

    system_prompt = (
        PLANNER_SYSTEM + REVERSE_PRIORITY_ADDENDUM
        if arm == "reverse_facts"
        else PLANNER_SYSTEM
    )
    t0 = time.monotonic()
    error = ""
    selected = []
    try:
        parsed = llm.complete(
            system_prompt,
            user_prompt,
            dst,
            root=ROOT,
            model=llm.MODEL,
            timeout=300,
        )
        selected = parsed.get("selected") or []
        if not isinstance(selected, list) or not selected:
            error = "empty_selected"
    except Exception as exc:
        error = f"{type(exc).__name__}: {str(exc)[:160]}"
    llm_sec = round(time.monotonic() - t0, 3)
    usage = _usage_stats(dst / "response.json")
    write_json(dst / "selected.json", selected)
    return {
        "key": key,
        "task": case_meta["task"],
        "arm": arm,
        "extract_sec": extract_sec if arm == "reverse_facts" else 0.0,
        "llm_sec": llm_sec,
        "prompt_chars": len(user_prompt),
        "n_selected": len(selected),
        "prompt_tokens": usage["prompt"],
        "completion_tokens": usage["completion"],
        "reasoning_tokens": usage["reasoning"],
        "total_tokens": usage["total"],
        "error": error,
    }


def main():
    out_root = Path(sys.argv[1])
    cohort_name = sys.argv[2] if len(sys.argv) > 2 else "ext12"
    cohort = EXT30 if cohort_name == "ext30" else EXT12
    out_root.mkdir(parents=True, exist_ok=True)
    recs = deliveries()
    jobs = [(key, arm) for key in cohort for arm in ("control", "reverse_facts")]
    rows = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {
            pool.submit(run_one, key, arm, recs[key], out_root): (key, arm)
            for key, arm in jobs
        }
        for fut in as_completed(futs):
            r = fut.result()
            rows.append(r)
            print(
                f"[ext] {r['arm']:13s} {r['key']} {r['task'][:26]:26s} "
                f"n={r['n_selected']:2d} sec={r['llm_sec']:5.1f} "
                f"tok={r['total_tokens']:6d} (reas={r['reasoning_tokens']:5d}) err={r['error']}",
                flush=True,
            )

    rows.sort(key=lambda r: (cohort.index(r["key"]), r["arm"]))
    cols = list(rows[0].keys())
    with (out_root / "runs.tsv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, delimiter="\t")
        w.writeheader()
        w.writerows(rows)

    summary = {}
    for arm in ("control", "reverse_facts"):
        sub = [r for r in rows if r["arm"] == arm]
        summary[arm] = {
            "cases": len(sub),
            "ok": sum(1 for r in sub if not r["error"]),
            "avg_extract_sec": round(sum(r["extract_sec"] for r in sub) / len(sub), 3),
            "avg_llm_sec": round(sum(r["llm_sec"] for r in sub) / len(sub), 2),
            "sum_prompt_tokens": sum(r["prompt_tokens"] for r in sub),
            "sum_reasoning_tokens": sum(r["reasoning_tokens"] for r in sub),
            "sum_total_tokens": sum(r["total_tokens"] for r in sub),
            "avg_reasoning_tokens": round(sum(r["reasoning_tokens"] for r in sub) / len(sub), 1),
            "avg_total_tokens": round(sum(r["total_tokens"] for r in sub) / len(sub), 1),
        }
    write_json(out_root / "summary.json", summary)
    print("\n=== EXTERNAL 12 SUMMARY ===")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
