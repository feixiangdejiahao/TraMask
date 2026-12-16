#!/usr/bin/env python3
"""Recompute H in a new directory from one explicit, saved F checkpoint."""
import argparse
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from eviweave.artifacts import write_json
from eviweave.material_search import compare_material_checkpoint
from eviweave.slice_behavior import read_behavior_graph


def recompute_material_packages(source, out):
    source, out = Path(source).resolve(), Path(out).resolve()
    checkpoint = read_behavior_graph(source / 'comparison_checkpoint.json.gz')
    out.mkdir(parents=True)
    for name in checkpoint['f_files']:
        target = source / name
        (out / name).symlink_to(target, target_is_directory=target.is_dir())
    write_json(out / 'comparison_source.json', {'f_checkpoint': str(source / 'comparison_checkpoint.json.gz'),
                                               'linked_f_files': checkpoint['f_files'],
                                               'operation': 'Exact F reuse; no slicing or candidate removal'})
    del checkpoint
    return compare_material_checkpoint(out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint-dir', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    summary = recompute_material_packages(args.checkpoint_dir, args.out)
    print(summary['packages'])


if __name__ == '__main__':
    main()
