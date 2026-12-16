"""Nominate two historical spellings for an observed equality and raw comparator test."""

from collections import defaultdict
from pathlib import PurePosixPath
from .duration_relation import Source, normalized, ordered_inputs, pin_models, test_profiles


ORIGIN = "observed_equal_input_substitution"


def owned(program, node):
    return any(lo <= node.start_byte and node.end_byte <= hi for lo, hi in program["ranges"])


def magnitudes(test, rows, slots, model):
    """The observer must already check distinct spellings equal under the independent parser."""
    prior = set()
    control = None
    for row in rows:
        nodes = [row[key] for key in slots]
        raw = tuple(test.string(node) for node in nodes)
        if None in raw:
            continue
        prior.add(frozenset(raw))
        values = [normalized(s, model["units"], model["positions"]) for s in raw]
        if control is None and raw[0] != raw[1] and all(values) and values[0][0] == values[1][0]:
            control = [test.receipt(n) for n in nodes]
    return prior, control


def proposals(manifest, source_versions, material):
    """Return source-backed nominations, including externally archived parser files."""
    # Group original test declarations by submitted version and package directory.
    folders = defaultdict(list)
    for program in material["agent"]["programs"]:
        if (program["kind"] == "formal_test" and program["path"].endswith(".go")
                and material["submitted"].get(program["path"]) == program["sha256"]):
            folders[PurePosixPath(program["path"]).parent].append(program)

    offers, known_sources = [], dict(material["sources"])
    diagnostics = {"observer_tables": 0, "normalization_models": 0, "new_operand_pairs": 0}
    for directory, programs in folders.items():
        if not any("Zero" in p["text"] and "Equal" in p["text"] for p in programs):
            continue
        tests, declarations, observers, donors = {}, [], [], []
        for p in programs:
            sid = p["source"]
            if sid not in tests:
                tests[sid] = Source(sid, material["sources"][sid])
            test = tests[sid]
            fn = test.functions.get(p["name"])
            if fn is None:
                continue
            declarations.append((p, test, fn))
            for kind, row in test_profiles(test, fn):
                if kind == "tie":
                    if all(owned(p, a) for a in row[-1]):
                        observers.append((p, test, row))
                else:
                    norm, _, text, _, literal, _, assertion = row
                    if owned(p, literal) and owned(p, assertion):
                        donors.append((p, test, norm, text, literal, assertion))
        diagnostics["observer_tables"] += len(observers)
        if not observers or not donors:
            continue
        models, model_sources = pin_models(manifest, source_versions, material, {directory})
        known_sources.update(model_sources)
        diagnostics["normalization_models"] += len(models)
        for a, host, (fallback, comparator, normalizer, _, slots, rows, assertions) in observers:
            sort_inputs = [
                (owner, test, value, literal, fixture, steps)
                for owner, test, fn in declarations if test.package == host.package
                for value, literal, fixture, *steps in ordered_inputs(test, fn, comparator)
                if owned(owner, literal) and all(owned(owner, n) for n in steps)
            ]
            for model in models:
                checked, control = magnitudes(host, rows, slots, model)
                if control is None:
                    continue
                by_magnitude = defaultdict(list)
                for item in sort_inputs:
                    value = normalized(item[2], model["units"], model["positions"])
                    if value is not None:
                        by_magnitude[value[0]].append(item)
                for b, test, norm, raw, literal, observed in donors:
                    if a["id"] == b["id"] or test.package != host.package or norm != normalizer:
                        continue
                    value = normalized(raw, model["units"], model["positions"])
                    if value is None:
                        continue
                    for owner, sorted_test, other, node, fixture, steps in by_magnitude[value[0]]:
                        if other == raw or frozenset((raw, other)) in checked:
                            continue
                        source = model["source"]
                        evidence = {
                            "observer_assertions": [host.receipt(n) for n in assertions],
                            "observer_control": control,
                            "donor_input": test.receipt(literal),
                            "normalizer_observation": test.receipt(observed),
                            "ordered_input": sorted_test.receipt(node),
                            "ordered_fixture": sorted_test.receipt(fixture),
                            "ordered_capture": [sorted_test.receipt(n) for n in steps],
                            "normalization": [model["package_import"], model["pin"],
                                              *[source.receipt(model[k]) for k in ("parser", "unit_table", "digit")]],
                        }
                        offers.append({
                            "A": a, "B": b,
                            "support_roles": ("donor_input", "ordered_input", "ordered_fixture",
                                              "ordered_capture", "normalization"),
                            "proof": {"original_inputs": [raw, other], "magnitude": value[0],
                                      "observed_fallback": fallback, "observed_comparator": comparator,
                                      "ordered_input_owner": owner["id"], "evidence": evidence},
                        })
    diagnostics["new_operand_pairs"] = len(offers)
    return offers, known_sources, diagnostics
