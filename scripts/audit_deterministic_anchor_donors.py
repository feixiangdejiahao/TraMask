#!/usr/bin/env python3
"""Check actual cited donors against the already-frozen all-88 selection.

An equal short quotation in a different function is not a recovered donor.
Historical source is used only to construct the evaluation answer, never to
add candidates to the selector's corpus.
"""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))
from evaluate_deterministic_anchors import FR, OUT, align, corpus, parsed, read, write
from eviweave.anchors import SUFFIXES
from eviweave.invocations import commands
from eviweave.replay.trajectory import resolve_submission_actions


def source(identity, path, raw):
    return {'id': identity, 'path': path, 'raw': raw, 'kind': 'cited_donor',
            'parsed': parsed(Path(path).suffix, raw)}


def cited_sources(item, case, actions, writes, public_sources):
    span = item['code_span']
    kind = span['kind']
    if kind == 'recovered_file_substring':
        path = Path(span['source_path'])
        if path.suffix not in SUFFIXES:
            return [], 'noncode_or_unsupported_source'
        return [source(str(path), str(path), path.read_bytes())], 'archived_source_file'
    if kind == 'recovered_immutable_file_span':
        path = Path(span['source_receipt']['path'])
        if path.suffix not in SUFFIXES:
            return [], 'noncode_or_unsupported_source'
        return [source(str(path), str(path), path.read_bytes())], 'archived_source_file'
    if kind == 'recorded_output_substring':
        content_kind = item.get('fragment_content_kind')
        if content_kind != 'recorded_source_code':
            return [], 'recorded_state_data'
        action_id = f"s{item['definition_call']['step_id']}_c{item['definition_call']['call_index']}"
    elif kind in {'decoded_historical_source_span', 'archived_source_output_span'}:
        action_id = span['creation_action']
    elif kind == 'exact_command_span':
        action_id = span['command_action']
    elif kind == 'exact_command_substring':
        definition = item['definition_call']
        action_id = f"s{definition['step_id']}_c{definition['call_index']}"
    else:
        raise ValueError(kind)

    historical = [source('cited:' + str(i), row['path'], row['content'].encode())
                  for i, row in enumerate(writes)
                  if row['action_id'] == action_id and Path(row['path']).suffix in SUFFIXES]
    historical.extend(s for s in public_sources if s['id'].startswith('I:' + action_id + ':'))
    if kind in {'decoded_historical_source_span', 'archived_source_output_span'}:
        digest = span['source_sha256']
        blob = FR / 'public_workspace_v3/cas/sha256' / digest[:2] / digest
        if blob.exists():
            suffix = {'python': '.py', 'go': '.go', 'rust': '.rs',
                      'typescript': '.ts', 'javascript': '.js'}[case['language']]
            historical.append(source('cited:' + digest, 'source' + suffix, blob.read_bytes()))
    if kind in {'archived_source_output_span', 'recorded_output_substring'}:
        # A read output is indexed only if it is a complete parseable host
        # source. Partial/multi-file output is retained as unresolved evidence.
        suffix = {'python': '.py', 'go': '.go', 'rust': '.rs',
                  'typescript': '.ts', 'javascript': '.js'}[case['language']]
        observed = actions[action_id]['expected']
        for field in ('output', 'output_head', 'output_tail'):
            if observed.get(field):
                historical.append(source('cited:' + action_id + ':' + field,
                                         'source' + suffix, observed[field].encode()))
    return historical, 'cited_action_source'


def quote_items(sid):
    manual = read(FR / 'observation/adjudicated' / (sid + '.json'))
    seen = set()
    for factor in manual['missing_factors']:
        for item in factor['source_fragments']:
            code = item['literal_fragment'] if 'literal_fragment' in item else item['code']
            key = item['step_id'], item['call_index'], code
            if key not in seen:
                seen.add(key)
                yield item, code


