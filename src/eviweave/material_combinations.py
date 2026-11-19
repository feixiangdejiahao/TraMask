"""Find and order up to ten pairs of source-backed validation evidence."""

import re
from itertools import chain
from pathlib import Path, PurePosixPath

from .anchors import changed_lines
from .artifacts import write_json
from .callable_result_edits import callable_reader_pairs
from .callback_setup_replay import runner_setup_outcomes
from .consumed_input_positions import consumed_input_positions
from .embedded_input_dependency import host_candidates, input_dependencies
from .execution_input_ports import attach_input_execution
from .guest_evidence.search import find_guest_pairs
from .historical_condition_transfer import rank_observers
from .javascript_combinations import javascript_combinations
from .material_connection_search import material_roles
from .material_io import material_bytes, pair_identity, validation_pool
from .material_rank_fusion import select_evidence_combinations
from .observation_scope import observation_scope_offers
from .observed_consumer_differences import (
    find_observed_consumer_differences,
    observed_consumer_sites,
    rank_observed_consumers,
)
from .operand_relations import operand_offers
from .program_ranking import public_guidance
from .program_search import search_program_pairs
from .receiver_exits import join_receiver_exits, rank_receiver_exits, receiver_exit_rows
from .recover_materials import recover_materials
from .recursive_schema_witness import recursive_schema_offers
from .reference_observations import reference_observation_pairs
from .rust_footprints import source_footprints
from .slice_behavior import write_behavior_graph
from .source_parameter_relations import source_parameter_model
from .state_transition_pairs import state_transition_pairs
from .structured_input_witness import style_attribute_offers

VALIDATION_USE = "same_operation_and_source_connections"


def receiver_return_pairs(authored, pool, sources, submitted, patch):
    """Nominate matching receiver contexts with complementary exit observations."""
    if not any(path.endswith(".py") for path in changed_lines(patch)):
        return [], []
    python = [p for p in pool.values() if p["path"].endswith(".py")]
    excluded = material_roles(python)["excluded"]
    available = {p["id"]: p for i, p in enumerate(python) if i not in excluded}
    agent_ids = {p["id"] for p in authored} & available.keys()
    observed, unresolved = receiver_exit_rows(
        available.values(), sources, submitted, patch
    )
    plans = join_receiver_exits(observed, agent_ids)
    choices, _ = rank_receiver_exits(plans, available, agent_ids)
    return choices, unresolved


