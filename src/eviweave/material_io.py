"""Case-local recovered program storage with shared, complete helper edges.

Only the disk representation uses integer helper_dependencies. The reader
restores the original program dictionaries once, sharing each edge object
across the Agent and repository program lists. Historical inline files have
their own frozen readers; this format always requires helper_edges.json.gz.
"""
import gzip
import json
from hashlib import sha256
from pathlib import Path

PROGRAM_FILES = ('programs.json.gz', 'repository_programs.json.gz')


def validation_pool(authored, repository):
    """Use the authored record when both inventories contain the same version."""
    programs = {}
    for program in (*authored, *repository):
        programs.setdefault(program['id'], program)
    return programs


def material_bytes(program):
    return len(program['text'].encode()) + sum(
        sum(stop - start for start, stop in part['ranges']) + len(part['ranges']) - 1
        for part in program['parts'])


def pair_identity(a, b):
    return content_digest({'A': a, 'B': b})


def content_digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return sha256(payload.encode()).hexdigest()


def write_material_programs(directory, agent_programs, repository_programs):
    """Write two ordered program iterables and one exact helper-edge table."""
    directory = Path(directory)
    edges, edge_ids, counts = [], {}, []
    for name, programs in zip(PROGRAM_FILES, (agent_programs, repository_programs), strict=True):
        count = 0
        with gzip.open(directory / name, 'xt', encoding='utf-8', compresslevel=1) as stream:
            stream.write('[')
            for program in programs:
                row = dict(program)
                if 'helper_dependencies' in program:
                    identities = []
                    for edge in program['helper_dependencies']:
                        reference, declaration = edge['reference'], edge['declaration']
                        key = (reference['source'], *reference['range'],
                               declaration['source'], *declaration['range'], edge['basis'])
                        if key not in edge_ids:
                            edge_ids[key] = len(edges)
                            edges.append(edge)
                        identity = edge_ids[key]
                        assert edges[identity] == edge, 'One logical helper edge must retain one complete payload'
                        identities.append(identity)
                    row['helper_dependencies'] = identities
                if count:
                    stream.write(',')
                stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')))
                count += 1
            stream.write(']')
        counts.append(count)
    with gzip.open(directory / 'helper_edges.json.gz', 'xt', encoding='utf-8', compresslevel=1) as stream:
        stream.write('[')
        for index, edge in enumerate(edges):
            if index:
                stream.write(',')
            stream.write(json.dumps(edge, ensure_ascii=False, separators=(',', ':')))
        stream.write(']')
    return {'agent_programs': counts[0], 'repository_programs': counts[1], 'helper_edges': len(edges)}


def read_material_programs(directory):
    """Decode this storage format once into the existing in-memory schema."""
    directory = Path(directory)
    with gzip.open(directory / 'helper_edges.json.gz', 'rt', encoding='utf-8') as stream:
        edges = json.load(stream)
    pools = []
    for name in PROGRAM_FILES:
        with gzip.open(directory / name, 'rt', encoding='utf-8') as stream:
            programs = json.load(stream)
        for program in programs:
            if 'helper_dependencies' in program:
                program['helper_dependencies'] = [edges[index] for index in program['helper_dependencies']]
        pools.append(programs)
    return tuple(pools)