def main():
    assert not (OUT / 'donor_cases.json').exists(), 'New checks use a new output.'
    write(OUT / 'donor_alignment_protocol.json', {
        'selection': 'Frozen selection/*.json; never extended with manual donor files.',
        'gold': 'Deduplicate (case, step, call, quotation); use cited definition action or explicit archived file.',
        'alignment': 'Locate smallest enclosing unit in the cited source; compare the complete unit bytes to selected candidates.',
        'output_data': 'Separate from source code; a matching string constant elsewhere is not a data provenance link.',
        'unresolved': 'Missing decoded version, multi-unit quotation, partial source output or unsupported grammar remains explicit.',
        'budgets': ['all', 24, 80],
        'history_only': 'Source H:/I: restriction is a secondary material-availability diagnostic, not a tuned ranking.'})
    cohort = read(FR / 'cases.json')['cases']
    original = {c['case_id']: c for c in read(OUT / 'cases.json')}
    cases = []
    for case in cohort:
        sid = case['screen_id']
        sources, _ = corpus(case)
        by_id = {s['id']: s for s in sources}
        actions, _ = resolve_submission_actions(read(Path(case['input_directory']) / 'trajectory.json'))
        writes = commands(actions)['source_literals']
        actions = {a['id']: a for a in actions}
        frozen = read(OUT / 'selection' / (sid + '.json'))['rankings']
        # Hashes connect exactly equal lexical units, not short substrings.
        # A source version modified elsewhere can still contain the same unit.
        ranks = {mode: {} for mode in ('calls', 'uses', 'history_uses')}
        for mode in ('calls', 'uses'):
            for index, row in enumerate(frozen[mode], 1):
                raw = by_id[row['source']]['raw'][row['start']:row['end']]
                ranks[mode].setdefault(hashlib.sha256(raw).hexdigest(), index)
        history_index = 0
        for row in frozen['uses']:
            if row['source'].startswith(('H:', 'I:')):
                history_index += 1
                raw = by_id[row['source']]['raw'][row['start']:row['end']]
                ranks['history_uses'].setdefault(hashlib.sha256(raw).hexdigest(), history_index)
        citations = []
        for item, code in quote_items(sid):
            donors, origin = cited_sources(item, case, actions, writes, sources)
            hits, owners = align({'code': code}, donors)
            donor_by_id = {s['id']: s for s in donors}
            owner_hashes = {hashlib.sha256(donor_by_id[s]['raw'][start:end]).hexdigest()
                            for s, start, end in owners}
            available = set()
            for s in sources:
                for unit in s['parsed']['units']:
                    digest = hashlib.sha256(s['raw'][unit['start']:unit['end']]).hexdigest()
                    if digest in owner_hashes:
                        available.add(digest)
            if origin in {'recorded_state_data', 'noncode_or_unsupported_source'}:
                status = origin
            elif not hits:
                status = 'cited_source_not_recovered'
            elif not owner_hashes:
                status = 'cited_source_without_single_unit'
            elif not available:
                status = 'cited_unit_absent_from_public_corpus'
            else:
                status = 'available_cited_unit'
            positions = {}
            for mode, mapping in ranks.items():
                positions[mode] = min((mapping[d] for d in owner_hashes if d in mapping), default=None)
            citations.append({'id': item['fragment_id'], 'code': code, 'status': status,
                              'origin': origin, 'donor_units': sorted(owner_hashes), 'rank': positions})
        cases.append({k: original[sid][k] for k in ('case_id', 'task', 'language', 'candidate_count', 'unit_count')} |
                     {'history_candidate_count': history_index, 'citations': citations})
        print(sid, dict(Counter(q['status'] for q in citations)), flush=True)
    write(OUT / 'donor_cases.json', cases)
    citations = [q for c in cases for q in c['citations']]
    summary = {'trajectories': len(cases), 'tasks': len({c['task'] for c in cases}),
               'cases_with_citations': sum(bool(c['citations']) for c in cases),
               'citations': len(citations), 'alignment': dict(Counter(q['status'] for q in citations)),
               'arms': {}, 'llm_calls': 0}
    for mode in ('calls', 'uses', 'history_uses'):
        counts = [c['history_candidate_count'] if mode == 'history_uses' else c['candidate_count'][mode] for c in cases]
        group = {'candidate_units_sum': sum(counts), 'candidate_units_median': statistics.median(counts), 'cutoffs': {}}
        for cutoff in ('all', 24, 80):
            def hit(q):
                return q['rank'][mode] is not None and (cutoff == 'all' or q['rank'][mode] <= cutoff)
            with_hit = [c for c in cases if any(hit(q) for q in c['citations'])]
            complete = [c for c in cases if c['citations'] and all(hit(q) for q in c['citations'])]
            group['cutoffs'][str(cutoff)] = {
                'citations_hit': sum(hit(q) for q in citations),
                'trajectories_with_hit': len(with_hit), 'tasks_with_hit': len({c['task'] for c in with_hit}),
                'trajectories_all_quotes_hit': len(complete), 'all_quotes_hit_ids': [c['case_id'] for c in complete]}
        summary['arms'][mode] = group
    write(OUT / 'donor_summary.json', summary)
    with (OUT / 'all_88.csv').open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['case', 'task', 'language', 'quotes', 'available_cited_units',
                         'calls_all', 'uses_all', 'uses_24', 'uses_80',
                         'call_candidates', 'use_candidates', 'unresolved'])
        for c in cases:
            q = c['citations']
            writer.writerow([c['case_id'], c['task'], c['language'], len(q),
                             sum(x['status'] == 'available_cited_unit' for x in q),
                             sum(x['rank']['calls'] is not None for x in q),
                             sum(x['rank']['uses'] is not None for x in q),
                             sum(x['rank']['uses'] is not None and x['rank']['uses'] <= 24 for x in q),
                             sum(x['rank']['uses'] is not None and x['rank']['uses'] <= 80 for x in q),
                             c['candidate_count']['calls'], c['candidate_count']['uses'],
                             ';'.join(sorted({x['status'] for x in q if x['status'] != 'available_cited_unit'}))])
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
