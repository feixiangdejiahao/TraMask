#!/usr/bin/env python3
"""Two explicitly planned draws per task, temperature zero, no retries."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from eviweave.artifacts import read_json, write_json
from eviweave.llm import MODEL, complete
from eviweave.retrieval import QUERY_PROMPT, QUERY_SYSTEM

FR = ROOT / 'results/behavioral_masking/20261026_fragment_reuse_n88_r01'
OUT = ROOT / 'results/behavioral_masking/20261102_step_d_selectivity_n88_r01'


def run(job):
    task, sid, draw, compact = job
    issue = (FR / 'public_inputs' / sid / 'issue.md').read_text()
    target = OUT / ('llm_compact' if compact else 'llm_external') / task / str(draw)
    complete(QUERY_SYSTEM, QUERY_PROMPT + issue, target, root=ROOT, thinking=not compact)
    usage = read_json(target / 'usage.json')
    return {'task': task, 'draw': draw, 'case': sid, **usage}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--single', action='store_true')
    parser.add_argument('--remaining', action='store_true')
    parser.add_argument('--compact-pilot', action='store_true')
    args = parser.parse_args()
    tasks = {}
    for c in read_json(FR / 'cases.json')['cases']:
        tasks.setdefault(c['task'], c['screen_id'])
    ordered = sorted(tasks, key=lambda t: hashlib.sha256(('eviweave-D-query:'+t).encode()).hexdigest())
    if args.compact_pilot:
        ordered = read_json(OUT / 'multi_llm_protocol.json')['pilot_tasks']
        write_json(OUT / 'compact_protocol.json', {
            'tasks': ordered, 'draws': 2, 'thinking': False, 'temperature': 0,
            'input': 'identical issue-only prompt; no human labels',
            'purpose': 'paired cost, retention and repeatability comparison with thinking-enabled queries',
            'output_token_limit': None})
    jobs = [(task, tasks[task], draw, args.compact_pilot) for task in ordered for draw in (1, 2)]
    if args.single:
        jobs = jobs[:1]
    if args.remaining:
        jobs = jobs[1:]
    if args.single:
        write_json(OUT / 'llm_protocol.json', {
            'tasks': len(tasks), 'case_representatives': tasks, 'planned_draws_per_task': 2,
            'model': MODEL, 'settings': 'existing temperature=0/thinking=enabled/reasoning_effort=high; no max output tokens',
            'input': 'issue only; no trajectory, patch, verifier, or manual labels',
            'validation': 'exact issue quote and name/token presence checked by deterministic code',
            'use': 'compare call/member/input retrieval, then receiver-family expansion; no fixed Top-K',
            'stability': 'compare both draws and their union; two planned draws are not a retry'})
    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = [executor.submit(run, job) for job in jobs]
        for future in as_completed(futures):
            print(json.dumps(future.result(), ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
