"""Audit source-bound receiver/exit proposals over the frozen material pools."""
import argparse
import gzip
import json
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from eviweave.anchors import changed_lines
from eviweave.material_connection_search import material_roles
from eviweave.material_io import read_material_programs, validation_pool
from eviweave.receiver_exits import (
    join_receiver_exits,
    rank_receiver_exits,
    receiver_exit_rows,
)


def run(case, inputs, patch, out, *, include_control=False):
    started = perf_counter()
    source = inputs / 'cases' / case
    folder = out / case
    folder.mkdir()
    rows, unknown, plans, programs, agents = {}, [], [], {}, set()
    if any(path.endswith('.py') for path in changed_lines(patch)):
        authored, repo = read_material_programs(source)
        pool = [p for p in validation_pool(authored, repo).values() if p['path'].endswith('.py')]
        excluded = material_roles(pool)['excluded']
        programs = {p['id']: p for i, p in enumerate(pool) if i not in excluded}
        agents = {p['id'] for p in authored} & programs.keys()
        with gzip.open(source / 'sources.json.gz', 'rt') as f:
            sources = json.load(f)
        submitted = json.loads((source / 'submitted_sources.json').read_bytes())
        rows, unknown = receiver_exit_rows(programs.values(), sources, submitted, patch)
        plans = join_receiver_exits(rows, agents)
    choices, groups = rank_receiver_exits(plans, programs, agents)
    def package(plan):
        a, b = plan['normal'], plan['exceptional']
        return (a, b) if a in agents else (b, a)
    with gzip.open(folder / 'events.json.gz', 'xt') as f:
        json.dump(rows, f, separators=(',', ':'))
    groups_out = [{'relationship': key, 'packages': sorted({pair for pair, kept in members})}
                  for key, members in groups.items()]
    with gzip.open(folder / 'routes.json.gz', 'xt') as f:
        json.dump(groups_out, f, separators=(',', ':'))
    (folder / 'selected.json').write_text(json.dumps(choices, indent=1))
    if include_control:
        (folder / 'control.json').write_text(json.dumps(rank_receiver_exits(plans, programs, agents, keep_settings=False)[0], indent=1))
    (folder / 'unresolved.json').write_text(json.dumps(unknown))
    return {'case': case, 'programs_with_method': len(rows), 'events': sum(map(len, rows.values())),
            'event_pairs': len(plans), 'material_pairs': len({package(p) for p in plans}),
            'relationship_groups': len(groups), 'selected': len(choices),
            'seconds': round(perf_counter()-started, 3)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('inputs', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--cases', nargs='+')
    parser.add_argument('--include-control', action='store_true',
                        help='also select representatives without preserving settings and write control.json')
    args = parser.parse_args()
    public = json.loads((args.inputs / 'public_inputs.json').read_bytes())
    args.out.mkdir(parents=True, exist_ok=False)
    summary = []
    for case in args.cases or sorted(public):
        row = run(case, args.inputs, public[case]['patch'], args.out, include_control=args.include_control)
        print(json.dumps(row), flush=True)
        summary.append(row)
    (args.out / 'summary.json').write_text(json.dumps(summary, indent=1))
