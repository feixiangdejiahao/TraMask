#!/usr/bin/env python3
"""Add submitted go.mod blobs to an existing recovery input in a new directory."""
import argparse
import gzip
import json
from pathlib import Path, PurePosixPath
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from eviweave.blobs import BlobStore


def submitted_go_module_sources(sources, submitted):
    """Use captured manifest identities, never repository-name inference."""
    wanted = {(path, digest) for path, digest in submitted.items()
              if PurePosixPath(path).name == 'go.mod'}
    wanted -= {(entry['path'], entry['sha256']) for entry in sources.values()}
    manifests = sorted({entry['origin']['source'].partition('#')[0] for entry in sources.values()
                        if entry['origin']['source'].partition('#')[2].startswith('/source_versions/')})
    added = {}
    for filename in manifests:
        if not wanted:
            break
        manifest = Path(filename)
        rows = json.loads(manifest.read_text())['source_versions']
        blobs = BlobStore(manifest.parent / 'blobs')
        for number, entry in enumerate(rows):
            identity = entry['path'], entry['sha256']
            if identity in wanted:
                sid = str(manifest) + '#/source_versions/' + str(number)
                added[sid] = {**entry, 'text': blobs.read(entry['sha256']).decode('utf-8'),
                              'origin': {'source': sid}}
                wanted.remove(identity)
    assert not wanted, 'Submitted Go module metadata must have a captured manifest source: ' + repr(sorted(wanted))
    return added


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    args.out.mkdir()
    rows = []
    for directory in sorted((args.inputs / 'cases').iterdir()):
        with gzip.open(directory / 'sources.json.gz', 'rt') as stream:
            sources = json.load(stream)
        submitted = json.loads((directory / 'submitted_sources.json').read_text())
        added = submitted_go_module_sources(sources, submitted)
        target = args.out / 'cases' / directory.name
        target.mkdir(parents=True)
        with gzip.open(target / 'sources.json.gz', 'xt', compresslevel=1) as stream:
            json.dump({**sources, **added}, stream)
        for path in directory.iterdir():
            if path.name != 'sources.json.gz':
                (target / path.name).symlink_to(path.resolve())
        row = {'case': directory.name, 'added_sources': [
            {'source': sid, 'path': entry['path'], 'sha256': entry['sha256']} for sid, entry in added.items()]}
        rows.append(row)
        print(json.dumps(row), flush=True)
    (args.out / 'public_inputs.json').symlink_to((args.inputs / 'public_inputs.json').resolve())
    (args.out / 'module_sources.json').write_text(json.dumps(rows, indent=2))
    (args.out / 'protocol.json').write_text(json.dumps({
        'inputs': str(args.inputs.resolve()), 'source_selection': 'submitted go.mod versions from captured manifests',
        'authored_programs_recovered': False, 'runtime_reads_human_labels': False}, indent=2))


if __name__ == '__main__':
    main()
