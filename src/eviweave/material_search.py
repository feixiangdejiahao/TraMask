"""Research pipeline: fixed Agent validation material to retrievable packages."""
from collections import defaultdict
import base64
import gc
import hashlib
import json
import multiprocessing
from pathlib import Path, PurePosixPath
import re
import resource
from time import perf_counter

from .anchors import SUFFIXES, _parser, edited_version_lines, parse_source
from .artifacts import read_json, write_json
from .material_package_io import write_material_packages
from .directed_index import queries_from_sources, search_materials
from .invocations import commands, in_scope
from .material_packages import build_packages
from .material_slice_pool import MaterialSlicePool
from .pre_slice import merge_ranges
from .pre_slice_queries import public_rules, role_points
from .slice_behavior import read_behavior_graph, write_behavior_graph
from .source_text import decode_material
from .test_units import discover
from .validation_materials import collection_sources, validation_candidates


def _index_worker(sources, queries, mode, out):
    # Equal grammar startup, separate cold syntax caches and separate RSS.
    started = perf_counter()
    for suffix in ('.py', '.go', '.rs', '.ts', '.tsx'):
        _parser(suffix)
    setup = perf_counter() - started
    result = search_materials(sources, queries, mode=mode)
    result['metrics'].update(grammar_setup_seconds=setup,
                             peak_rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    write_behavior_graph(out / (mode + '.json.gz'), result)


def _slice_cost(pool):
    return {'requests': len(pool.requests), 'views': len(pool.views),
            'parsed_source_versions': len(pool.slicer.cache),
            'parsed_source_bytes': sum(len(graph.raw) for graph in pool.slicer.cache.values()),
            'historical_program_contexts': len(pool.slicer.programs),
            'prepared_scopes': sum(len(program.prepared) for program in pool.slicer.programs.values()),
            'retained_graphs': len(pool.graphs)}


def _query_ranges(projections):
    requests = []
    for projection in projections:
        if projection['mode'] != 'program':
            continue
        inputs = set(projection['roles']['setup']) | set(projection['roles']['input'])
        spans = [projection['operation']['range']]
        spans.extend(span for node in projection['nodes'] if node['id'] in inputs for span in node['ranges'])
        requests.extend({'source': projection['material_source'], 'start': start, 'end': end}
                        for start, end in merge_ranges(spans))
    return requests


def _source_catalog(sources):
    return [{k: s[k] for k in ('id', 'path', 'kind', 'origin', 'context', 'authored', 'creator', 'creators')}
            for s in sources]


def _declaration_rules(changes, sources):
    rules = public_rules('', changes, sources, [], family=False)
    modified, owners = set(), set()
    for path, _, parsed in sources:
        for line in changes[path]:
            enclosing = [d for d in parsed['declarations'] if d['first_line'] <= line <= d['last_line']]
            if enclosing:
                declaration = min(enclosing, key=lambda d: d['end'] - d['start'])
                modified.add(declaration['name'])
                if declaration['owner'] is not None:
                    owners.add(declaration['owner'])
    calls = modified | owners
    for method, builtin in [('__str__', 'str'), ('__repr__', 'repr'), ('__len__', 'len'), ('__hash__', 'hash')]:
        if method in modified:
            calls.add(builtin)
    rules.update(calls=calls, protected=set(calls))
    return rules


def _patch_rules(data, patch_base_sources):
    inputs = Path(data['manifest']['replay']) / 'inputs'
    patch = (inputs / 'model.patch').read_bytes()
    before_changes, after_changes = edited_version_lines(patch.decode())
    before = read_behavior_graph(patch_base_sources)
    case = read_json(Path(data['manifest']['replay']) / 'plan.json')['case']
    assert before['case'] == case['id'] and before['base_commit'] == case['base_commit'], 'Patch cues require the task Git base'
    assert before['patch_sha256'] == hashlib.sha256(patch).hexdigest(), 'Base sources must belong to this Patch'
    submitted = read_json(Path(data['manifest_path']).parent / 'snapshots/submission.json')
    by_id = {s['id']: s for s in data['sources']}
    before_sources, after_sources, issues = [], [], list(before['missing'])
    for row in before['files']:
        text, error = decode_material(row['path'], base64.b64decode(row['raw_base64']))
        if error is not None:
            issues.append({'path': row['path'], 'version': 'git_base', 'reason': error})
            continue
        raw = text.encode()
        before_sources.append((row['path'], raw, parse_source(row['path'], raw)))
    for row in submitted['files']:
        path = row['path'].removeprefix('/app/')
        if row['kind'] != 'file' or path not in after_changes or PurePosixPath(path).suffix not in SUFFIXES:
            continue
        key = row['path'], row['sha256']
        if key not in data['version_sources']:
            failed = next(m for m in data['materials'] if m['kind'] == 'file' and
                          (m['path'], m['sha256']) == key and m['text'] is None)
            issues.append({'path': path, 'version': 'submission', 'reason': failed['source_error']})
            continue
        source = by_id[data['version_sources'][key]]
        after_sources.append((path, source['raw'], parse_source(path, source['raw'])))
    strict = {name: set() for name in ('calls', 'fields', 'tokens', 'protected')}
    wide = {name: set() for name in strict}
    for changes, sources in ((before_changes, before_sources), (after_changes, after_sources)):
        for name, values in _declaration_rules(changes, sources).items():
            strict[name].update(values)
        for name, values in public_rules((inputs / 'instruction.md').read_text(), changes, sources, [], family=False).items():
            wide[name].update(values)
    return strict, wide, issues


def _entry_points(source, carrier, rules, parsed):
    """Actual uses in this carrier, with a separately counted unmatched branch."""
    rows = role_points([{**source, 'parsed': parsed}], rules, precise=True)
    selected = sorted({(a, b) for points in rows.values() for _, _, a, b in points
                       if carrier['start'] <= a < b <= carrier['end']})
    if selected:
        return selected, 'patch_use'
    calls = {(a, b) for u in parsed['units'] for positions in u['calls'].values() for a, b in positions
             if carrier['start'] <= a < b <= carrier['end']}
    if not calls:
        calls = {(a, b) for u in parsed['units'] for positions in u['members'].values() for a, b in positions
                 if carrier['start'] <= a < b <= carrier['end']}
    return sorted(calls), 'unmatched_validation_diagnostic'


def _harnesses(data, source_id, parsed_tests):
    """Runner-selected definitions in the input's contemporaneous environment."""
    trajectory = data['trajectory']
    by_id = {s['id']: s for s in data['sources']}
    invocations = commands(data['actions'])['invocations']
    results = []
    for execution in data['input_consumers'][source_id]:
        event = trajectory.events[execution]
        name = Path(event['argv'][0]).name
        framework = ('go' if name.endswith('.test') else 'pytest'
                     if any(Path(a).stem == 'pytest' for a in event['argv']) else None)
        if framework is None:
            continue
        selected = [i for i in invocations if i['action_id'] == event['action'] and i['framework'] == framework]
        context = trajectory.context(execution)
        current = {(p, trajectory.materials[m]['sha256'])
                   for p, versions in context['source_versions'].items() for m in versions}
        for unit in data['manifest']['tests']:
            key = unit['path'], unit['source_sha256']
            if key not in current or key not in data['version_sources']:
                continue
            for invocation in selected:
                if not in_scope(unit, invocation):
                    continue
                argv = invocation['signal']['lexical_tokens']
                if framework == 'go':
                    patterns = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg == '-run']
                    patterns.extend(arg.partition('=')[2] for arg in argv if arg.startswith('-run='))
                    if patterns and not re.search(patterns[-1].split('/')[0], unit['name']):
                        continue
                source = by_id[data['version_sources'][key]]
                if source['id'] not in parsed_tests:
                    parsed_tests[source['id']] = discover(source['path'], source['raw'], normalized=True)
                definitions = parsed_tests[source['id']]
                if definitions['status'] != 'parsed':
                    continue
                for definition in definitions['units']:
                    if definition['id'] == unit['id']:
                        results.append({'source': source['id'], 'execution': execution,
                                        'range': definitions['ranges'][definition['id']],
                                        'basis': 'runner_selection_in_input_context'})
    unique = {(r['source'], r['execution'], tuple(r['range'])): r for r in results}
    return list(unique.values())


