"""Prepare source-bound manual reviews and aggregate the 88-case budget study.

This offline evaluator never supplies labels to selection. Historical reviews
are evidence leads; only explicitly authored current judgments are aggregated.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / 'results/behavioral_masking'
BASE = RESULTS / '20261110_sio_material_pilot_n88_r01/evaluation/requirements_assessed_20261111_r03.json'
RECIPES = RESULTS / '20261109_combination_alternatives_n88_r01/cases'
LATEST = RESULTS / '20261115_observation_roles_n18_r01/evaluation/independent_review_r01/matrix.json'
REFINEMENTS = {
    'S007/G1': RESULTS / '20261115_observation_partition_S007_independent_r01/requirements_S007_G1.json',
    'S034/G3': RESULTS / '20261115_observation_material_adjudication_r01/requirements_S034_G3.json',
    'S073/G1': RESULTS / '20261115_observation_partition_S073_scope_review_r01/requirements_S073_G1.json',
}
PRIOR_MATRICES = [
    RESULTS / '20261115_field_view_fusion_n18_r02/evaluation/independent_review_r01/matrix.json',
    LATEST,
]
BUDGETS = (5, 10, 20)
ARMS = [(f'budget_{k}', k, 'K_specific_RRF') for k in BUDGETS] + [
    (f'fixed_20_prefix_{k}', k, 'fixed20_prefix') for k in BUDGETS]


def read(path):
    if path.suffix == '.gz':
        with gzip.open(path, 'rt') as stream:
            return json.load(stream)
    return json.loads(path.read_text())


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode()).hexdigest()


def write(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def receipt(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}


def freeze_requirements(run):
    base = read(BASE)
    families = {row['family_key']: row for row in base['families']}
    overlays = {}
    for row in read(LATEST):
        key = row['family']
        value = {'title': row['title'], 'information_items': row['information_items']}
        if key in overlays:
            assert overlays[key] == value, f'Conflicting latest requirements: {key}'
        overlays[key] = value
    assert len(overlays) == 35
    sources = [BASE, LATEST]
    for key, value in overlays.items():
        families[key].update(value)
        families[key]['current_information_source'] = str(LATEST)
    for key, path in REFINEMENTS.items():
        families[key].update(read(path))
        families[key]['current_information_source'] = str(path)
        sources.append(path)
    # The addendum makes explicit how existing tokens and full output can be
    # reused. It changes neither the required domain information nor the oracle.
    addendum = RESULTS / '20261115_observation_consistency_addendum_r01/report.txt'
    sources.append(addendum)
    families['S034/G3']['current_boundary_note'] = (
        'Existing fr tokens may be reused within an existing two-track template; '
        'an existing width may move to the same-package column parent and inner '
        'width may be deleted. Complete actual render output preserves positions; '
        'split/indexOf and correct expected 15 are not additional requirements.')
    assert len(families) == 132 and len({r['case'] for r in families.values()}) == 80
    value = {
        'cohort_cases': [f'S{i:03d}' for i in range(1, 89)],
        'no_core_cases': base['no_core_cases'],
        'families': list(families.values()),
        'source_material_registry': base['source_material_registry'],
        'assessment_rules': base['assessment_rules'] + [
            'One actual eligible A plus at most one B and its explicit parts; A must contribute target information.',
            'Allow finite code-template reuse, rebinding, deletion and reordering; no invented domain API/value and no third material.',
            'A family succeeds when one selected package supplies all required information items; never union different output packages.',
            'Correct oracle, generated tests and execution are not evaluated.',
            'Any-family and all-families trajectory metrics exclude eight no-core cases from their 80-case denominator; also report numerator/88.',
            'Prior material IDs and exact-package reviews are leads. Current manual judgments remain required.',
        ],
        'budget_arms': [{'name': name, 'budget': k, 'protocol': protocol}
                        for name, k, protocol in ARMS],
        'source_receipts': [receipt(p) for p in sources],
        'new_LLM_calls': 0,
        'selection_reads_this_file': False,
    }
    evaluation = run / 'evaluation'
    evaluation.mkdir(parents=True, exist_ok=True)
    write(evaluation / 'requirements.json', value)
    print(json.dumps({'families': 132, 'core_cases': 80, 'no_core_cases': base['no_core_cases']}))


def source_pieces(program, sources):
    """Read exactly the declared primary ranges and explicit attachments."""
    pieces = []
    for index, part in enumerate([program, *program['parts']]):
        source = sources[part['source']]
        raw = source['text'].encode()
        assert hashlib.sha256(raw).hexdigest() == source['sha256'], part['source']
        assert all(0 <= start <= stop <= len(raw) for start, stop in part['ranges'])
        text = b'\n'.join(raw[start:stop] for start, stop in part['ranges']).decode()
        if index == 0:
            assert source['path'] == program['path'] and source['sha256'] == program['sha256']
            assert text == program['text'], program['id']
        pieces.append({'piece': index, 'role': 'primary' if index == 0 else 'part',
                       'source': part['source'], 'path': source['path'],
                       'sha256': source['sha256'], 'ranges': part['ranges'], 'text': text})
    return pieces


def package_identity(choice, programs):
    return digest({'A': programs[choice['A']],
                   'B': None if choice['B'] is None else programs[choice['B']]})


def prior_hints(case, current_packages):
    """Exact complete-program identity offers a lead, never an automatic verdict."""
    hints = []
    for path in PRIOR_MATRICES:
        rows = [r for r in read(path) if r['case'] == case]
        root = path.parents[2]
        for mode in sorted({r['mode'] for r in rows}):
            folder = root / mode / 'cases' / case
            programs = {p['id']: p for p in read(folder / 'programs.json.gz')}
            candidates = read(folder / 'candidates.json.gz')
            for row in (r for r in rows if r['mode'] == mode):
                if row['confirmed']:
                    pairs = {(p['A'], p['B']) for p in row['proofs']}
                    reviewed = [c for c in candidates if (c['A'], c['B']) in pairs]
                    assert reviewed, (path, row['family'], mode)
                else:
                    reviewed = candidates
                for choice in reviewed:
                    key = package_identity(choice, programs)
                    if key in current_packages:
                        hints.append({'family': row['family'], 'package': key,
                            'prior_sufficient': row['confirmed'], 'prior_rank': choice['rank'],
                            'prior_mode': mode, 'prior_matrix': receipt(path),
                            'reason': row['reason'], 'status': 'manual_confirmation_required'})
    return hints


def prepare_case(run, case, requirements, *, arms=ARMS, execution_inputs=False):
    families = [row for row in requirements['families'] if row['case'] == case]
    selection = run / 'selection'
    source = selection / 'cases' / case
    program_rows = read(source / 'programs.json.gz')
    programs = {p['id']: p for p in program_rows}
    sources = read(source / 'sources.json.gz')
    required_sources = {piece['source'] for program in program_rows
                        for piece in [program, *program['parts']]}
    if execution_inputs and required_sources - sources.keys():
        sources.update(read(source / 'derived_sources.json.gz'))
    assert required_sources <= sources.keys(), 'Every selected material source has retained bytes'
    selection_identity = {'directory': str(selection.resolve()),
        'programs_sha256': digest(program_rows), 'sources_sha256': digest(sources), 'arms': {}}
    packages, arm_rows, used = {}, {}, set()
    for arm, budget, _ in arms:
        path = selection / arm / 'cases' / case / 'candidates.json.gz'
        candidates = read(path)
        selection_identity['arms'][arm] = digest(candidates)
        assert len(candidates) <= budget
        assert [c['rank'] for c in candidates] == list(range(1, len(candidates) + 1))
        arm_rows[arm] = []
        for row in candidates:
            assert programs[row['A']]['agent_eligible'], row['A']
            identity = package_identity(row, programs)
            arm_rows[arm].append({'rank': row['rank'], 'package': identity,
                                  'candidate_id': row['id']})
            packages.setdefault(identity, {'package': identity, 'A': row['A'], 'B': row['B'],
                                          'appearances': []})['appearances'].append(
                {'arm': arm, 'rank': row['rank']})
            used.update(p for p in (row['A'], row['B']) if p is not None)
    out = run / 'evaluation/cases' / case
    out.mkdir(parents=True)
    material_dir = out / 'materials'
    material_dir.mkdir()
    materials = {}
    for identity in sorted(used):
        program = programs[identity]
        pieces = source_pieces(program, sources)
        for piece in pieces:
            filename = f'{identity}_{piece["piece"]}.txt'
            with (material_dir / filename).open('x') as stream:
                stream.write(piece['text'])
            piece['file'] = 'materials/' + filename
        materials[identity] = {'program': program, 'complete_program_sha256': digest(program),
                               'pieces': pieces}
    packet = {'case': case, 'requirements_sha256': digest(requirements),
              'selection_identity': selection_identity,
              'scope': 'no_core_family' if not families else 'core_material_sufficiency',
              'families': families, 'arms': arm_rows, 'packages': list(packages.values()),
              'materials': materials, 'prior_exact_package_hints': prior_hints(case, packages),
              'historical_manual_lead': str(RECIPES / case / 'manual_review.json'),
              'historical_lead_warning': 'Old recipes can invent stimuli or infer oracle; not a current sufficiency verdict.',
              'rules': requirements['assessment_rules']}
    write(out / 'packet.json', packet)
    write(out / 'judgment_template.json', {
        'case': case, 'reviewer': '', 'requirements_sha256': digest(requirements),
        'package_reviews': [],
        'entry_schema': {
            'family': 'Sxxx/Gn', 'package': 'packet package digest', 'sufficient': True,
            'agent_contribution': 'How A contributes required information',
            'reason': 'Source-based conclusion and permitted same-package edits',
            'items': [{'id': 'Sxxx/Gn/In', 'present': True,
                       'evidence': [{'program': 'material program ID', 'piece': 0,
                                     'quote': 'Exact contiguous quote from this piece'}],
                       'reason': 'Why retained information meets this item'}],
        },
        'review_instructions': [
            'A positive package must review all five items and give A contribution.',
            'A negative package may name one or more absent required items with reasons.',
            'If A is not a validation program, a negative review may instead give qualification_failure and empty items.',
            'For a negative family/arm verdict every selected package needs a negative judgment.',
            'A positive family/arm needs one positive package; other packages may remain unreviewed.',
            'Historical exact-package hints need explicit current human/agent confirmation.',
        ],
    })
    lines = [f'{case}: {len(families)} core families; {len(packages)} distinct actual packages.', '',
             'Read packet.json requirements and rules. Material files contain only declared ranges and explicit parts.',
             'Do not combine separate packages. Historical records and exact matches are leads, not verdicts.', '']
    for family in families:
        lines.append(f'{family["family_key"]}: {family["title"]}')
        lines.extend(f'  {item["id"]}: {item["requirement"]}' for item in family['information_items'])
    lines.append('')
    for package in packages.values():
        lines.extend([f'PACKAGE {package["package"]}',
                      f'A={package["A"]} B={package["B"]}',
                      'Ranks: ' + ', '.join(f'{x["arm"]}:{x["rank"]}' for x in package['appearances'])])
        for endpoint in (package['A'], package['B']):
            if endpoint is not None:
                for piece in materials[endpoint]['pieces']:
                    lines.append(f'  {endpoint} piece{piece["piece"]}: {piece["path"]} {piece["ranges"]} -> {piece["file"]}')
    with (out / 'review.txt').open('x') as stream:
        stream.write('\n'.join(lines) + '\n')
    print(json.dumps({'case': case, 'families': len(families), 'packages': len(packages),
                      'programs': len(materials), 'exact_prior_hints': len(packet['prior_exact_package_hints'])}))


def load_reviews(run, review_paths, requirements):
    requirement_hash = digest(requirements)
    judgments = {}
    for path in review_paths:
        review = read(path)
        assert review['requirements_sha256'] == requirement_hash, path
        assert review['reviewer'], path
        packet = read(run / 'evaluation/cases' / review['case'] / 'packet.json')
        package_map = {p['package']: p for p in packet['packages']}
        family_map = {f['family_key']: f for f in packet['families']}
        for row in review['package_reviews']:
            key = review['case'], row['family'], row['package']
            assert key not in judgments, f'Duplicate judgment: {key}'
            package = package_map[row['package']]
            family = family_map[row['family']]
            items = {item['id']: item for item in row['items']}
            required = {item['id'] for item in family['information_items'] if item['required']}
            assert set(items) <= required and len(items) == len(row['items']), key
            assert type(row['sufficient']) is bool and row['reason'], key
            endpoints = {package['A'], package['B']} - {None}
            for item in items.values():
                assert type(item['present']) is bool and item['reason'], key
                if item['present']:
                    assert item['evidence'], key
                for evidence in item['evidence']:
                    assert evidence['program'] in endpoints, key
                    piece = packet['materials'][evidence['program']]['pieces'][evidence['piece']]
                    assert evidence['quote'] and evidence['quote'] in piece['text'], key
            if row['sufficient']:
                assert set(items) == required and all(item['present'] for item in items.values()), key
                assert row['agent_contribution'], key
                assert any(e['program'] == package['A'] for item in items.values() for e in item['evidence']), key
            else:
                assert any(not item['present'] for item in items.values()) or row.get('qualification_failure'), key
            judgments[key] = {**row, 'reviewer': review['reviewer'], 'review_source': str(path)}
    return judgments


def aggregate(run, review_paths, output, *, arms=ARMS):
    requirements = read(run / 'evaluation/requirements.json')
    requirement_hash = digest(requirements)
    judgments = load_reviews(run, review_paths, requirements)
    matrix, case_rows, unresolved = [], [], []
    for case in requirements['cohort_cases']:
        packet = read(run / 'evaluation/cases' / case / 'packet.json')
        assert packet['requirements_sha256'] == requirement_hash
        for arm, budget, protocol in arms:
            selected = packet['arms'][arm]
            outcomes = []
            for family in packet['families']:
                key = family['family_key']
                reviewed = [judgments[(case, key, p['package'])] for p in selected
                            if (case, key, p['package']) in judgments]
                positives = [r for r in reviewed if r['sufficient']]
                complete = bool(positives) or len(reviewed) == len(selected)
                if not complete:
                    unresolved.append({'case': case, 'family': key, 'arm': arm,
                        'unreviewed_packages': [p['package'] for p in selected
                            if (case, key, p['package']) not in judgments]})
                outcomes.append(bool(positives))
                matrix.append({'case': case, 'family': key, 'arm': arm, 'budget': budget,
                    'protocol': protocol, 'sufficient': bool(positives),
                    'proof_packages': [r['package'] for r in positives],
                    'reviewed_packages': len(reviewed), 'selected_packages': len(selected)})
            case_rows.append({'case': case, 'arm': arm, 'budget': budget, 'protocol': protocol,
                'scope': packet['scope'], 'families': len(outcomes), 'covered_families': sum(outcomes),
                'any_family': bool(outcomes) and any(outcomes),
                'all_families': bool(outcomes) and all(outcomes), 'selected_packages': len(selected)})
    if unresolved:
        raise ValueError(json.dumps({'unreviewed_family_arms': len(unresolved),
                                     'first_unresolved': unresolved[:8]}, ensure_ascii=False))
    summary = {'cohort_cases': 88, 'core_cases': 80, 'core_families': 132,
               'no_core_cases': requirements['no_core_cases'], 'new_LLM_calls': 0,
               'oracle_correctness_evaluated': False, 'generated_or_executed_tests': False,
               'manual_package_judgments': len(judgments), 'arms': {}}
    for arm, budget, protocol in arms:
        rows = [r for r in case_rows if r['arm'] == arm]
        any_count = sum(r['any_family'] for r in rows)
        all_count = sum(r['all_families'] for r in rows)
        summary['arms'][arm] = {'budget': budget, 'protocol': protocol,
            'covered_families': sum(r['covered_families'] for r in rows),
            'family_denominator': 132, 'any_family_cases': any_count, 'all_families_cases': all_count,
            'some_but_not_all_cases': any_count - all_count, 'no_family_cases': 80 - any_count,
            'core_case_denominator': 80, 'raw_cohort_denominator': 88,
            'selected_packages': sum(r['selected_packages'] for r in rows)}
    output.mkdir(parents=True)
    write(output / 'matrix.json', matrix)
    write(output / 'cases.json', case_rows)
    write(output / 'summary.json', summary)
    write(output / 'review_sources.json', [receipt(p) for p in review_paths])
    print(json.dumps(summary, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run', type=Path, required=True)
    parser.add_argument('--primary-budget', type=int)
    parser.add_argument('--execution-inputs', action='store_true')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('requirements')
    packets = sub.add_parser('packets')
    packets.add_argument('--cases', nargs='+', required=True)
    final = sub.add_parser('aggregate')
    final.add_argument('--reviews', type=Path, nargs='+', required=True)
    final.add_argument('--out', type=Path, required=True)
    check = sub.add_parser('check')
    check.add_argument('--reviews', type=Path, nargs='+', required=True)
    args = parser.parse_args()
    run = args.run.resolve()
    arms = (ARMS if args.primary_budget is None else [
        (f'budget_{args.primary_budget}', args.primary_budget, 'K_specific_RRF')])
    if args.command == 'requirements':
        freeze_requirements(run)
    elif args.command == 'packets':
        requirements = read(run / 'evaluation/requirements.json')
        assert len(args.cases) == len(set(args.cases))
        assert set(args.cases) <= set(requirements['cohort_cases'])
        for case in args.cases:
            prepare_case(run, case, requirements, arms=arms, execution_inputs=args.execution_inputs)
    elif args.command == 'aggregate':
        aggregate(run, args.reviews, args.out.resolve(), arms=arms)
    else:
        judgments = load_reviews(run, args.reviews, read(run / 'evaluation/requirements.json'))
        print(json.dumps({'validated_manual_package_judgments': len(judgments),
                          'cases': sorted({key[0] for key in judgments})}))


if __name__ == '__main__':
    main()
