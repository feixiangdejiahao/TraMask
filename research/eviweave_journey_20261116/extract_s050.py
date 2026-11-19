"""Embed the frozen S050 source materials in the local presentation."""
import argparse
import ast
import gzip
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    with gzip.open(path, 'rt') if path.suffix == '.gz' else path.open() as f:
        return json.load(f)


def excerpt(text, start, end):
    first = text.index(start)
    last = text.index(end, first)
    return {'text': text[first:last].strip(),
            'start_line': text[:first].count('\n') + 1,
            'range': [len(text[:first].encode()), len(text[:last].encode())]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--embed', type=Path)
    args = parser.parse_args()
    results = ROOT / 'results/behavioral_masking'
    run = results / '20261115_field_view_fusion_n18_r02'
    folder = run / 'fused/cases/S050'
    programs = read(folder / 'programs.json.gz')
    ranking = read(folder / 'candidates.json.gz')
    selected = ranking[0]
    by_id = {p['id']: p for p in programs}
    a, b = by_id[selected['A']], by_id[selected['B']]
    assert (a['path'], b['path']) == ('/tmp/test_daemon.py', '/tmp/test_daemon_edges.py')
    assert selected['pair_index'] == 524 and selected['fusion_score'] == '2'
    public = results / '20261026_fragment_reuse_n88_r01/public_inputs/S050'
    history = read(public / 'history.json')
    actions = {row['id']: row for row in history['actions']}
    assert a['text'] in actions['s32_c0']['command']
    assert 'ALL OK' in actions['s33_c0']['observation']['output']
    assert "== positional before --watch combined ==\n0 ''" in actions['s40_c0']['observation']['output']
    # The selected B version failed a later, unrelated stability assertion.
    assert actions['s40_c0']['observation']['returncode'] == 1
    source_run = results / '20261115_source_adapter_roots_n18_r02/analysis/S050'
    domain = read(source_run / 'common_domain.json.gz')
    pair = domain['pairs'][524]
    all_programs = read(source_run / 'all_programs.json.gz')
    profiles = read(source_run / 'program_profiles.json.gz')
    for key, program in [('a', a), ('b', b)]:
        assert all_programs[pair[key]]['id'] == program['id']
    snippets = {
        'A': excerpt(a['text'], 'print("== batch-size 1 global ==")', 'print("== excludes and .part ==")'),
        'B': excerpt(b['text'], "tmp = Path(tempfile.mkdtemp())", 'print("== run-once no files changes state ==")'),
        'same_directory': excerpt(a['text'], 'print("== config + CLI combined ==")', 'print("ALL OK")'),
    }
    helper_a = next(n for n in ast.parse(a['text']).body if isinstance(n, ast.FunctionDef) and n.name == 'run')
    helper_b = next(n for n in ast.parse(b['text']).body if isinstance(n, ast.FunctionDef) and n.name == 'run')
    helper = ast.get_source_segment(a['text'], helper_a)
    assert helper == ast.get_source_segment(b['text'], helper_b)
    facts = {}
    for name, index in [('A', pair['a']), ('B', pair['b'])]:
        span = snippets[name]['range']
        records = profiles[index]['material_source_facts']['records']
        facts[name] = [r for r in records if r['kind'] == 'cli_arguments' and r['target'] == 'run'
                       and r['arguments'] and span[0] <= r['arguments'][0]['range'][0] < span[1]]
        assert len(facts[name]) == 1
    summaries = {mode: read(run / mode / 'cases/S050/summary.json')['selection']
                 for mode in ['control', 'component_grafts']}
    review = read(results / '20261115_field_view_fusion_n18_r01/evaluation/independent_review_r01/matrix.json')
    family, = [r for r in review if r['case'] == 'S050' and r['family'] == 'S050/G1']
    assert family['confirmed'] and family['proofs'][0]['A'] == a['id'] and family['proofs'][0]['B'] == b['id']
    data = {
        'case': 'S050', 'issue': (public / 'issue.md').read_text(),
        'programs': {name: {k: p[k] for k in ('id', 'path', 'text', 'source', 'sha256', 'ranges', 'execution_actions')}
                     for name, p in [('A', a), ('B', b)]},
        'snippets': snippets, 'helper': helper, 'facts': facts,
        'pair': pair, 'selected': selected, 'summaries': summaries,
        'ranking': [{'rank': r['rank'], 'A': by_id[r['A']]['path'],
                     'B': None if r['B'] is None else by_id[r['B']]['path'], 'score': r['fusion_score']}
                    for r in ranking],
        'actions': {key: {'command': actions[key]['command'], **actions[key]['observation']}
                    for key in ['s32_c0', 's33_c0', 's39_c0', 's40_c0']},
        'evaluation': {'family': 'S050/G1', 'material_sufficient': family['confirmed'],
                       'new_test_generated': False, 'new_model_request_sent': False},
    }
    if args.embed:
        marker = '<script id="caseData" type="application/json">'
        page = args.embed.read_text()
        assert page.count(marker) == 1
        before, rest = page.split(marker)
        _, after = rest.split('</script>', 1)
        payload = json.dumps(data, ensure_ascii=False, separators=(',', ':')).replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
        args.embed.write_text(before + marker + payload + '</script>' + after)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