def collect_material_slices(manifest_path, out, *, patch_base_sources, entry_mode='patch_preferred',
                            stop_after_index=False, index_source=None):
    """Save Agent/supplement F and index inputs for independent comparison."""
    out = Path(out)
    out.mkdir(parents=True)
    started = perf_counter()
    write_json(out / 'stage.json', {'stage': 'load_sources'})
    data = collection_sources(manifest_path)
    assert data['manifest']['submission_state_validated'], 'Pilot uses the submitted Patch state'
    loaded = perf_counter()
    selection = validation_candidates(data['sources'], data['actions'], data['consumed_inputs'])
    selection['issues'] = data['authorship_issues'] + selection['issues']
    write_json(out / 'selection.json', selection)
    write_behavior_graph(out / 'source_catalog.json.gz', _source_catalog(data['sources']))
    carriers = [{'id': n, **row, 'views': [], 'entries': []}
                for n, row in enumerate(selection['candidates'])]
    by_id = {s['id']: s for s in data['sources']}
    assert entry_mode in {'patch_preferred', 'issue_patch'}
    patch_rules, issue_rules, cue_issues = _patch_rules(data, patch_base_sources)
    rules = patch_rules if entry_mode == 'patch_preferred' else issue_rules
    parsed, parsed_tests = {}, {}
    pool = MaterialSlicePool(data, out)
    seeds = []
    inputs = Path(data['manifest']['replay']) / 'inputs'
    for number, carrier in enumerate(carriers):
        write_json(out / 'stage.json', {'stage': 'agent_slices', 'completed': number,
                                        'total': len(carriers), 'carrier': carrier['id'],
                                        'source': carrier['source']})
        source = by_id[carrier['source']]
        input_mode = carrier['kind'] == 'validation_input'
        if input_mode:
            spans, entry_basis = [(carrier['start'], carrier['end'])], 'validation_input'
        elif PurePosixPath(source['path']).suffix in SUFFIXES:
            if source['id'] not in parsed:
                parsed[source['id']] = parse_source(source['path'], source['raw'])
            spans, entry_basis = _entry_points(source, carrier, rules, parsed[source['id']])
        else:
            spans, entry_basis = [(carrier['start'], carrier['end'])], 'unparsed_validation_program'
        carrier['entry_basis'] = entry_basis
        if not input_mode and source['id'] in parsed:
            _, strict_basis = _entry_points(source, carrier, patch_rules, parsed[source['id']])
            carrier['patch_selected'] = strict_basis == 'patch_use'
        else:
            carrier['patch_selected'] = False
        if entry_mode == 'issue_patch' and entry_basis == 'patch_use':
            carrier['entry_basis'] = 'issue_patch_use'
        if not spans:
            spans = [(carrier['start'], carrier['end'])]
            entry_basis = carrier['entry_basis'] = 'no_resolved_operation'
        records = ([row for execution in data['input_consumers'][source['id']]
                    for row in pool.slice(source['id'], spans, source_input=True, consumer_execution=execution)]
                   if input_mode else pool.slice(source['id'], spans))
        if input_mode:
            for harness in _harnesses(data, source['id'], parsed_tests):
                hsource = by_id[harness['source']]
                if hsource['id'] not in parsed:
                    parsed[hsource['id']] = parse_source(hsource['path'], hsource['raw'])
                hcarrier = {'start': harness['range'][0], 'end': harness['range'][1]}
                hspans, _ = _entry_points(hsource, hcarrier, rules, parsed[hsource['id']])
                rows = pool.slice(hsource['id'], hspans, consumer_execution=harness['execution']) if hspans else []
                # The input and its consumer belong to one seed material group.
                for row in rows:
                    row['materials'] = sorted(set(row['materials']) | {m for r in records for m in r['materials']})
                records.extend(rows)
        for record in records:
            carrier['views'].append(record['view'])
            carrier['entries'].extend(record['entry_ids'])
            seeds.append({'carrier': carrier['id'], **record})
    agent_done = perf_counter()
    agent_cost = _slice_cost(pool)
    write_json(out / 'stage.json', {'stage': 'save_agent_slices'})
    pool.save()
    agent_saved = perf_counter()
    queries = {name: set() for name in ('names', 'owners', 'fields', 'paths', 'seed_sources')}
    query_syntax = {}
    for seed in seeds:
        seed_ranges = [request for request in _query_ranges(pool.projections[p] for p in seed['projections'])
                       if request['source'] in by_id]
        request = queries_from_sources(data['sources'], seed_ranges, syntax_cache=query_syntax)
        for identity in seed['projections']:
            p = pool.projections[identity]
            request['names'].update(p['query_terms']['constructors'])
            request['fields'].update(p['query_terms']['fields'])
        request['seed_sources'].add(carriers[seed['carrier']]['source'])
        seed['query'] = {key: sorted(value) for key, value in request.items()}
        for key in queries:
            queries[key].update(request[key])
    queries['seed_sources'].update(c['source'] for c in carriers)
    query_done = perf_counter()
    write_behavior_graph(out / 'requests.json.gz', {'seeds': seeds,
                         'queries': {name: sorted(values) for name, values in queries.items()}})
    write_json(out / 'carriers.json', carriers)
    del query_syntax, parsed, parsed_tests
    indices = out / 'indices'
    if index_source is None:
        indices.mkdir()
        fork = multiprocessing.get_context('fork')
        for mode in ('eager', 'directed'):
            write_json(out / 'stage.json', {'stage': 'index', 'mode': mode})
            process = fork.Process(target=_index_worker, args=(data['sources'], queries, mode, indices))
            process.start()
            process.join()
            assert process.exitcode == 0, f'{mode} index failed; see worker traceback'
    else:
        index_source = Path(index_source).resolve()
        saved = read_json(index_source / 'index_summary.json')
        assert saved['phase'] == 'index' and saved['manifest'] == str(Path(manifest_path).resolve()), \
            'Index reuse requires a completed index of this immutable collection'
        assert read_behavior_graph(index_source / 'source_catalog.json.gz') == _source_catalog(data['sources']), \
            'Index reuse must preserve every historical source and environment'
        assert read_behavior_graph(index_source / 'requests.json.gz')['queries'] == {
            name: sorted(values) for name, values in queries.items()}, \
            'Index reuse requires exactly the same retrieval queries'
        indices.symlink_to(index_source / 'indices', target_is_directory=True)
    eager = read_behavior_graph(indices / 'eager.json.gz')
    directed = read_behavior_graph(indices / 'directed.json.gz')
    index_metrics = {'eager': eager['metrics'], 'directed': directed['metrics']}
    index_hit_sets_equal = {(h['source'], h['start'], h['end'], h['kind']) for h in eager['hits']} == {
        (h['source'], h['start'], h['end'], h['kind']) for h in directed['hits']}
    del eager
    indexed = perf_counter()
    index_summary = {'manifest': str(Path(manifest_path).resolve()), 'phase': 'index',
                   'shared_materials': [str(inputs / name) for name in ('instruction.md', 'model.patch')],
                   'source_versions': len(data['sources']),
                   'source_bytes': sum(len(source['raw']) for source in data['sources']),
                   'selection': selection['metrics'], 'selection_issues': selection['issues'],
                   'cue_issues': cue_issues, 'entry_mode': entry_mode,
                   'carriers': len(carriers),
                   'patch_selected_carriers': sum(carrier['patch_selected'] for carrier in carriers),
                   'agent_entry_points': len({identity for carrier in carriers for identity in carrier['entries']}),
                   'seed_groups': len(seeds), 'agent_slicing_cost': agent_cost,
                   'index': index_metrics, 'index_hit_sets_equal': index_hit_sets_equal,
                   'seconds': {'load': loaded - started, 'agent_and_entries': agent_done - loaded,
                               'agent_persistence': agent_saved - agent_done,
                               'query_generation': query_done - agent_saved,
                               'indices': indexed - query_done, 'total': indexed - started},
                   'stored_bytes': sum(path.stat().st_size for path in out.rglob('*') if path.is_file()),
                   'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   'new_llm_calls': 0,
                   'index_reuse': None if index_source is None else str(index_source)}
    write_json(out / 'index_summary.json', index_summary)
    if stop_after_index:
        write_json(out / 'stage.json', {'stage': 'index_saved'})
        return index_summary
    by_region = defaultdict(list)
    for identity, hit in enumerate(directed['hits']):
        by_region[hit['source'], hit['unit_start'], hit['unit_end']].append(identity)
    match_groups = []
    for number, ((identity, start, end), hit_ids) in enumerate(by_region.items()):
        write_json(out / 'stage.json', {'stage': 'supplement_slices', 'completed': number,
                                        'total': len(by_region), 'source': identity})
        source = by_id[identity]
        hits = [directed['hits'][i] for i in hit_ids]
        input_mode = all(h['kind'] in {'material', 'input_string'} for h in hits)
        spans = sorted({(h['start'], h['end']) for h in hits})
        for row in pool.slice(identity, spans, source_input=input_mode):
            # All provenance alternatives remain references to the saved index.
            match_groups.append({'row': {key: row[key] for key in ('view', 'materials', 'projections')},
                                 'hit_ids': hit_ids})
    sliced = perf_counter()
    write_json(out / 'stage.json', {'stage': 'save_slices'})
    pool.save()
    write_json(out / 'carriers.json', carriers)
    write_json(out / 'entries.json', pool.entries)
    checkpoint = {'seeds': [{key: seed[key] for key in ('carrier', 'view', 'materials', 'projections', 'query')}
                            for seed in seeds], 'match_groups': match_groups,
                  'f_files': sorted([path.name for path in out.iterdir() if path.name != 'stage.json'] +
                                    ['comparison_checkpoint.json.gz', 'slice_summary.json'])}
    write_behavior_graph(out / 'comparison_checkpoint.json.gz', checkpoint)
    shared = [str(inputs / 'instruction.md'), str(inputs / 'model.patch')]
    summary = {'manifest': str(Path(manifest_path).resolve()), 'shared_materials': shared,
               'patch_base_sources': str(Path(patch_base_sources).resolve()), 'cue_issues': cue_issues,
               'patch_cue_basis': 'changed_declarations_and_changed_line_field_uses',
               'entry_mode': entry_mode,
               'source_versions': len(data['sources']), 'source_bytes': sum(len(s['raw']) for s in data['sources']),
               'selection': selection['metrics'], 'selection_issues': selection['issues'],
               'carriers': len(carriers), 'patch_selected_carriers': sum(c['patch_selected'] for c in carriers),
               'seed_groups': len(seeds),
               'supplement_groups': sum(len(group['hit_ids']) for group in match_groups),
               'supplement_slice_groups': len(match_groups),
               'views': len(pool.views), 'projections': len(pool.projections),
               'slicing_cost': {'agent': agent_cost, 'total': _slice_cost(pool)},
               'index': index_metrics, 'index_hit_sets_equal': index_hit_sets_equal,
               'index_reuse': None if index_source is None else str(index_source),
               'seconds': {'load': loaded - started, 'agent_and_entries': agent_done - loaded,
                           'agent_persistence': agent_saved - agent_done,
                           'query_generation': query_done - agent_saved,
                           'indices': indexed - query_done, 'supplement_slices': sliced - indexed,
                           'slice_persistence': perf_counter() - sliced, 'total': perf_counter() - started},
               'stored_bytes': sum(path.stat().st_size for path in out.rglob('*') if path.is_file()),
               'peak_rss_kib': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
               'new_llm_calls': 0}
    write_json(out / 'slice_summary.json', summary)
    write_json(out / 'stage.json', {'stage': 'slices_saved'})
    return summary


