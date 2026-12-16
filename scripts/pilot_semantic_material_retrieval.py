"""Compare task-level search plans with concrete-A-anchored search plans."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil
from time import perf_counter

from eviweave.llm import MODEL, complete
from eviweave.material_prompt import material_catalog
from eviweave.material_retrieval import material_index, retrieve
from pilot_once_material_selection import ROOT, BASE, SYSTEM, read, save, write

CASES = ['S013', 'S023', 'S034', 'S056']
TASK_PROMPT = '''Using the issue and submitted patch, propose at most TEN distinct
interaction scenarios to seek in historical validation material. For each,
give A_terms that would retrieve a validation program for the new behavior,
and B_terms that would retrieve the complementary input, setup, operation or
observer. Explain how the two constituents could connect. Prefer concrete
identifiers and source vocabulary over generic test terminology. The code
retriever uses the same BM25 rule for every scenario, choosing the best eligible
A and best distinct B, or A-only if B_terms is null. It cannot understand your
prose connection, so choose terms that identify the actual missing constituent.
Do not assume the patch is correct. Do not infer an oracle or generate tests.
Return {"queries":[{"A_terms":["..."],"B_terms":["..."],
"purpose":"...","connection":"..."}],"unresolved":[]}.
'''
ANCHORED_PROMPT = '''Read the issue, submitted patch and every supplied Agent
validation program. Propose at most TEN concrete complementary-material searches.
For each select one actual eligible A program ID, explain what it supplies and
the condition/constituent needed, and provide B_terms for retrieving that missing
constituent from the full historical material pool. All source types, including
other Agent validation programs, may provide B. Use null for B_terms if A alone
already provides the necessary ingredients through ordinary edits.
The same BM25 retriever chooses the best distinct B for each query. It does not
understand prose, so terms should identify the constituent, not repeat A's name.
Use existing observations without requiring a known expected value. Avoid
repeated requests for equivalent material. Do not generate tests or oracles.
Return {"queries":[{"A":"P00000","A_supplies":"...","B_terms":["..."],
"purpose":"...","connection":"..."}],"unresolved":[]}.
'''


def prepare_case(case, source_run, output):
    folder = source_run / 'cases' / case
    programs, sources = read(folder / 'all_programs.json.gz'), read(folder / 'sources.json.gz')
    identities = json.loads((folder / 'identities.json').read_text())
    aliases = {identity: alias for alias, identity in identities.items()}
    public = json.loads((BASE / 'inputs_r04/public_inputs.json').read_text())[case]
    target = output / 'cases' / case
    target.mkdir(parents=True)
    index = material_index(programs, sources)
    save(target / 'index.json.gz', index)
    catalog, local_ids = material_catalog([p for p in programs if p['agent_eligible']], sources)
    for row in catalog['programs']:
        row['id'] = aliases[local_ids[row['id']]]
    for mode, instruction in [('task', TASK_PROMPT), ('anchored', ANCHORED_PROMPT)]:
        payload = {'issue': public['issue'], 'submitted_patch': public['patch']}
        if mode == 'anchored':
            payload['Agent_material'] = catalog
        prompt = instruction + '\nSOURCE DATA:\n' + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        (target / (mode + '_prompt.txt')).write_text(prompt)
    write(target / 'input_summary.json', {'case': case, 'programs': len(programs),
        'eligible_A': sum(p['agent_eligible'] for p in programs),
        'task_bytes': (target / 'task_prompt.txt').stat().st_size,
        'anchored_bytes': (target / 'anchored_prompt.txt').stat().st_size})


def call(job):
    case, mode, source_run, output = job
    target = output / 'cases' / case
    result = complete(SYSTEM, (target / (mode + '_prompt.txt')).read_text(), target / mode / 'llm', root=ROOT)
    programs = read(source_run / 'cases' / case / 'all_programs.json.gz')
    identities = json.loads((source_run / 'cases' / case / 'identities.json').read_text())
    index = read(target / 'index.json.gz')
    agents = {p['id'] for p in programs if p['agent_eligible']}
    all_ids = {p['id'] for p in programs}
    queries, selected, invalid, endpoints = [], [], [], set()
    started = perf_counter()
    for number, query in enumerate(result['queries']):
        if number >= 10:
            invalid.append({'query': number, 'reason': 'over_ten_query_budget'})
            continue
        if mode == 'task':
            a_hits = retrieve(index, query['A_terms'], agents)
        elif query['A'] in identities and identities[query['A']] in agents:
            a_hits = [{'id': identities[query['A']], 'score': None}]
        else:
            invalid.append({'query': number, 'reason': 'invalid_A_alias'})
            continue
        if not a_hits:
            queries.append({'query': number, 'proposal': query, 'reason': 'no_A_hit', 'A_hits': [], 'B_hits': []})
            continue
        a = a_hits[0]['id']
        b_hits = [] if query['B_terms'] is None else retrieve(index, query['B_terms'], all_ids - {a})
        queries.append({'query': number, 'proposal': query, 'A_hits': a_hits, 'B_hits': b_hits})
        if query['B_terms'] is not None and not b_hits:
            continue
        b = None if query['B_terms'] is None else b_hits[0]['id']
        key = frozenset([a] if b is None else [a, b])
        if key not in endpoints:
            endpoints.add(key)
            selected.append({'A': a, 'B': b, 'model_proposal': query, 'query_index': number})
    save(target / mode / 'candidates.json.gz', selected)
    write(target / mode / 'retrieval.json', queries)
    write(target / mode / 'summary.json', {'case': case, 'mode': mode, 'packages': len(selected),
        'queries': len(queries), 'invalid': invalid, 'retrieval_seconds': perf_counter() - started})
    print(json.dumps({'case': case, 'mode': mode, 'packages': len(selected)}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare', 'call'])
    parser.add_argument('--source-run', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--cases', nargs='+', default=CASES)
    args = parser.parse_args()
    source_run, output = args.source_run.resolve(), args.out.resolve()
    if args.mode == 'prepare':
        output.mkdir()
        shutil.copyfile(Path(__file__), output / Path(__file__).name)
        write(output / 'protocol.json', {'cases': args.cases, 'modes': ['task', 'anchored'],
            'source_run': str(source_run), 'model': MODEL, 'calls_per_task_per_mode': 1,
            'manual_labels_runtime': False, 'verifier_runtime': False, 'oracle_inference': False,
            'output': 'At most ten actual A/optional-B packages per task and mode; top one per endpoint query.',
            'query_candidates': 'At most eight lexical hits per endpoint; candidates are inspected separately from final top-one packets.',
            'source_truncation': False, 'max_tokens_set': False,
            'prompt_hashes': {k: hashlib.sha256(v.encode()).hexdigest() for k, v in [('task', TASK_PROMPT), ('anchored', ANCHORED_PROMPT)]}})
        for case in args.cases:
            prepare_case(case, source_run, output)
    else:
        cases = json.loads((output / 'protocol.json').read_text())['cases']
        jobs = [(case, mode, source_run, output) for case in cases for mode in ['task', 'anchored']]
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(call, jobs))


if __name__ == '__main__':
    main()
