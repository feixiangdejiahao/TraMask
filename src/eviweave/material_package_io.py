"""Exact shared storage for H material-package results.

Package references retain their original order. Relations are shared only when
the producer already uses the same Python object; signatures never merge edges.
"""
from pathlib import Path
import gzip
import json

from eviweave.slice_behavior import write_behavior_graph


def _pack_material_packages(result):
    fact_tokens, fact_sets, relations, catalog = [], [], [], {}
    token_ids, fact_set_ids, relation_ids = {}, {}, {}
    difference_payloads, difference_ids = [], {}

    def relation_payload(row):
        if row['kind'] not in {'same_operation_variant', 'historical_reuse'}:
            return row
        difference = row['difference']
        payload = {key: value for key, value in difference.items() if key not in {'left', 'right'}}
        # The producer shares each cached payload's field objects. Shape
        # signatures alone do not identify its exact facts.
        key = tuple((field, id(value)) for field, value in payload.items())
        if key not in difference_ids:
            difference_ids[key] = len(difference_payloads)
            difference_payloads.append(payload)
        return {**row, 'difference': {'left': difference['left'], 'right': difference['right'],
                                      'payload': difference_ids[key]}}

    def package(row):
        identity = row['id']
        if identity in catalog:
            # A package ID names one complete payload across all result arms.
            assert originals[identity] == row, 'Package ID has differing payloads'
            return identity
        originals[identity] = row
        facts = tuple(row['facts'])
        if facts not in fact_set_ids:
            tokens = []
            for fact in facts:
                if fact not in token_ids:
                    token_ids[fact] = len(fact_tokens)
                    fact_tokens.append(fact)
                tokens.append(token_ids[fact])
            fact_set_ids[facts] = len(fact_sets)
            fact_sets.append(tokens)
        edges = []
        for relation in row['relations']:
            key = id(relation)
            if key not in relation_ids:
                relation_ids[key] = len(relations)
                relations.append(relation_payload(relation))
            edges.append(relation_ids[key])
        catalog[identity] = {key: value for key, value in row.items() if key not in {'facts', 'relations'}}
        catalog[identity].update(fact_set=fact_set_ids[facts], relation_ids=edges)
        return identity

    originals = {}
    packed = {key: value for key, value in result.items()
              if key not in {'packages', 'clusters', 'representatives', 'variant_packages', 'variant_domains'}}
    packed['packages'] = [package(row) for row in result['packages']]
    packed['variant_packages'] = {mode: [package(row) for row in rows]
                                  for mode, rows in result['variant_packages'].items()}
    portfolios = {(mode, id(row['member_packages'])): row['id']
                  for mode, rows in result['variant_packages'].items() for row in rows}
    packed['variant_domains'] = [
        {**{key: value for key, value in row.items() if key not in {'packages', 'representative_packages'}},
         'full_package': portfolios['full', id(row['packages'])],
         'representative_package': portfolios['representative', id(row['representative_packages'])]}
        for row in result['variant_domains']]
    packed['clusters'] = [{**cluster, 'packages': [[row['id'], row['variant']] for row in cluster['packages']]}
                          for cluster in result['clusters']]
    packed['representatives'] = [[row['id'], row['variant']] for row in result['representatives']]
    packed.update(package_catalog=catalog, fact_tokens=fact_tokens, fact_sets=fact_sets,
                  relations=relations, difference_payloads=difference_payloads)
    return packed


def _unpack_material_packages(packed):
    facts = [[packed['fact_tokens'][identity] for identity in row] for row in packed['fact_sets']]
    relations = []
    for row in packed['relations']:
        if row['kind'] in {'same_operation_variant', 'historical_reuse'}:
            difference = row['difference']
            row = {**row, 'difference': {'left': difference['left'], 'right': difference['right'],
                                         **packed['difference_payloads'][difference['payload']]}}
        relations.append(row)
    catalog = {}
    for identity, row in packed['package_catalog'].items():
        catalog[identity] = {key: value for key, value in row.items() if key not in {'fact_set', 'relation_ids'}}
        catalog[identity].update(facts=facts[row['fact_set']],
                                 relations=[relations[edge] for edge in row['relation_ids']])
    result = {key: value for key, value in packed.items()
              if key not in {'package_catalog', 'fact_tokens', 'fact_sets', 'relations', 'difference_payloads',
                             'packages', 'variant_packages', 'variant_domains', 'clusters', 'representatives'}}
    result['packages'] = [catalog[identity] for identity in packed['packages']]
    result['variant_packages'] = {mode: [catalog[identity] for identity in rows]
                                  for mode, rows in packed['variant_packages'].items()}
    result['variant_domains'] = [
        {**{key: value for key, value in row.items() if key not in {'full_package', 'representative_package'}},
         'packages': catalog[row['full_package']]['member_packages'],
         'representative_packages': catalog[row['representative_package']]['member_packages']}
        for row in packed['variant_domains']]
    variants = {}
    result['clusters'] = []
    for cluster in packed['clusters']:
        members = []
        for identity, variant in cluster['packages']:
            original = catalog[identity]
            row = {key: original[key] for key in ('id', 'materials', 'projections', 'facts')}
            row['variant'] = variant
            variants[identity, variant] = row
            members.append(row)
        result['clusters'].append({**cluster, 'packages': members})
    result['representatives'] = [variants[identity, variant] for identity, variant in packed['representatives']]
    return result


def membership_path(path):
    return Path(path).with_suffix('').with_suffix('.members.json.gz')


def write_material_packages(path, result):
    """Write shared behavior data and the membership-only evaluation input."""
    packed = _pack_material_packages(result)
    membership = {
        'packages': packed['packages'],
        'clusters': [[identity for identity, _ in cluster['packages']] for cluster in packed['clusters']],
        'representatives': [identity for identity, _ in packed['representatives']],
        'variant_packages': packed['variant_packages']}
    membership['package_catalog'] = {
        identity: {key: row[key] for key in ('kind', 'materials')}
        for identity, row in packed['package_catalog'].items()}
    write_behavior_graph(membership_path(path), membership)
    del membership
    write_behavior_graph(path, packed)


def read_material_packages(path):
    """Read the H storage format once and restore the in-memory result contract."""
    with gzip.open(Path(path), 'rt', encoding='utf-8') as stream:
        return _unpack_material_packages(json.load(stream))


def read_package_materials(path):
    """Read memberships without opening the behavior/fact/relation document."""
    with gzip.open(membership_path(path), 'rt', encoding='utf-8') as stream:
        packed = json.load(stream)
    catalog = {identity: {'id': identity, **row} for identity, row in packed['package_catalog'].items()}
    return {'packages': [catalog[identity] for identity in packed['packages']],
            'clusters': [{'packages': [catalog[identity] for identity in cluster]}
                         for cluster in packed['clusters']],
            'representatives': [catalog[identity] for identity in packed['representatives']],
            'variant_packages': {mode: [catalog[identity] for identity in rows]
                                  for mode, rows in packed['variant_packages'].items()}}