def _checkpoint_matches(groups, hits):
    for group in groups:
        for identity in group['hit_ids']:
            yield {**group['row'], 'hit': hits[identity]}


def _output_storage(out):
    own, linked = 0, 0
    for path in out.rglob('*'):
        if path.is_symlink():
            target = path.resolve()
            linked += (sum(file.stat().st_size for file in target.rglob('*') if file.is_file())
                       if target.is_dir() else target.stat().st_size)
        elif path.is_file():
            own += path.stat().st_size
    return {'new_output_bytes': own, 'linked_f_bytes': linked, 'accessible_file_bytes': own + linked}


def compare_material_checkpoint(out):
    """Run H from the explicit F checkpoint, without loading graphs or A."""
    out = Path(out)
    started = perf_counter()
    summary = read_json(out / 'slice_summary.json')
    checkpoint = read_behavior_graph(out / 'comparison_checkpoint.json.gz')
    directed = read_behavior_graph(out / 'indices/directed.json.gz')
    fields = {'id', 'source', 'context', 'mode', 'operation', 'query_terms',
              'facts', 'shape_facts', 'signature', 'exact_signature'}
    projections = read_behavior_graph(out / 'projections.json.gz')
    for projection in projections.values():
        for key in list(projection):
            if key not in fields:
                del projection[key]
    loaded = perf_counter()
    write_json(out / 'stage.json', {'stage': 'compare_and_cluster'})
    packages = build_packages(checkpoint['seeds'],
                              _checkpoint_matches(checkpoint['match_groups'], directed['hits']),
                              projections, expansions=directed['expansions'])
    del checkpoint, directed, projections
    compared = perf_counter()
    write_json(out / 'stage.json', {'stage': 'save_packages', 'packages': packages['metrics'],
                                    'checkpoint_load_seconds': loaded - started,
                                    'compare_seconds': compared - loaded})
    write_material_packages(out / 'packages.json.gz', packages)
    summary['packages'] = packages['metrics']
    summary['seconds'].update(checkpoint_load=loaded - started, compare_packages=compared - loaded,
                              package_persistence=perf_counter() - compared,
                              total=summary['seconds']['total'] + perf_counter() - started)
    summary['storage'] = _output_storage(out)
    summary['stored_bytes'] = summary['storage']['new_output_bytes']
    summary['comparison_input_file_bytes'] = sum((out / name).stat().st_size for name in (
        'slice_summary.json', 'comparison_checkpoint.json.gz', 'indices/directed.json.gz', 'projections.json.gz'))
    summary['peak_rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    write_json(out / 'summary.json', summary)
    write_json(out / 'stage.json', {'stage': 'complete'})
    return summary


def run_material_search(manifest_path, out, *, patch_base_sources, entry_mode='patch_preferred', index_source=None):
    """No evaluation labels, Verifier or LLM enters this operation."""
    collect_material_slices(manifest_path, out, patch_base_sources=patch_base_sources,
                           entry_mode=entry_mode, index_source=index_source)
    # SourceGraph/AST and trajectory objects are not H inputs. Collect their
    # cycles after the F scope ends, then read only the saved comparison fields.
    gc.collect()
    return compare_material_checkpoint(out)
