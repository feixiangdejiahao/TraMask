#!/usr/bin/env python3
"""All-88 syntax-anchor pilot; manual quotations enter only after selection."""
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
import re
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from eviweave.anchors import SUFFIXES, changed_lines, parse_source, rank_units, target_names
from eviweave.invocations import commands
from eviweave.replay.trajectory import resolve_submission_actions
from eviweave.shell import inline_sources

FR = ROOT / 'results/behavioral_masking/20261026_fragment_reuse_n88_r01'
OUT = ROOT / 'results/behavioral_masking/20261102_deterministic_anchor_n88_r03'


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')


@lru_cache(maxsize=4096)
def parsed(suffix, raw):
    return parse_source('source' + suffix, raw)


def corpus(case):
    sid = case['screen_id']
    sources = []

    def add(identity, path, raw, kind):
        suffix = Path(path).suffix
        if suffix in SUFFIXES:
            sources.append({'id': identity, 'path': path, 'raw': raw, 'kind': kind,
                            'parsed': parsed(suffix, raw)})

    actions, _ = resolve_submission_actions(read(Path(case['input_directory']) / 'trajectory.json'))
    discovery = commands(actions)
    for index, item in enumerate(discovery['source_literals']):
        add(f"H:{item['action_id']}:{index:04}", item['path'], item['content'].encode(), 'historical_write')
    inline_issues = []
    for action in actions:
        extraction = inline_sources(action['command'])
        inline_issues.extend({'action': action['id'], **issue} for issue in extraction['issues'])
        for index, source in enumerate(extraction['sources']):
            add(f"I:{action['id']}:{index:04}", source['path'], source['text'].encode(), 'inline_script')
    entries = read(FR / 'public_workspace_v3/cases' / sid / 'inventory.json')['entries']
    for entry in sorted(entries, key=lambda row: row['path']):
        if entry['status'] == 'stored' and entry['content_type'] == 'text_utf8' and Path(entry['path']).suffix in SUFFIXES:
            digest = entry['sha256']
            add('F:' + entry['path'], entry['path'],
                (FR / 'public_workspace_v3/cas/sha256' / digest[:2] / digest).read_bytes(), 'final_workspace')
    return sources, discovery['issues'] + inline_issues


def normalize(text):
    return re.sub(r'\s+', '', text)


def quotes(sid):
    record = read(FR / 'observation/adjudicated' / (sid + '.json'))
    seen, result = set(), []
    for factor in record['missing_factors']:
        for item in factor['source_fragments']:
            code = item['literal_fragment'] if 'literal_fragment' in item else item['code']
            key = (item['step_id'], item['call_index'], code)
            if key in seen:
                continue
            seen.add(key)
            result.append({'id': item['fragment_id'], 'step': item['step_id'],
                           'code': code, 'role': factor['role'],
                           'provenance': factor['provenance_class'], 'span_kind': item['code_span']['kind']})
    return result


def align(quote, sources):
    code = quote['code'].strip()
    if len(code) > 1 and code[0] == code[-1] == '`':
        code = code[1:-1]
    needle = normalize(code)
    assert needle
    source_hits, owner_hits = [], set()
    for source in sources:
        text = source['raw'].decode()
        if needle not in normalize(text):
            continue
        source_hits.append({'source': source['id'], 'kind': source['kind'],
                            'parse_error': bool(source['parsed']['parse_errors'])})
        # The smallest enclosing lexical unit owns the quote. A surrounding
        # describe/suite statement cannot turn a different test into a hit.
        containing = [unit for unit in source['parsed']['units']
                      if needle in normalize(source['raw'][unit['start']:unit['end']].decode())]
        for unit in containing:
            if not any(other['start'] >= unit['start'] and other['end'] <= unit['end']
                       and other['end'] - other['start'] < unit['end'] - unit['start']
                       for other in containing):
                owner_hits.add((source['id'], unit['start'], unit['end']))
    return source_hits, owner_hits


def evaluate(case, sources, rankings):
    citations = quotes(case['screen_id'])
    by_id = {s['id']: s for s in sources}
    for quote in citations:
        source_hits, owner_hits = align(quote, sources)
        # Identical unit bytes are one candidate even if several source files
        # or versions contain them. Align the gold to that same equivalence.
        owner_bytes = {by_id[s]['raw'][start:end] for s, start, end in owner_hits}
        quote['source_hits'] = source_hits
        quote['owner_units'] = [{'source': s, 'start': start, 'end': end} for s, start, end in sorted(owner_hits)]
        quote['rank'] = {}
        quote['quote_inside_anchor_expression'] = {}
        for mode, rows in rankings.items():
            hits = [(index, row) for index, row in enumerate(rows, 1)
                    if by_id[row['source']]['raw'][row['start']:row['end']] in owner_bytes]
            quote['rank'][mode] = hits[0][0] if hits else None
            # This stronger diagnostic asks whether the selected expression
            # itself contains the cited text, rather than its lexical unit.
            quote['quote_inside_anchor_expression'][mode] = any(
                normalize(quote['code']) in normalize(by_id[row['source']]['raw'][start:end].decode())
                for _, row in hits for start, end in row['anchors'])
        quote['alignment'] = ('unit' if owner_hits else 'source_without_unit' if source_hits else 'absent_source')
    return citations