def select_combinations(
    authored,
    repository,
    sources,
    submitted,
    executions,
    issue,
    patch,
    native,
    *,
    typescript=None,
):
    """Join the usage-ordered candidates and the pairs found through specific source links."""
    inventory = native["programs"]
    programs = {
        p["id"]: p for p in inventory if p["id"] in native["nomination_programs"]
    }
    eligible = {p["id"] for p in inventory if p["agent_eligible"]}
    original = validation_pool(authored, repository)
    with_roles = {
        p["id"]: {**p, "agent_eligible": True, "agent_carrier_ids": p["carrier_ids"]}
        for p in authored
    }
    # Several finders index the original version, even when the base search
    # has deferred an identical copy. Preserve its own execution and carriers.
    pool = {p["id"]: p for p in repository} | with_roles
    resolved = {**sources, **native["derived_sources"]}
    rankings, payloads, unresolved = {}, {}, {}

    def nominate(origin, offers, lookup):
        attachments = native["execution_attachments"]
        rows = []
        for row in offers:
            a, b = row["A"], row["B"]
            if b is None:
                continue
            left = attach_input_execution(lookup[a], attachments)
            right = attach_input_execution(lookup[b], attachments)
            ident = pair_identity(left, right)
            host = (
                [left["path"], left["name"]]
                if left["kind"] in {"formal_test", "repository_test"}
                else [a]
            )
            size = material_bytes(left) + material_bytes(right)
            rows.append(
                {
                    "A": a,
                    "B": b,
                    "complete_identity": ident,
                    "origin": origin,
                    "host": host,
                    "bytes": size,
                }
            )
            payloads[ident] = [left, right]
        if rows or origin == VALIDATION_USE:
            rankings[origin] = rows

    nominate(VALIDATION_USE, native["candidates"], programs)
    offers, unknown = receiver_return_pairs(
        authored, original, sources, submitted, patch
    )
    nominate("receiver_return", offers, {**original, **programs})
    if unknown:
        unresolved["receiver_return"] = unknown

    offers, style = style_attribute_offers(
        authored, repository, inventory, material_bytes
    )
    nominate("style_attribute_contrast", offers, original)
    if style["issues"]:
        unresolved["structured_input"] = style["issues"]
    offers, schema = recursive_schema_offers(
        authored,
        repository,
        inventory,
        lambda: sources,
        lambda: submitted,
        material_bytes,
    )
    nominate("document_recursion", offers, original)
    if any(schema.values()):
        unresolved["schema"] = schema
    offers, scope = observation_scope_offers(
        authored, repository, inventory, material_bytes
    )
    nominate("observation_scope", offers, {**pool, **programs})
    if scope["unsupported"]:
        unresolved["observation_scope"] = scope["unsupported"]

    consumers = native["consumer_recovery"]
    eligible_go = {
        p["id"]: p
        for p in authored
        if p["id"] in eligible and p["path"].endswith(".go")
    }
    tests = {pid: p for pid, p in eligible_go.items() if p["kind"] == "formal_test"}
    discarded = {
        pid
        for pid, p in tests.items()
        if re.search(r"(?m)^\s*_\s*=\s*\w+\s*$", p["text"])
    }
    if any(
        seed["A"] in discarded and seed["output"] == 0
        for seed in consumers["recovery"]["seeds"]
    ):
        offers, bundles = rank_observers(
            tests, consumers, resolved, {**pool, **programs}, material_bytes
        )
        nominate("ignored_output", offers, {**pool, **programs, **bundles})
        rankings.setdefault("ignored_output", [])

    python = {
        p["id"]
        for p in inventory
        if p["path"].endswith(".py")
        and p["kind"] in {"direct_script", "formal_test", "repository_test"}
    }
    if python & eligible:
        available = {p["id"]: p for p in (*repository, *authored) if p["id"] in python}
        offers, unknown = reference_observation_pairs(available.values(), eligible)
        nominate("independent_reference", offers, pool)
        if unknown:
            unresolved["independent_reference"] = unknown
    if native["python_consumers"] is not None:
        offers = consumed_input_positions(inventory, native["python_consumers"], issue)
        nominate("consumed_position", offers, pool)

    offers, _ = state_transition_pairs(authored)
    nominate("state", offers, pool)
    hosts, _ = host_candidates(authored, issue)
    if hosts:
        modules = {}
        for source in sources.values():
            path = PurePosixPath(source["path"])
            if (
                path.name == "go.mod"
                and submitted.get(source["path"]) == source["sha256"]
            ):
                name = re.search(r"(?m)^module\s+([^\s]+)", source["text"])
                if name:
                    modules[path.parent] = name[1]
        offers, _ = input_dependencies(hosts, repository, modules)
        nominate("embedded_dependency", offers, pool)
    offers = callable_reader_pairs(authored, (*authored, *repository))
    winners = {}
    for row in sorted(
        offers,
        key=lambda r: (
            material_bytes(pool[r["A"]]) + material_bytes(pool[r["B"]]),
            r["A"],
            r["B"],
        ),
    ):
        winners.setdefault((row["port"], row["source_read"], row["donor_read"]), row)
    nominate("callable_reader", winners.values(), pool)

    offers, _ = operand_offers(authored)
    nominate("operand", offers, pool)
    if eligible_go:
        go_sources = {
            part["source"] for p in eligible_go.values() for part in (p, *p["parts"])
        }
        go_sources.update(native["derived_sources"])
        if any(
            observed_consumer_sites(resolved[sid])
            for sid in sorted(go_sources)
            if resolved[sid]["path"].endswith(".go")
        ):
            authored_go = {pid: with_roles[pid] for pid in eligible_go}
            offers, additional, unknown = find_observed_consumer_differences(
                consumers, resolved, authored_go
            )
            available = {**authored_go, **programs, **additional}
            nominate(
                "observed_consumer",
                rank_observed_consumers(offers, available),
                available,
            )
            if unknown:
                unresolved["observed_consumer"] = unknown

    offers_by_origin, js = javascript_combinations(
        authored,
        repository,
        inventory,
        sources,
        submitted,
        patch,
        typescript=typescript,
    )
    for origin, (offers, materials) in offers_by_origin.items():
        nominate(
            origin,
            offers,
            {**materials, **programs} if origin == "declared_member" else materials,
        )
    if js.get("unresolved_declarations"):
        unresolved["declarations"] = js["unresolved_declarations"]
    guest, materials, details = find_guest_pairs(
        authored, repository, sources, submitted, executions, issue, patch
    )
    for origin, offers in guest.items():
        nominate(origin, offers, materials)
    if details:
        failures = details["diagnostics"]
        unresolved["guest_inputs"] = [
            *failures["unparsed_materials"],
            *failures["unparsed_literals"],
        ]

    choices = select_evidence_combinations(
        rankings[VALIDATION_USE],
        (r for kind, rows in rankings.items() if kind != VALIDATION_USE for r in rows),
    )
    return {
        "rankings": rankings,
        "choices": choices,
        "packages": {
            r["complete_identity"]: payloads[r["complete_identity"]] for r in choices
        },
        "unresolved": unresolved,
    }


