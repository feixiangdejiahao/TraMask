#!/usr/bin/env python3
"""Locate reviewed evidence at each material-pilot stage, for later review.

Quote locations are not an information-sufficiency verdict. Candidate packages
are evaluated separately; this script never unions different packages to make
an otherwise unsupported package pass.

Package stages and cost scopes contain actual package IDs. package_catalog
retains their view members and references shared location_sets/package_costs;
material_domains maps those views to the document ranges used by the locator.
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'src'), str(ROOT / 'scripts')]
from eviweave.artifacts import read_json, read_manifest
from eviweave.blobs import CHUNK_SIZE
from eviweave.history import read_context, read_source_bytes
from eviweave.material_package_io import membership_path, read_package_materials
from eviweave.source_text import decode_material
from eviweave.targets import read_target_source
from result_paths import canonical_path

AGENT = {'agent_validation', 'temporary_probe'}
CODE_DATA = AGENT | {'repo_test', 'implementation', 'fixture_or_snapshot', 'runtime_output'}


def read(path):
    return json.loads(gzip.decompress(path.read_bytes()) if path.suffix == '.gz' else path.read_bytes())


def save(path, value):
    raw = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    path.write_bytes(gzip.compress(raw, mtime=0) if path.suffix == '.gz' else raw + b'\n')


def quote_role(ref):
    quote = ref['quote'].strip()
    header = ('\n' not in quote and re.match(r'^(?:def|func|fn|function)\s+', quote)
              and (quote.endswith(('{', ':')) or not any(c in quote for c in '{}:')))
    if (len(re.sub(r'\s+', '', quote)) < 12 or re.fullmatch(r'[\w.$:]+', quote)
            or header):
        return 'marker'
    if ref['channel'] == 'output' and re.fullmatch(
            r'(?:.*\b(?:PASSED|ALL PASSED)|\d+ passed(?: in .*)?|--- PASS:.*)', quote):
        return 'execution_outcome'
    return 'content'


class Documents:
    """One read cache and source-coordinate table for this evaluated case."""
    def __init__(self):
        self.raw, self.metadata, self.keys, self.cache, self.jsons, self.binary, self.hashes = [], [], {}, {}, {}, {}, {}
        self.origins, self.slices, self.addresses = [], {}, {}

    def add(self, origin, *, path='', span=None, kind='source', raw=None):
        source = origin['source']
        address = tuple(sorted(origin.items()))
        if address not in self.addresses:
            filename, separator, fragment = source.partition('#')
            canonical = {**origin, 'source': str(canonical_path(filename)) + separator + fragment}
            self.addresses[address] = canonical, json.dumps(canonical, sort_keys=True), fragment
        origin, origin_key, fragment = self.addresses[address]
        key = origin_key, path
        if key not in self.cache:
            if raw is None:
                if 'inline' in origin or 'write' in origin:
                    raw = read_target_source(origin).encode()
                elif fragment and '/' not in fragment.removeprefix('/'):
                    raw = read_context(origin['source']).encode()
                else:
                    raw = read_source_bytes(origin['source'], documents=self.jsons)
            if path:
                text, error = decode_material(path, raw)
                if text is not None:
                    raw = text.encode()
                self.binary[key] = text is None or b'\0' in raw
            else:
                try:
                    raw.decode('utf-8')
                    self.binary[key] = b'\0' in raw
                except UnicodeDecodeError:
                    self.binary[key] = True
            self.cache[key] = raw
            self.hashes[key] = hashlib.sha256(raw).hexdigest()
        raw = self.cache[key]
        start, end = (0, len(raw)) if span is None else span
        identity = key, start, end
        if identity not in self.keys:
            self.keys[identity] = len(self.raw)
            content_range = self.hashes[key], start, end
            if content_range not in self.slices:
                self.slices[content_range] = raw[start:end]
            self.raw.append(self.slices[content_range])
            self.origins.append(key[0])
            interpretation = ('original_reasoning' if source.endswith('/reasoning_content') else
                              'original_step_message' if '#/steps/' in source else
                              'recorded_output' if 'archived_expected.json' in source else
                              'replay_output' if source.endswith('/output.bin') else kind)
            self.metadata.append({'id': len(self.raw) - 1, 'origin': origin, 'path': path,
                                  'range': [start, end], 'kind': interpretation,
                                  'binary': self.binary[key],
                                  'content_sha256': self.hashes[key]})
        return self.keys[identity]


def reference_metadata(uri, documents, sizes):
    """Inspect an A IO reference without loading its file or stream bytes."""
    filename, _, fragment = uri.partition('#')
    path = Path(filename)
    if path not in documents:
        documents[path] = read_json(path)
    collection, key = fragment.removeprefix('/').split('/')
    row = documents[path][collection][key if collection == 'materials' else int(key)]
    digest = row['sha256']
    store_key = path.parent, digest
    if store_key not in sizes:
        if 'bytes' in row:
            sizes[store_key] = row['bytes']
        else:
            chunks = read_json(path.parent / 'blobs' / digest)
            sizes[store_key] = ((len(chunks) - 1) * CHUNK_SIZE
                               + (path.parent / 'blobs/chunks' / chunks[-1]).stat().st_size) if chunks else 0
    return {'source': uri, 'path': row['path'], 'sha256': digest, 'bytes': sizes[store_key]}


def material_bytes(domain, documents):
    """Size of retained material ranges, rather than physical evaluator IO."""
    intervals, references = defaultdict(list), set()
    for identity in domain:
        row = documents.metadata[identity]
        intervals[row['content_sha256']].append(row['range'])
        references.add(documents.origins[identity])
    total = 0
    for ranges in intervals.values():
        end = 0
        for start, stop in sorted(ranges):
            total += max(0, stop - max(start, end))
            end = max(end, stop)
    return {'material_references': len(references), 'unique_contents': len(intervals),
            'deduplicated_material_bytes': total}


def prepare_materials(review, corrections, sid):
    materials = {m['id']: dict(m) for m in review['materials']}
    for change in corrections:
        if change['case'] != sid:
            continue
        material = materials[change['material']]
        material['kind'] = change['new_kind']
        if 'alias_of' in change:
            materials[change['alias_of']]['refs'] = [*materials[change['alias_of']]['refs'], *material['refs']]
    return materials


def locate(documents, materials):
    bits, matches, markers = [0] * len(documents.raw), [], []
    positions = {mid: number for number, mid in enumerate(sorted(materials))}
    contents = {documents.hashes[key]: raw for key, raw in documents.cache.items()}
    content_docs = defaultdict(list)
    for doc, meta in enumerate(documents.metadata):
        if not meta['binary']:
            content_docs[meta['content_sha256']].append(doc)
    normalized, quote_locations = {}, {}

    def occurrences(raw, needle):
        starts, offset = [], raw.find(needle)
        while offset >= 0:
            starts.append(offset)
            offset = raw.find(needle, offset + 1)
        return starts

    def find(needle):
        if needle in quote_locations:
            return quote_locations[needle]
        found = []
        compact = re.sub(rb'\s+', b'', needle)
        for digest, docs in content_docs.items():
            raw = contents[digest]
            exact = occurrences(raw, needle) if needle else []
            remaining = []
            for doc in docs:
                start, end = documents.metadata[doc]['range']
                index = bisect_left(exact, start)
                if not needle or index < len(exact) and exact[index] + len(needle) <= end:
                    found.append([doc, 'exact'])
                else:
                    remaining.append(doc)
            if not compact or not remaining:
                continue
            if digest not in normalized:
                chunks, compact_starts, raw_starts, offset = [], [], [], 0
                for match in re.finditer(rb'\S+', raw):
                    chunks.append(match.group())
                    compact_starts.append(offset)
                    raw_starts.append(match.start())
                    offset += match.end() - match.start()
                normalized[digest] = b''.join(chunks), compact_starts, raw_starts
            text, compact_starts, raw_starts = normalized[digest]
            starts, ends = [], []
            for offset in occurrences(text, compact):
                first = bisect_right(compact_starts, offset) - 1
                last_offset = offset + len(compact) - 1
                last = bisect_right(compact_starts, last_offset) - 1
                starts.append(raw_starts[first] + offset - compact_starts[first])
                ends.append(raw_starts[last] + last_offset - compact_starts[last] + 1)
            for doc in remaining:
                start, end = documents.metadata[doc]['range']
                index = bisect_left(starts, start)
                if index < len(starts) and ends[index] <= end:
                    found.append([doc, 'whitespace_normalized'])
        quote_locations[needle] = sorted(found)
        return quote_locations[needle]

    for mid, material in materials.items():
        for number, ref in enumerate(material['refs']):
            found = find(ref['quote'].encode())
            role = quote_role(ref)
            if role == 'content':
                for doc, _ in found:
                    bits[doc] |= 1 << positions[mid]
            entry = {'material': mid, 'reference': number, 'role': role, 'locations': found}
            (matches if role == 'content' else markers).append(entry)
    return bits, positions, {'content': matches, 'markers_and_outcomes': markers,
                             'search': {'unique_text_contents': len(content_docs),
                                        'unique_quotes': len(quote_locations),
                                        'document_ranges': sum(map(len, content_docs.values()))}}


def domain_mask(domain, bits):
    result = 0
    for doc in domain:
        result |= bits[doc]
    return result


def assess(domains, bits, positions, groups, materials, *, anchor=False):
    return assess_masks(((identity, domain_mask(domain, bits)) for identity, domain in domains),
                        positions, groups, materials, anchor=anchor, locations=True)


def assess_masks(domains, positions, groups, materials, *, anchor=False, locations=False):
    requirements = []
    for group in groups:
        all_refs, code_refs, agent_refs = 0, 0, 0
        for mid in group['materials']:
            bit = 1 << positions[mid]
            all_refs |= bit
            if materials[mid]['kind'] in CODE_DATA:
                code_refs |= bit
            if materials[mid]['kind'] in AGENT:
                agent_refs |= bit
        requirements.append((group['id'], all_refs, code_refs, agent_refs))
    witnesses = {'all_reference': {}, 'code_data': {}}
    package_locations, count, seen_masks = [], 0, set()
    for identity, mask in domains:
        count += 1
        if locations:
            package_locations.append({'id': identity, 'materials_located': [mid for mid, p in positions.items()
                                                                          if mask & (1 << p)]})
        if mask in seen_masks:
            continue
        seen_masks.add(mask)
        for gid, all_refs, code_refs, agent_refs in requirements:
            for scope, required in [('all_reference', all_refs), ('code_data', code_refs)]:
                passed = bool(mask & agent_refs) if anchor else bool(required) and mask & required == required
                if passed and gid not in witnesses[scope]:
                    witnesses[scope][gid] = identity
    return {'status': 'locations_supported' if witnesses['code_data'] else 'review_required',
            'domain_count': count, 'witnesses': witnesses}, package_locations


def evaluate_case(sid, directory, review, groups, families, corrections):
    documents = Documents()
    materials = prepare_materials(review, corrections, sid)
    catalog = read(directory / 'source_catalog.json.gz')
    source_by_id = {row['id']: row for row in catalog}
    source_docs = {row['id']: documents.add(row['origin'], path=row['path'], kind=row['kind']) for row in catalog}
    summary = read(directory / 'summary.json')
    shared = {documents.add({'source': uri}, kind='shared_public_context') for uri in summary['shared_materials']}
    original = {documents.add({'source': str(canonical_path(review['fulltext']))}, kind='original_trajectory')}
    unreadable = []
    for material in materials.values():
        for ref in material['refs']:
            if 'path' in ref:
                path = canonical_path(ref['path'])
                if path.is_file():
                    original.add(documents.add({'source': str(path)}, kind='review_reference'))
                else:
                    unreadable.append({'material': material['id'], 'source': str(path), 'reason': 'referenced_file_absent'})
    pool = set(source_docs.values()) | shared
    manifest = read_manifest(summary['manifest'])
    replay = Path(manifest['replay'])
    for action in read_json(replay / 'plan.json')['action_ids']:
        call = replay / 'runtime/calls' / action
        pool.add(documents.add({'source': str(call / 'command.sh')}, kind='recorded_command'))
        expected = read_json(call / 'archived_expected.json')
        for field in ('output', 'output_head', 'output_tail'):
            if field in expected:
                pool.add(documents.add({'source': str(call / 'archived_expected.json') + '#/' + field},
                                       raw=expected[field].encode(), kind='recorded_output'))
        pool.add(documents.add({'source': str(call / 'output.bin')}, kind='replay_output'))
    original_atif = replay / 'inputs/trajectory.json'
    if original_atif not in documents.jsons:
        documents.jsons[original_atif] = read_json(original_atif)
    for number, step in enumerate(documents.jsons[original_atif]['steps']):
        for field in ('message', 'reasoning_content'):
            if field in step and isinstance(step[field], str) and step[field].strip():
                pool.add(documents.add({'source': str(original_atif) + f'#/steps/{number}/{field}'},
                                       kind='original_step_pool'))
    views = read(directory / 'views.json.gz')
    view_docs, view_contexts = {}, {}
    execution_files, context_references, io_metadata, io_sizes = {}, {}, {}, {}
    for view in views:
        domain = set()
        for file in view['files']:
            for span in file['ranges']:
                domain.add(documents.add(file['origin'], path=file['path'], span=span, kind='slice'))
        domain.update(documents.add({'source': attachment['source']}, kind='attachment')
                      for attachment in view['attachments'])
        domain.update(documents.add({'source': uri}, kind='step_context') for uri in view['step_contexts'])
        view_docs[str(view['id'])] = domain
        view_contexts[str(view['id'])] = set()
        if 'execution_context_ref' in view:
            reference = view['execution_context_ref']
            filename, _, fragment = reference.partition('#')
            if filename not in execution_files:
                execution_files[filename] = read(directory / filename)
            context = execution_files[filename][fragment.removeprefix('/')]
            view_contexts[str(view['id'])].add(reference)
            if reference not in context_references:
                context_references[reference] = set(context['inputs'] + context['outputs'])
                for uri in context_references[reference]:
                    if uri not in io_metadata:
                        io_metadata[uri] = reference_metadata(uri, documents.jsons, io_sizes)
    del views
    carriers = read(directory / 'carriers.json')
    entries = read(directory / 'entries.json')
    carrier_domains, entry_domains, agent_domains = [], [], []
    for carrier in carriers:
        source = source_by_id[carrier['source']]
        span = {documents.add(source['origin'], path=source['path'], span=[carrier['start'], carrier['end']], kind='agent_carrier')}
        carrier_domains.append((carrier['id'], span))
        if any(entries[e]['status'] in {'mapped', 'input_material', 'data_material'} for e in carrier['entries']):
            entry_domains.append((carrier['id'], span))
        agent_domains.append((carrier['id'], set().union(*(view_docs[str(v)] for v in carrier['views']))))
    indices = {mode: read(directory / 'indices' / (mode + '.json.gz')) for mode in ('eager', 'directed')}
    hit_domains, hit_range_domains = {}, {}
    agent_pool = set().union(*(domain for _, domain in agent_domains)) | shared
    for mode, index in indices.items():
        hits = set(agent_pool)
        for hit in index['hits']:
            source = source_by_id[hit['source']]
            hits.add(documents.add(source['origin'], path=source['path'],
                                   span=[hit['unit_start'], hit['unit_end']], kind=mode + '_match'))
        hit_range_domains[mode] = hits
        hit_domains[mode] = agent_pool | {source_docs[hit['source']] for hit in index['hits']}
    packages = read_package_materials(directory / 'packages.json.gz')

    # Inspect only known reference paths/hashes in the candidate's IO domain.
    # These documents never enter an explicit package or its final coverage.
    context_only = set()
    target_hashes, target_paths = set(), set()
    for material in materials.values():
        if material['kind'] not in CODE_DATA:
            continue
        if 'artifact' in material and material['artifact']:
            target_paths.add(material['artifact'].removeprefix('/app/'))
        for ref in material['refs']:
            if 'path' in ref:
                name = Path(ref['path']).name
                if re.fullmatch(r'[0-9a-f]{64}', name):
                    target_hashes.add(name)
    for uri, info in io_metadata.items():
        if (info['sha256'] in target_hashes or
                any(info['path'] == path or info['path'].endswith('/' + path) for path in target_paths)):
            context_only.add(documents.add({'source': uri}, path=info['path'], kind='context_only'))

    def package_cost(members, domain):
        contexts = set().union(*(view_contexts[v] for v in members))
        refs = set().union(*(context_references[c] for c in contexts))
        contents = {io_metadata[uri]['sha256']: io_metadata[uri]['bytes'] for uri in refs}
        return {'view_members': len(members), **material_bytes(domain, documents),
                'context_io': {'references': len(refs), 'unique_contents': len(contents),
                               'potential_bytes': sum(contents.values()), 'expanded_into_package': False}}

    bits, positions, locations = locate(documents, materials)
    cluster_members = [p for cluster in packages['clusters'] for p in cluster['packages']]
    stages = {'L0': [('original', original)], 'L1': [('pool', pool)],
              'L2': carrier_domains, 'L3': entry_domains, 'L4': agent_domains,
              'L5': [('directed_matches', hit_domains['directed'])],
              'L5_eager': [('eager_matches', hit_domains['eager'])],
              'L5_unit_ranges': [('directed_match_ranges', hit_range_domains['directed'])],
              'L5_eager_unit_ranges': [('eager_match_ranges', hit_range_domains['eager'])],
              'L6': [('sliced_materials', set().union(*view_docs.values()) | shared)]}
    stage_packages = {'L7': packages['packages'], 'L8': cluster_members,
                      'L9': packages['representatives'],
                      'variant_full': packages['variant_packages']['full'],
                      'variant_representative': packages['variant_packages']['representative']}
    shared_mask = domain_mask(shared, bits)
    view_masks = {view: domain_mask(domain, bits) for view, domain in view_docs.items()}
    package_masks, package_catalog, membership_costs, costs, location_sets = {}, {}, {}, {}, {}
    explicit_documents = set(shared) if stage_packages['L7'] or stage_packages['variant_full'] else set()
    explicit_views = {reference.removeprefix('view:')
                      for name in ('L7', 'variant_full') for package in stage_packages[name]
                      for reference in package['materials']}
    for view in explicit_views:
        explicit_documents.update(view_docs[view])

    def location_set(mask):
        if mask not in location_sets:
            location_sets[mask] = [mid for mid, position in positions.items() if mask & (1 << position)]
        return str(mask)

    for rows in stage_packages.values():
        for package in rows:
            identity = package['id']
            if identity in package_catalog:
                continue
            members = []
            mask = shared_mask
            for reference in package['materials']:
                assert reference.startswith('view:'), 'Packages must explicitly reference views'
                view = reference.removeprefix('view:')
                members.append(view)
                mask |= view_masks[view]
            membership = tuple(package['materials'])
            if membership not in membership_costs:
                cost_id = str(len(costs))
                domain = set(shared)
                for view in members:
                    domain.update(view_docs[view])
                costs[cost_id] = package_cost(set(members), domain)
                membership_costs[membership] = cost_id
            package_masks[identity] = mask
            package_catalog[identity] = {'kind': package['kind'], 'materials': package['materials'],
                                         'location_set': location_set(mask),
                                         'cost_id': membership_costs[membership]}
    stage_metrics = {name: assess_masks(((identity, domain_mask(domain, bits)) for identity, domain in domains),
                                        positions, groups, materials, anchor=name in {'L2', 'L3', 'L4'})[0]
                     for name, domains in stages.items()}
    stage_metrics.update({name: assess_masks(((package['id'], package_masks[package['id']]) for package in rows),
                                             positions, groups, materials)[0]
                          for name, rows in stage_packages.items()})
    context_only_references = []
    for reference in locations['content']:
        matched = {doc for doc, _ in reference['locations']}
        if matched & context_only and not matched & explicit_documents:
            context_only_references.append({'material': reference['material'], 'reference': reference['reference'],
                                            'documents': sorted(matched & context_only)})
    cost_sets = {'single': [p for p in packages['packages'] if p['kind'] == 'single_agent_material'],
                 'pair': [p for p in packages['packages'] if p['kind'] == 'pair'],
                 'variant_full': packages['variant_packages']['full'],
                 'variant_repr': packages['variant_packages']['representative'],
                 'cluster_repr': packages['representatives']}
    cost_scopes = {scope: [package['id'] for package in rows] for scope, rows in cost_sets.items()}
    result = []
    for family in families:
        chosen = [g for g in groups if g['gap'] == family['gap']]
        group_ids = {group['id'] for group in chosen}
        metrics = {}
        for name, metric in stage_metrics.items():
            witnesses = {scope: {group: witness for group, witness in found.items() if group in group_ids}
                         for scope, found in metric['witnesses'].items()}
            metrics[name] = {'status': 'locations_supported' if witnesses['code_data'] else 'review_required',
                             'domain_count': metric['domain_count'], 'witnesses': witnesses}
        context_diagnostic = assess([('known_sources_in_referenced_io', context_only)],
                                    bits, positions, chosen, materials)[0]
        result.append({'gap': family['gap'], 'classification': family['classification'], 'stages': metrics,
                       'referenced_context_locations': context_diagnostic,
                       'review_required': True, 'required_components': family['required_components']})
    packet_index = {name: [package['id'] for package in rows] for name, rows in stage_packages.items()}
    group_key = lambda p: (p['id'], tuple(p['materials']))
    return {'case': sid, 'algorithm_directory': str(directory.resolve()),
            'package_artifact': str(membership_path(directory / 'packages.json.gz').resolve()),
            'families': result, 'materials': list(materials.values()), 'documents': documents.metadata,
            'locations': locations, 'package_locations': packet_index, 'unreadable_original_references': unreadable,
            'package_catalog': package_catalog, 'location_sets': {str(mask): mids for mask, mids in location_sets.items()},
            'material_domains': {'shared': sorted(shared),
                                 'views': {view: sorted(domain) for view, domain in view_docs.items()}},
            'package_metrics': cost_scopes, 'package_costs': costs,
            'sharing': {'actual_package_ids': len(package_catalog),
                        'distinct_material_memberships': len(membership_costs),
                        'location_sets': len(location_sets)},
            'context_io': {'metadata_references': len(io_metadata),
                           'targeted_documents_read': sorted(context_only),
                           'context_only_references': context_only_references,
                           'interpretation': 'Potential IO size only; known paths/hashes read separately, never added to explicit packages. Uninspected alternatives remain unassessed.'},
            'cluster_group_integrity': Counter(map(group_key, packages['packages'])) == Counter(map(group_key, cluster_members)),
            'interpretation': 'Substantive quote locations only; independent review decides information sufficiency. Markers and expected truth do not satisfy that decision.'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--algorithm', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--audit', type=Path, required=True)
    parser.add_argument('--canonical', type=Path, required=True)
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--corrections', type=Path, required=True)
    parser.add_argument('--cases', nargs='+')
    args = parser.parse_args()
    all_groups, inventory, corrections = read(args.canonical), read(args.inventory), read(args.corrections)
    cases = args.cases or [p.name for p in sorted((args.algorithm / 'cases').iterdir())]
    args.output.mkdir(parents=True, exist_ok=True)
    for sid in cases:
        review_path = args.audit / 'cases' / sid
        review = {**read(review_path / 'manual_review.json'), 'fulltext': str(review_path / 'fulltext.txt')}
        families = [g for g in inventory if g['case'] == sid and g['verifier_validity'] == 'supported'
                    and g['classification'] != 'basic_feature_failure']
        result = evaluate_case(sid, args.algorithm / 'cases' / sid, review,
                               [g for g in all_groups if g['case'] == sid], families, corrections)
        save(args.output / (sid + '.json.gz'), result)
        print(sid, len(families), 'families located; semantic review pending', flush=True)


if __name__ == '__main__':
    main()