def describe(values):
    return {'min': min(values), 'median': statistics.median(values), 'max': max(values), 'sum': sum(values)}


def summarize(cases):
    citations = [q for c in cases for q in c['citations']]
    result = {'trajectories': len(cases), 'tasks': len({c['task'] for c in cases}),
              'languages': dict(Counter(c['language'] for c in cases)),
              'citations': len(citations), 'cases_with_citations': sum(bool(c['citations']) for c in cases),
              'no_citation_cases': [c['case_id'] for c in cases if not c['citations']],
              'alignment': dict(Counter(q['alignment'] for q in citations)),
              'cases_with_unalignable_citations': [c['case_id'] for c in cases if any(q['alignment'] != 'unit' for q in c['citations'])],
              'source_count': describe([c['source_count'] for c in cases]),
              'unit_count': describe([c['unit_count'] for c in cases]),
              'source_parse_errors': sum(c['sources_with_parse_errors'] for c in cases),
              'arms': {}, 'llm_calls': 0}
    for mode in ('calls', 'uses'):
        arm = {'candidate_units': describe([c['candidate_count'][mode] for c in cases]), 'cutoffs': {}}
        for cutoff in ('all', 24, 80):
            def hit(q):
                rank = q['rank'][mode]
                return rank is not None and (cutoff == 'all' or rank <= cutoff)
            cases_with_hit = [c for c in cases if any(hit(q) for q in c['citations'])]
            complete = [c for c in cases if c['citations'] and all(hit(q) for q in c['citations'])]
            arm['cutoffs'][str(cutoff)] = {
                'citations_hit': sum(hit(q) for q in citations),
                'trajectories_with_hit': len(cases_with_hit),
                'tasks_with_hit': len({c['task'] for c in cases_with_hit}),
                'trajectories_all_quotes_hit': len(complete),
                'all_quotes_hit_ids': [c['case_id'] for c in complete],
                'selected_units': sum(c['candidate_count'][mode] if cutoff == 'all' else min(cutoff, c['candidate_count'][mode]) for c in cases),
                'misses': [{'case_id': c['case_id'], 'ids': [q['id'] for q in c['citations'] if not hit(q)]}
                           for c in cases if any(not hit(q) for q in c['citations'])]}
        result['arms'][mode] = arm
    return result


def main():
    (OUT / 'selection').mkdir()
    cohort = read(FR / 'cases.json')['cases']
    assert len(cohort) == 88 and len({c['task'] for c in cohort}) == 58
    results = []
    for case in cohort:
        sid = case['screen_id']
        sources, shell_issues = corpus(case)
        public = FR / 'public_inputs' / sid
        issue, patch = (public / 'issue.md').read_text(), (public / 'patch.diff').read_text()
        paths = changed_lines(patch)
        changed = [(s['path'], s['raw'], s['parsed']) for s in sources
                   if s['kind'] == 'final_workspace' and s['path'] in paths]
        names = target_names(issue, patch, changed)
        rankings = {mode: rank_units(sources, names, mode=mode) for mode in ('calls', 'uses')}
        # Freeze the public-input selection before opening manual annotations.
        write(OUT / 'selection' / (sid + '.json'), {'case_id': sid, 'targets': names, 'rankings': rankings,
              'source_errors': [{'source': s['id'], 'errors': s['parsed']['parse_errors']} for s in sources if s['parsed']['parse_errors']],
              'shell_issues': shell_issues})
        result = {'case_id': sid, 'task': case['task'], 'language': case['language'],
                  'target_count': len(names), 'source_count': len(sources),
                  'unit_count': len({s['raw'][u['start']:u['end']] for s in sources for u in s['parsed']['units']}),
                  'sources_with_parse_errors': sum(bool(s['parsed']['parse_errors']) for s in sources),
                  'candidate_count': {mode: len(rows) for mode, rows in rankings.items()},
                  'citations': evaluate(case, sources, rankings)}
        results.append(result)
        print(sid, 'targets', len(names), 'sources', len(sources), 'candidates', result['candidate_count'],
              'quotes', len(result['citations']), flush=True)
    write(OUT / 'cases.json', results)
    summary = summarize(results)
    write(OUT / 'summary.json', summary)
    print(json.dumps({k: v for k, v in summary.items() if k != 'arms'}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
