"""Replay the previous host-interleaving experiment from its recovered nominations."""

import re
from collections import defaultdict
from pathlib import PurePosixPath

from .callable_result_edits import callable_reader_pairs
from .consumed_input_positions import consumed_input_positions
from .embedded_input_dependency import host_candidates, input_dependencies
from .execution_input_ports import attach_input_execution
from .guest_evidence.search import find_guest_pairs
from .historical_condition_transfer import rank_observers
from .javascript_combinations import javascript_combinations
from .material_io import material_bytes, pair_identity, validation_pool
from .material_rank_fusion import select_evidence_combinations
from .observation_scope import observation_scope_offers
from .observed_consumer_differences import (
    find_observed_consumer_differences,
    observed_consumer_sites,
    rank_observed_consumers,
)
from .operand_relations import operand_offers
from .recursive_schema_witness import recursive_schema_offers
from .reference_observations import reference_observation_pairs
from .semantic_selection.evidence import EvidenceSearch, SemanticEvidence
from .semantic_selection.receiver_summaries import factory_pairs, observation_boundary
from .state_transition_pairs import state_transition_pairs
from .structured_input_witness import style_attribute_offers

VALIDATION_USE = "same_operation_and_source_connections"


def receiver_return_pairs(authored, pool, sources, submitted, patch):
    return factory_pairs(authored, pool, sources, submitted, patch, split=True)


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
    semantic=None,
):
    """Join the usage-ordered candidates and the pairs found through specific source links."""
    if semantic is None:
        semantic = EvidenceSearch(SemanticEvidence())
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
    match_relations = defaultdict(list)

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
            match_relations[ident].append({"origin": origin, "relation": row})
        if rows or origin == VALIDATION_USE:
            rankings[origin] = rows

    nominate(VALIDATION_USE, native["candidates"], programs)
    offers, unknown = receiver_return_pairs(
        authored, original, sources, submitted, patch
    )
    boundaries = {
        (row["A"], row["B"]): observation_boundary(row["plan"]) for row in offers
    }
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
    semantic.publish_guests(guest, materials, authored, sources, submitted)
    for origin, offers in guest.items():
        nominate(origin, offers, materials)
    if details:
        failures = details["diagnostics"]
        unresolved["guest_inputs"] = [
            *failures["unparsed_materials"],
            *failures["unparsed_literals"],
        ]

    added, packages, matches = semantic.embedded_options(authored, repository)
    if added:
        rankings["embedded_go_file_observation"] = added
        payloads.update(packages)
        for identity, rows in matches.items():
            match_relations[identity].extend(rows)
    choices = select_evidence_combinations(
        rankings[VALIDATION_USE],
        (r for kind, rows in rankings.items() if kind != VALIDATION_USE for r in rows),
        receiver_boundaries=boundaries,
    )
    return {
        "rankings": rankings,
        "choices": choices,
        "packages": {
            r["complete_identity"]: payloads[r["complete_identity"]] for r in choices
        },
        "match_relations": {
            r["complete_identity"]: match_relations[r["complete_identity"]]
            for r in choices
        },
        "unresolved": unresolved,
    }
