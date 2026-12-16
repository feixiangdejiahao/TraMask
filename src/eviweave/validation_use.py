"""Rank source-bound validation contexts under the evidence-pair budget."""

from hashlib import sha256
from time import perf_counter

from .execution_input_ports import (
    execution_input_attachments,
    merge_execution_input_projection,
)
from .field_owner_roots import coalesce_field_roots
from .input_context_selection import context_frame_offers, project_context_inputs
from .input_contexts import extract_input_contexts
from .material_connection_search import material_roles
from .material_io import material_bytes
from .material_rank_fusion import select_material_portfolio
from .operation_contexts import operation_sites
from .program_ranking import pair_effect_guidance
from .returned_consumer_proposals import consumer_recovery_inputs
from .rust_source_port_adapter import (
    prepare_rust_source_ports,
    rust_source_candidate_pairs,
)
from .source_adapter_roots import reanchor_external_relations
from .uniform_material_selection import project_material_ports, rank_uniform_materials
from .uniform_search import state_plan_relations


def context_differences(supports):
    """Summarize marginal context contrasts without assigning them a direction.

    Ranking sorts the two contexts and interns their values within each view.
    Compare values only inside a cell, then union the differing port names.
    """
    changes = {}
    for support in supports:
        for cell in support["new_relations"]:
            atom = cell["atom"]
            if atom[0] != "context_pair":
                continue
            _, operation, ports, (first, second) = atom
            left, right = dict(first), dict(second)
            target = cell["target"]
            if not isinstance(target, str):
                kind, name = target
                if kind == "public_fields":
                    name = ",".join(name)
                target = f"{kind}({name})"
            varied = changes.setdefault((operation, target, tuple(ports)), set())
            varied.update(
                k for k in left.keys() | right.keys() if left.get(k) != right.get(k)
            )
    return [
        {"operation": op, "target": target, "ports": list(ports), "varies": sorted(varied)}
        for (op, target, ports), varied in changes.items()
        if varied
    ]


def candidate_rows(programs, choices, evidence):
    rows = []
    for rank, (choice, support) in enumerate(zip(choices, evidence, strict=True), 1):
        a = programs[choice["a"]]["id"]
        b = None if choice["b"] is None else programs[choice["b"]]["id"]
        rows.append(
            {
                "id": sha256((a + "\0" + (b or "A_only")).encode()).hexdigest(),
                "A": a,
                "B": b,
                "rank": rank,
                "pair_index": choice["pair_index"],
                "bytes": choice["bytes"],
                "marginal_gain": choice["marginal_gain"],
                "returned_proposal_refs": [
                    frame["returned_proposal_ref"]
                    for frame in support["frame_offers"]
                    if "returned_proposal_ref" in frame
                ],
                "source_relations": support["external_relations"],
                "source_frames": support["frame_offers"],
                "context_witnesses": support["context_witnesses"],
            }
        )
    return rows