def search_combinations(
    authored,
    repository,
    sources,
    submitted,
    executions,
    issue,
    patch,
    replay,
    *,
    typescript=None,
):
    """Search recovered programs in one trajectory using only its public task and replay."""
    native = search_program_pairs(
        authored,
        repository,
        selection="validation_usage",
        budget=10,
        guidance=public_guidance(issue, patch),
        source_effects=source_footprints(sources, patch),
        parameter_relations=source_parameter_model(issue, patch, sources),
        sources=sources,
        submitted_sha=submitted,
        source_entry_patch=patch,
        observed_executions=executions,
        callback_setup_outcome=runner_setup_outcomes(executions, replay),
    )
    result = select_combinations(
        authored,
        repository,
        sources,
        submitted,
        executions,
        issue,
        patch,
        native,
        typescript=typescript,
    )
    result["sources"] = {**sources, **native["derived_sources"]}
    result["unresolved"]["source_connections"] = native["uniform_unresolved"]
    result["unresolved"]["source_callbacks"] = native["source_callback_relations"][
        "unresolved"
    ]
    result["unresolved"]["source_declarations"] = {
        language: report["unresolved"]
        for language, report in native["source_declaration_relations"].items()
    }
    runtime = native["execution_inputs"]
    context_ids = {
        context
        for pair in result["packages"].values()
        for program in pair
        for context in program.get("consumer_source_contexts", ())
    }
    result["consumer_contexts"] = {
        ident: runtime["consumer_source_contexts"][ident]
        for ident in sorted(context_ids)
    }
    execution_failures = []
    for item in runtime["unresolved"]:
        if "program_indices_by_sha256" in item:
            item = dict(item)
            positions = item.pop("program_indices_by_sha256")
            item["programs_by_sha256"] = {
                sha: [native["programs"][i]["id"] for i in indices]
                for sha, indices in positions.items()
            }
        execution_failures.append(item)
    result["unresolved"]["execution_inputs"] = execution_failures
    return result


def write_combination_evidence(out, result):
    parts = chain(
        (
            part
            for pair in result["packages"].values()
            for p in pair
            for part in p["parts"]
        ),
        (
            part
            for context in result["consumer_contexts"].values()
            for part in context["parts"]
        ),
    )
    excerpts = {}
    for part in parts:
        sid = part["source"]
        if sid not in excerpts:
            source = result["sources"][sid]
            excerpts[sid] = (
                {"path": source["path"], "sha256": source["sha256"]},
                source["text"].encode(),
                {},
            )
        _, raw, ranges = excerpts[sid]
        for start, stop in part["ranges"]:
            if (start, stop) not in ranges:
                ranges[start, stop] = raw[start:stop].decode()
    write_json(out / "rankings.json", result["rankings"])
    write_json(out / "choices.json", result["choices"])
    write_behavior_graph(out / "packages.json.gz", result["packages"])
    write_behavior_graph(
        out / "consumer_source_contexts.json.gz", result["consumer_contexts"]
    )
    write_behavior_graph(
        out / "source_parts.json.gz",
        {
            sid: {
                **metadata,
                "excerpts": [
                    {"range": span, "text": text}
                    for span, text in sorted(ranges.items())
                ],
            }
            for sid, (metadata, _, ranges) in excerpts.items()
        },
    )


def write_combinations(manifest_path, out, *, typescript=None):
    """Write selected originals and shared source excerpts to a new output directory."""
    out = Path(out)
    out.mkdir(parents=True)
    material = recover_materials(manifest_path)
    authored, repository = (
        material["agent"]["programs"],
        material["repository"]["programs"],
    )
    result = search_combinations(
        authored,
        repository,
        material["sources"],
        material["submitted"],
        material["executions"],
        material["issue"],
        material["patch"],
        material["replay"],
        typescript=typescript,
    )
    write_combination_evidence(out, result)
    unresolved = {
        **result["unresolved"],
        "carriers": material["carrier_issues"],
        "agent": material["agent"]["unresolved"],
        "repository": material["repository"]["unresolved"],
        "source_reads": material["unresolved_reads"],
        "unparsed_sources": material["unparsed_sources"],
        "interpreter_entries": material["interpreter_entries"]["unresolved"],
    }
    write_behavior_graph(out / "unresolved.json.gz", unresolved)
    summary = {
        "output": str(out),
        "candidates": len(
            {
                r["complete_identity"]
                for rows in result["rankings"].values()
                for r in rows
            }
        ),
        "selected": len(result["choices"]),
    }
    write_json(out / "summary.json", summary)
    return summary
