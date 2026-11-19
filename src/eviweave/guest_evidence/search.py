"""Find complementary validation inputs consumed by the same Go guest operation."""

import re
from collections import defaultdict
from functools import cache

from ..anchors import _parser
from ..go_dispatch_registry import registry as build_registry
from ..input_example_pairs import contains, select, split_examples, tokens
from ..material_io import material_bytes
from . import callback_forms, callback_rank, language, language_rank, value_rank
from .cold_inputs import inputs


def callback_sites(agent, raw, sources):
    @cache
    def unit(p):
        material = agent[p]
        root = (
            _parser(".go").parse(sources[material["source"]]["text"].encode()).root_node
        )
        fn = root.descendant_for_byte_range(*material["body_range"])
        return root, callback_forms.registrations(
            fn
        ) if fn.type == "function_declaration" and not fn.has_error else []

    result = []
    for r in raw:
        mid = r["program"]
        if (
            mid not in agent
            or r["kind"] != "bound_input"
            or "panic(" not in agent[mid]["text"]
            or not callback_forms.guest_calls(r["payload"])
        ):
            continue
        if r["source"] != agent[mid]["source"]:
            continue
        root, regs = unit(mid)
        n = root.descendant_for_byte_range(*r["range"])
        if n.parent.type != "argument_list":
            continue
        host = n.parent.parent
        envs = [
            language.text(a) for a in n.parent.named_children if a.type == "identifier"
        ]
        for reg in callback_forms.join(regs, envs, r["payload"], host.start_byte):
            result.append(
                {
                    "program": mid,
                    "source": r["source"],
                    "route": r["route"],
                    "port": r["port"],
                    "origin": {"range": r["range"]},
                    "guest": r["payload"],
                    "host_call": language.text(host),
                    "host_call_range": language.loc(host),
                    **reg,
                }
            )
    return result


def obs_shape(row):
    # Keep the actual observed expression and comparison literals. Normalize
    # only the unique read of the specific result slot in this observation.
    a, b = row["binding_use"]["range"]
    off = row["observer"]["range"][0]
    raw = row["text"].encode()
    assert raw[a - off : b - off].decode() == row["identifier"]
    return (
        row["link"],
        row["result_slot"],
        row["consumer"],
        row["argument"],
        *row.get("bound_observer_arguments", ()),
        (raw[: a - off] + b"$result" + raw[b - off :]).decode(),
    )


def public_examples(raw, issue, agent, sizes):
    examples = {s: tokens(s) for s in set(re.findall(r"(?<!`)`([^`\n]+)`(?!`)", issue))}
    examples = {s: v for s, v in examples.items() if v}

    @cache
    def matched(text):
        sig = tokens(text)
        return frozenset(s for s, v in examples.items() if contains(sig, v))

    profiles = []
    by_port = defaultdict(dict)
    for row in raw:
        if row["kind"] not in {"bound_input", "observed_argv_input"}:
            continue
        mid, pid = row["program"], row["port"]
        found = matched(row["payload"])
        profiles.append((mid, pid, found))
        by_port[pid].setdefault(mid, defaultdict(set))[row["payload"]].update(
            obs_shape(v) for v in row.get("observations", [])
        )

    def exchange(host, donor):
        return any(
            options - other
            for x, options in host.items()
            for y, other in donor.items()
            if y not in host
        )

    pairs = (
        (a, b, [pid])
        for pid, materials in by_port.items()
        for a in sorted(materials.keys() & agent)
        for b in sorted(materials)
        if a != b
        and (
            exchange(materials[a], materials[b]) or exchange(materials[b], materials[a])
        )
    )
    matches = split_examples(profiles, pairs)
    return select(
        [{"A": a, "B": b, "combinations": v} for (a, b), v in matches.items()], sizes
    )


def rank(agents, repo, sources, public, cold):
    eligible = {p["id"]: p for p in agents}
    programs = {
        p["id"]: dict(
            p,
            agent_eligible=p["id"] in eligible,
            agent_carrier_ids=p["carrier_ids"] if p["id"] in eligible else [],
        )
        for p in repo + agents
    }
    sizes = {k: material_bytes(v) for k, v in programs.items()}
    raw, ports, registry, sigs = (
        cold[k] for k in ["raw", "ports", "registry", "signatures"]
    )
    examples = public_examples(raw, public["issue"], set(eligible), sizes)
    with_language, bindings, pairs = language_rank.rank(
        raw, public["issue"], registry, eligible, programs
    )
    values, v_receipt = value_rank.rank(
        raw,
        programs,
        ports,
        sigs,
        sizes,
        public["issue"],
        registry,
        with_language,
        bindings,
        pairs,
        sources,
    )
    leads = callback_sites(eligible, raw, sources)
    callbacks, c_receipt = callback_rank.rank(
        leads,
        {"ports": ports, "registered": registry},
        sigs,
        programs,
        sources,
        eligible,
        sizes,
    )
    full = {
        "public_example": examples,
        "guest_consumer": with_language,
        "guest_value": values,
        "guest_callback": callbacks,
    }
    ids = {row[key] for rows in full.values() for row in rows for key in ("A", "B")}
    return (
        full,
        {key: programs[key] for key in sorted(ids)},
        {
            "examples": examples,
            "guest_consumer": with_language,
            "value_screen": v_receipt,
            "callback": c_receipt,
        },
    )


def find_guest_pairs(agent, repository, sources, submitted, executions, issue, patch):
    if not any(
        path.endswith(".go") and not path.endswith("_test.go") for path in submitted
    ):
        return {}, {}, {}
    registry = build_registry(sources, submitted)
    examples = {
        example
        for example in re.findall(r"(?<!`)`([^`\n]+)`(?!`)", issue)
        if tokens(example)
    }
    if not registry and len(examples) < 2:
        return {}, {}, {}
    public = {"issue": issue, "patch": patch}
    ports, rows, signatures, diagnostics = inputs(
        agent, repository, sources, submitted, executions, public
    )
    views, materials, evidence = rank(
        agent,
        repository,
        sources,
        public,
        {"raw": rows, "ports": ports, "signatures": signatures, "registry": registry},
    )
    return (
        views,
        materials,
        {
            "ports": ports,
            "registered_names": sorted(registry),
            "input_sites": len(rows),
            "diagnostics": diagnostics,
            **evidence,
        },
    )