def rank_validation_uses(
    programs,
    analyses,
    agents,
    pairs,
    guidance,
    projection,
    relations,
    *,
    rust_connections,
    sources,
    prepared,
    effects,
    native_count,
    execution_inputs,
    consumers,
    returned,
    budget,
    semantic=None,
    submitted=None,
):
    started = perf_counter()
    if semantic is not None:
        semantic.admit_embedded(programs, analyses, pairs)
    material = programs if execution_inputs is None else execution_inputs["programs"]
    sizes = [material_bytes(p) for p in material]
    # The Rust return adapter augments the same directed domain before admission.
    external = {index: list(rows) for index, rows in relations.items()}
    indices = {(pair["a"], pair["b"]): index for index, pair in enumerate(pairs)}
    rust = prepare_rust_source_ports(programs, projection, rust_connections, sources)
    for (a, b), rows in sorted(rust_source_candidate_pairs(rust, agents).items()):
        if (a, b) not in indices:
            indices[a, b] = len(pairs)
            pairs.append(
                {
                    "a": a,
                    "b": b,
                    "bytes": sizes[a] + sizes[b],
                    "common": sorted(
                        analyses[a]["operations"].keys()
                        & analyses[b]["operations"].keys()
                    ),
                }
            )
        external.setdefault(indices[a, b], []).extend(rows)
    excluded = material_roles(programs)["excluded"]
    eligible = [i for i in agents if i not in excluded]
    qualified, original_indices, grounded = [], [], {}
    for index, pair in enumerate(pairs):
        if pair["a"] in excluded or pair["b"] in excluded:
            continue
        if index in external:
            grounded[len(qualified)] = external[index]
        qualified.append(pair)
        original_indices.append(index)

    owned = project_material_ports(
        programs, analyses, guidance, prepared=prepared, fact_port_binding="source"
    )
    for supplement in (execution_inputs, consumers):
        if supplement is not None:
            owned = merge_execution_input_projection(owned, supplement["projection"])

    # The Python and Rust adapters append pairs. As before, those pairs can
    # supply state plans only if an admitted native pair shares a typed field.
    # A match already witnesses a write in the donor footprint. Expanding all
    # the individual write sites to check that fact loses the context grouping.
    matched = False
    for i, pair in enumerate(qualified):
        if original_indices[i] >= native_count and not matched:
            break
        a, b = pair["a"], pair["b"]
        if programs[a]["kind"] == "validation_input" or pair.get("returned_consumer_only", False):
            continue
        matches = pair_effect_guidance(
            effects["programs"][a], effects["programs"][b], effects, collect_evidence=True
        )["matches"]
        for match in matches:
            matched = True
            grounded.setdefault(i, []).extend(
                state_plan_relations(prepared[a], prepared[b], match, donor_context=True)
            )

    rooted = reanchor_external_relations(programs, analyses, qualified, owned, grounded)
    normalized, _ = coalesce_field_roots(owned, coalescence="field_component")
    connected = (
        rooted
        if normalized == owned
        else reanchor_external_relations(
            programs, analyses, qualified, normalized, grounded
        )
    )
    sidecars = {}
    for index, (program, profile) in enumerate(zip(programs, analyses, strict=True)):
        inputs = extract_input_contexts(program, profile["occurrences"], sources)
        if inputs["inputs"]:
            sidecars[index] = inputs
    grafts, hosts, unresolved_hosts = project_context_inputs(normalized, sidecars)
    frames, _ = context_frame_offers(sidecars, hosts, qualified)

    if semantic is not None:
        from .semantic_selection.connected import connected_facts, connected_relations
        from .semantic_selection.event_handoff import event_handoffs, ranking_relations
        from .semantic_selection.temporal_uses import phase_relations

        events = event_handoffs(material, qualified, sources, submitted)
        connected_uses = connected_facts(material, qualified, sources, submitted, guidance["issue"], semantic)

    supports = {}

    def rank(view, links, graft_frames):
        if semantic is not None:
            links = {i: list(rows) for i, rows in links.items()}
            for relation_group in (
                phase_relations(material, qualified, view, sources),
                ranking_relations(material, qualified, view, events),
                connected_relations(material, qualified, view, connected_uses),
                semantic.embedded_relations(material, qualified, view),
                semantic.classifier_relations(material, eligible, qualified, view),
            ):
                for i, rows in relation_group.items():
                    links.setdefault(i, []).extend(rows)
        returns = returned.frame_offers(qualified, view)["pair_frames"]
        all_frames = {
            i: [*graft_frames.get(i, ()), *returns.get(i, ())]
            for i in graft_frames.keys() | returns.keys()
        }
        ranked = rank_uniform_materials(
            material,
            eligible,
            qualified,
            view,
            pair_relations=links,
            pair_frames=all_frames,
            relation_unit="context_pair",
            coverage_objective="cell_count",
            record_contexts=True,
            budget=budget,
            reuse_supplement=False,
        )
        for support in ranked["evidence"]:
            supports.setdefault((support["A"], support["B"]), []).append(support)
        return candidate_rows(material, ranked["choices"], ranked["evidence"])

    control = rank(owned, rooted["pair_relations"], {})
    grafted = (
        control
        if not frames and connected is rooted and grafts == owned
        else rank(grafts, connected["pair_relations"], frames)
    )
    views = {"control": control, "component_grafts": grafted}
    # One nomination per view and local rank. A repeated view cannot buy extra priority.
    result = select_material_portfolio(views, budget)
    # Keep evidence for the selected orientation, including the other view if present.
    selected = {r[k] for r in result for k in "AB" if r[k] is not None}
    sites = {
        p["id"]: operation_sites(a)
        for p, a in zip(material, analyses, strict=True) if p["id"] in selected
    }
    for row in result:
        row["operation_sites"] = {r: sites[r] for r in (row["A"], row["B"]) if r is not None}
        row["context_differences"] = context_differences(supports[row["A"], row["B"]])
    attachments = (
        {}
        if execution_inputs is None
        else execution_input_attachments(execution_inputs)
    )
    derived = dict(returned.recovery["derived_sources"])
    if execution_inputs is not None:
        derived.update(execution_inputs["derived_sources"])
    returned_data = returned.export()
    failed_return_links = []
    for failure in returned_data["unresolved"]:
        link = returned.recovery["connections"][failure["connection_ref"]]
        failed_return_links.append({
            **failure, "A": link["A"], "B": link["B"],
            "host_call": link["seed"]["A_call"], "declaration": link["consumer"]["declaration"],
        })
    return {
        "candidates": result,
        "condition_domain": {
            "eligible": eligible,
            "qualified": qualified,
            "excluded": sorted(excluded),
        },
        "python_consumers": consumers,
        "validation_use_views": views,
        "qualified_pair_to_original_index": original_indices,
        "returned_consumers": returned_data,
        "nomination_programs": {
            row[key]
            for view in (control, grafted, result)
            for row in view
            for key in ("A", "B")
            if row[key] is not None
        },
        "consumer_recovery": consumer_recovery_inputs(
            returned_data["material_refs"],
            returned_data["recovery"]["connections"],
            returned_data["recovery"]["seeds"],
        ),
        "execution_attachments": attachments,
        "derived_sources": derived,
        "uniform_unresolved": [
            *rooted["unrooted"],
            *(connected["unrooted"] if connected is not rooted else ()),
            *unresolved_hosts,
            *failed_return_links,
            *returned_data["returned_value_unresolved"],
            *returned_data["source_shape_unresolved"],
        ],
        "uniform_selection": {
            "eligible_A": len(eligible),
            "qualified_pairs": len(qualified),
            "phase_seconds": {"validation_usage": perf_counter() - started},
        },
    }
