"""Toggle provenance on a closed domain of historical pairs with fresh profiles."""

from time import perf_counter

from eviweave.operation_contexts import locate_contexts
from eviweave.program_ranking import public_guidance
from eviweave.uniform_material_selection import (
    project_material_ports,
    rank_uniform_materials,
)
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_use import candidate_rows


def replay(issue, programs, profiles, pairs, inventory):
    guidance = public_guidance(issue, "")
    prepared = prepare_port_sources(programs, profiles, guidance)
    view = project_material_ports(
        programs, profiles, guidance, prepared=prepared, fact_port_binding="source"
    )
    index = {program["id"]: i for i, program in enumerate(programs)}
    ranks, closed = [], []
    for rank, pair in pairs.items():
        if "input_scope" in pair:
            continue
        a, b = index[pair["A"]], index[pair["B"]]
        common = sorted(view["programs"][a].keys() & view["programs"][b].keys())
        closed.append(
            {
                "a": a,
                "b": b,
                "common": common,
                "bytes": sum(len(programs[i]["text"].encode()) for i in (a, b)),
            }
        )
        ranks.append(rank)

    def rank_domain(record):
        start = perf_counter()
        result = rank_uniform_materials(
            programs,
            [],
            closed,
            view,
            budget=10,
            relation_unit="context_pair",
            record_contexts=record,
        )
        return result, perf_counter() - start

    before, off = rank_domain(False)
    after, on = rank_domain(True)
    rows, bound = [], {}
    choices = candidate_rows(programs, after["choices"], after["evidence"])
    for relation, s in zip(choices, after["evidence"], strict=True):
        rank = ranks[s["pair_index"]]
        data = locate_contexts(relation, inventory)
        bound[rank] = data
        entries = data["sources"]
        cross, internal = set(), set()
        for change in data["contrasts"]:
            h, d = entries[change["hosts"][0]], entries[change["donors"][0]]
            destination = internal if h["program"] == d["program"] else cross
            destination.add(change["relation_index"])
        rows.append(
            {
                "pair": rank,
                "contrasts": len(cross | internal),
                "cross": len(cross),
                "internal_only": len(internal - cross),
                "groups": len(data["contrasts"]),
                "operations": len({g["operation"] for g in data["contrasts"]}),
                "declaration_sources": sum(
                    "declaration" in inventory[e["program"]]["kind"] for e in entries
                ),
                "directed_products": sum(
                    len(g["hosts"]) * len(g["donors"]) for g in data["contrasts"]
                ),
                "sources": len(entries),
                "mapped": sum(bool(e["sites"]) for e in entries),
                "multi_site": sum(len(e["sites"]) > 1 for e in entries),
                "unresolved_ranges": sum(len(e["unresolved_ranges"]) for e in entries),
            }
        )
        del s["context_witnesses"]
    if before != after:
        raise ValueError("Source recording changed ranking or evidence")
    return rows, bound, {"without": off, "with": on}
