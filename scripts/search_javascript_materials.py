"""JavaScript nomination adapter for the previously saved material directories."""

from eviweave.artifacts import read_json, write_json
from eviweave.javascript_combinations import javascript_combinations
from eviweave.slice_behavior import read_behavior_graph


def search(inputs, inventory_path, inventory, out, patch, material_programs, *, typescript=None):
    offers, evidence = javascript_combinations(
        *material_programs(), inventory, read_behavior_graph(inputs / 'sources.json.gz'),
        read_json(inputs / 'submitted_sources.json'), patch, typescript=typescript)
    out.mkdir()
    write_json(out / 'evidence.json', evidence)
    return offers
