"""Freeze and run public-requirement controls on complete captured material pools."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import gzip
import hashlib
import json
from pathlib import Path
import resource
import shutil
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
CAPTURES = [ROOT / 'results/behavioral_masking/20261114_material_connections_n12_r01',
            ROOT / 'results/behavioral_masking/20261115_material_capture_n6_r01']
PUBLIC = ROOT / 'results/behavioral_masking/20261113_uniform_material_search_r01/inputs_r04/public_inputs.json'


def read(path):
    with gzip.open(path, 'rt') as stream:
        return json.load(stream)


def save(path, value):
    with gzip.open(path, 'xt', compresslevel=1) as stream:
        json.dump(value, stream, ensure_ascii=False, separators=(',', ':'))


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2))


def material_sections(program, sources):
    raw = sources[program['source']]['text'].encode()
    primary = '\n'.join(raw[start:end].decode() for start, end in program['ranges'])
    assert primary == program['text'], program['id']
    sections = [{'source': program['source'], 'path': program['path'],
                 'ranges': program['ranges'], 'text': primary}]
    for part in program['parts']:
        source = sources[part['source']]
        raw = source['text'].encode()
        sections.append({'source': part['source'], 'path': source['path'],
            'ranges': part['ranges'], 'text': '\n'.join(raw[start:end].decode() for start, end in part['ranges'])})
    return sections


def run(job):
    case, source, output, public = job
    started = perf_counter()
    sys.path.insert(0, str(output / 'code'))
    from eviweave.material_connection_search import material_roles
    from eviweave.requirement_material_selection import RequirementMaterials, select_requirement_materials
    programs = read(source / 'all_programs.json.gz')
    projection = read(source / 'projection.json.gz')
    captured_domain = read(source / 'domain.json.gz')
    sources = read(source / 'sources.json.gz')
    roles = material_roles(programs)
    excluded = roles['excluded']
    pairs, pair_relations = [], {}
    for index, pair in enumerate(captured_domain['pairs']):
        if pair['a'] in excluded or pair['b'] in excluded:
            continue
        if str(index) in captured_domain['pair_relations']:
            pair_relations[len(pairs)] = captured_domain['pair_relations'][str(index)]
        pairs.append(pair)
    domain = {**captured_domain,
        'agents': [index for index in captured_domain['agents'] if index not in excluded],
        'pairs': pairs, 'pair_relations': pair_relations}
    assert not domain['unary_relations'], 'The frozen captures have no external unary adapters'
    loaded = perf_counter()
    material = RequirementMaterials(programs, projection, sources, public, pair_relations)
    result = select_requirement_materials(material, domain['agents'], domain['pairs'], pair_relations)
    computed = perf_counter()
    target = output / 'cases' / case
    target.mkdir(parents=True)
    save(target / 'unresolved.json.gz', result['unresolved'])
    write(target / 'material_roles.json', roles)
    save(target / 'domain.json.gz', domain)
    write(target / 'public.json', public)
    for name in ['all_programs.json.gz', 'projection.json.gz', 'sources.json.gz']:
        (target / name).symlink_to((source / name).resolve())
    audit, observed = [], set()
    for mode, arm in result['arms'].items():
        folder = target / mode
        folder.mkdir()
        candidates = arm['candidates']
        save(folder / 'candidates.json.gz', candidates)
        write(folder / 'queries.json', arm['queries'])
        write(folder / 'summary.json', arm['summary'])
        selected = {identity for row in candidates for identity in (row['A'], row['B']) if identity is not None}
        save(folder / 'programs.json.gz', [program for program in programs if program['id'] in selected])
        (folder / 'sources.json.gz').symlink_to((source / 'sources.json.gz').resolve())
        packets = folder / 'packets'
        packets.mkdir()
        for rank, row in enumerate(candidates, 1):
            assert row['a'] in domain['agents']
            assert row['b'] is None or (domain['pairs'][row['pair_index']]['a'], domain['pairs'][row['pair_index']]['b']) == (row['a'], row['b'])
            for side in ['a', 'b']:
                if row[side] is None:
                    continue
                program = programs[row[side]]
                sections = material_sections(program, sources)
                packet = []
                for section in sections:
                    packet.extend([json.dumps({key: value for key, value in section.items() if key != 'text'}, ensure_ascii=False), section['text']])
                (packets / f'{rank:02d}_{side.upper()}.txt').write_text('\n\n'.join(packet))
                if program['id'] not in observed:
                    observed.add(program['id'])
                    audit.append({'program': program['id'], 'sections': [{
                        'source': section['source'], 'path': section['path'], 'ranges': section['ranges'],
                        'text_sha256': hashlib.sha256(section['text'].encode()).hexdigest()}
                        for section in sections]})
    save(target / 'source_readback.json.gz', audit)
    summary = {'case': case, 'capture': str(source), 'programs': len(programs),
        'excluded_editors': len(excluded),
        **result['summary'], 'load_seconds': loaded - started,
        'compute_seconds': computed - loaded, 'total_seconds': perf_counter() - started,
        'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'arms': {mode: arm['summary'] for mode, arm in result['arms'].items()},
        'readback_programs': len(audit), 'material_sufficiency_evaluated': False}
    write(target / 'summary.json', summary)
    print(json.dumps({key: value for key, value in summary.items() if key not in {'arms'}}, ensure_ascii=False), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--captures', type=Path, nargs='+', default=CAPTURES)
    parser.add_argument('--public', type=Path, default=PUBLIC)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--workers', type=int, default=2)
    args = parser.parse_args()
    output = args.out.resolve()
    output.mkdir()
    folders = {}
    for capture in args.captures:
        for folder in (capture / 'cases').iterdir():
            assert folder.name not in folders, folder.name
            folders[folder.name] = folder.resolve()
    cases = sorted(folders) if args.cases is None else args.cases
    public = json.loads(args.public.read_text())
    (output / 'code').mkdir()
    shutil.copytree(ROOT / 'src/eviweave', output / 'code/eviweave',
                    ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copyfile(Path(__file__), output / Path(__file__).name)
    test = ROOT / 'tests/test_eviweave_requirement_material_selection.py'
    shutil.copyfile(test, output / test.name)
    write(output / 'public_inputs.json', {case: public[case] for case in cases})
    code_hashes = {str(path.relative_to(output)): hashlib.sha256(path.read_bytes()).hexdigest()
                   for path in (output / 'code').rglob('*.py')}
    code_hashes[Path(__file__).name] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    inputs = {case: {name: hashlib.sha256((folders[case] / name).read_bytes()).hexdigest()
                    for name in ['all_programs.json.gz', 'projection.json.gz', 'domain.json.gz', 'sources.json.gz']}
              for case in cases}
    write(output / 'protocol.json', {
        'status': 'frozen_before_task_runs', 'cases': cases, 'budget': 10,
        'captures': {case: str(folders[case]) for case in cases}, 'input_hashes': inputs,
        'code_sha256': code_hashes, 'new_LLM_calls': 0, 'runtime_labels': False,
        'verifier_runtime': False, 'reference_runtime': False,
        'arms': ['clause_union', 'scoped_union', 'scoped_witness'],
        'qualification': 'Use current material_roles to exclude source-only editors from both endpoints; retain source text and qualification reasons. domain.json.gz records the actual remapped candidate domain.',
        'query_rules': 'Markdown headings and parent bullets inherited. Actual declared/explicit public roots split a leaf with equal total leaf weight. Only exact heading identifiers found in operation/observation identities constrain namespace. No prose semantics, synonym list, API priority or framework-specific split.',
        'score': 'sum_query weight(query) * max_selected_package score(query, package); IDF term recall. Scope identifiers and explicit root constrain scoped arms. No relation atom count, availability denominator or uniform objective is mixed in.',
        'witness': 'One original occurrence input cone plus named observation ranges, a same-operation/port A+B proposed rebinding, or one supplied source adapter. Full input-cone words are used; exact port-only transplantation is not claimed. All historical source identities and actual candidate endpoints remain fixed.',
        'parser': 'Recompute existing program_profile once per program; assert captured call ranges. Reuse its occurrence-owned scalar_literals, embedded literals, input calls, input relations and observations. No second assignment parser or binding resolver. Restrict projected task roots and additional port atoms to their recorded occurrence source ranges.',
        'unsupported': ['contextual return instances remain unresolved', 'Rust adapter route/fact pointers absent from capture receive no fabricated source spans', 'existing program_profile can misbind Python class fields and Rust block shadowing; scalar sidecars retain that existing may-analysis limitation', 'projected observations and source adapters do not prove runtime identity, complete semantic relation, or correct oracle'],
        'timing': 'Includes captured data load, existing occurrence extraction, scoring, selection and output; excludes original recovery, source capture and Docker replay.',
        'evaluation': 'Separate subsequent review of each actual A+at-most-one-B packet; no cross-package material union.'})
    with ProcessPoolExecutor(max_workers=args.workers, max_tasks_per_child=1) as pool:
        summaries = list(pool.map(run, [(case, folders[case], output, public[case]) for case in cases]))
    write(output / 'summary.json', summaries)


if __name__ == '__main__':
    main()
