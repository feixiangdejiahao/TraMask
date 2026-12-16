"""One decision call over concrete candidates returned by anchored retrieval."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shutil

from eviweave.llm import MODEL, complete
from eviweave.material_prompt import material_catalog
from pilot_once_material_selection import ROOT, BASE, SYSTEM, read, save, write

MATERIAL = ROOT / 'results/behavioral_masking/20261114_once_material_selection_n8_r01'
SMALL = ROOT / 'results/behavioral_masking/20261114_semantic_material_retrieval_n4_r01'
LARGE = ROOT / 'results/behavioral_masking/20261114_semantic_large_material_n1_r01'
CASES = ['S013', 'S023', 'S034', 'S056', 'S059']
PROMPT = '''Select at most TEN of the offered actual material candidates.
Each candidate contains one eligible A and at most one distinct B, with complete
primary/attached code supplied below. The prior query descriptions are only
unverified search hypotheses; decide from the actual code. A useful candidate
provides complementary input, setup, operation, shared state, lifecycle or
observation needed to exercise an issue-relevant interaction. Explain exactly
which constituents it supplies and where they can connect. Avoid spending many
slots on versions that only repeat the same behavior or cleanup scaffolding.
Preserve distinct consumer interfaces and object/context relationships, not just
different words or literal values. A-only is sufficient if ordinary rebinding,
reordering, deletion or scope placement of its existing ingredients supplies the
interaction. No correct expected value or already combined test is required.
You may choose a different purpose from the prior search hypothesis, but may not
combine endpoints from different offered candidates. Do not invent source.
Return {"selected":[{"candidate":"C000","purpose":"...",
"supplied_relation":"...","connection":"...","observation":"...",
"unresolved":[]}],"unresolved":[]}.
'''


def prepare(case, output):
    previous = (LARGE if case == 'S059' else SMALL) / 'cases' / case / 'anchored'
    queries = json.loads((previous / 'retrieval.json').read_text())
    folder = MATERIAL / 'cases' / case
    programs = read(folder / 'all_programs.json.gz')
    sources = read(folder / 'sources.json.gz')
    pairs, offered = set(), []
    for query in queries:
        if not query['A_hits']:
            continue
        a = query['A_hits'][0]['id']
        for b in [None, *(hit['id'] for hit in query['B_hits'])]:
            if (a, b) not in pairs:
                pairs.add((a, b))
                offered.append({'id': f'C{len(offered):03d}', 'A': a, 'B': b,
                                'query': query['query'], 'hypothesis': query['proposal']})
    used = {identity for row in offered for identity in (row['A'], row['B']) if identity is not None}
    material, identities = material_catalog([p for p in programs if p['id'] in used], sources)
    aliases = {identity: alias for alias, identity in identities.items()}
    public = json.loads((BASE / 'inputs_r04/public_inputs.json').read_text())[case]
    payload = {'issue': public['issue'], 'submitted_patch': public['patch'], 'material': material,
        'candidates': [{**row, 'A': aliases[row['A']], 'B': None if row['B'] is None else aliases[row['B']]}
                       for row in offered]}
    target = output / 'cases' / case
    target.mkdir(parents=True)
    write(target / 'offered.json', offered)
    prompt = PROMPT + '\nSOURCE DATA:\n' + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    (target / 'prompt.txt').write_text(prompt)
    write(target / 'input_summary.json', {'case': case, 'offered_candidates': len(offered),
        'source_programs': len(used), 'prompt_utf8_bytes': len((SYSTEM + prompt).encode()),
        'truncation': False, 'previous_retrieval': str(previous)})


def call(job):
    case, output = job
    target = output / 'cases' / case
    response = complete(SYSTEM, (target / 'prompt.txt').read_text(), target / 'llm', root=ROOT)
    offered = {row['id']: row for row in json.loads((target / 'offered.json').read_text())}
    chosen, invalid, seen = [], [], set()
    for index, row in enumerate(response['selected']):
        identity = row['candidate']
        if identity not in offered:
            invalid.append({'proposal': index, 'reason': 'unknown_candidate'})
            continue
        candidate = offered[identity]
        endpoints = frozenset(x for x in (candidate['A'], candidate['B']) if x is not None)
        if endpoints in seen or len(chosen) == 10:
            invalid.append({'proposal': index, 'reason': 'duplicate_or_over_budget'})
            continue
        seen.add(endpoints)
        chosen.append({'A': candidate['A'], 'B': candidate['B'], 'offered_id': identity,
                       'model_proposal': row})
    save(target / 'candidates.json.gz', chosen)
    write(target / 'summary.json', {'case': case, 'actual_packages': len(chosen), 'invalid': invalid,
        'added_LLM_calls': 1, 'total_pipeline_LLM_calls': 2})
    print(json.dumps({'case': case, 'packages': len(chosen), 'invalid': invalid}), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['prepare', 'call'])
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    output = args.out.resolve()
    if args.mode == 'prepare':
        output.mkdir()
        shutil.copyfile(Path(__file__), output / Path(__file__).name)
        write(output / 'protocol.json', {'cases': CASES, 'model': MODEL,
            'candidate_source': 'Exactly every anchored query actual A with its top-eight B hits, plus that A alone.',
            'pipeline_calls_per_task': 2, 'new_calls_per_task': 1, 'package_budget': 10,
            'labels_runtime': False, 'verifier_runtime': False, 'oracle_inference': False,
            'max_tokens_set': False, 'source_truncation': False,
            'prompt_sha256': hashlib.sha256((SYSTEM + PROMPT).encode()).hexdigest()})
        for case in CASES:
            prepare(case, output)
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(call, [(case, output) for case in CASES]))


if __name__ == '__main__':
    main()
