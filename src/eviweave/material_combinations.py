"""Find and order up to ten pairs of source-backed validation evidence."""

from collections import defaultdict
from itertools import chain
from pathlib import Path

from .artifacts import read_json, write_json
from .callback_setup_replay import runner_setup_outcomes
from .condition_selection import add_donors, choose
from .condition_sources import interfaces
from .execution_input_ports import attach_input_execution
from .javascript_combinations import javascript_combinations
from .material_io import material_bytes, pair_identity
from .operation_contexts import operation_sites
from .program_ranking import public_guidance
from .program_search import search_program_pairs
from .recover_materials import recover_materials
from .rust_footprints import source_footprints
from .semantic_selection.evidence import EvidenceSearch, SemanticEvidence
from .slice_behavior import write_behavior_graph
from .source_parameter_relations import source_parameter_model
from .usage_closure import complete, usage_sites
from .validation_sessions import sessions

VALIDATION_USE = "same_operation_and_source_connections"


def validation_candidates(
    native, sources, submitted, issue, patch, actions, *, usage=None
):
    """Recover the validation pool and the original pair shortlist for either ranker."""
    inventory = native["programs"]
    domain = native["condition_domain"]
    issues = []
    extra = list(sessions(actions, sources, inventory))
    extra.extend(
        interfaces(
            inventory, domain["eligible"], sources, submitted, issue, patch, issues
        )
    )
    material = list(inventory)
    profiles = list(native["program_profiles"])
    links = list(domain["qualified"])
    add_donors(
        material,
        profiles,
        links,
        set(domain["eligible"]),
        extra,
        issue,
        excluded=set(domain["excluded"]),
    )
    prior = [
        dict(c, rank=k)
        for k, c in enumerate(
            (row for row in native["candidates"] if row["B"] is not None), 1
        )
    ]
    selected = choose(material, profiles, links, prior, issue)
    new_links = {}
    if usage is not None:
        new_links = complete(
            material,
            selected,
            sources,
            issue,
            patch,
            usage,
            excluded=set(domain["excluded"]),
        )
        profiles.extend(
            {"occurrences": [], "issues": []}
            for _ in range(len(material) - len(profiles))
        )
    return material, profiles, links, selected, prior, new_links, issues


def select_combinations(
    native, sources, submitted, issue, patch, actions, *, usage=None
):
    """Order directed pairs once. Additional evidence occupies real slots in the same budget."""
    material, profiles, links, selected, prior, new_links, issues = validation_candidates(
        native, sources, submitted, issue, patch, actions, usage=usage
    )
    admitted = {(r["a"], r["b"]): r for r in links}
    admitted.update(new_links)
    ranked = {(row["A"], row["B"]): row for row in prior}
    choices = []
    packages = {}
    relations = {}
    rankings = defaultdict(list)
    for rank, (i, j) in enumerate(selected, 1):
        left, right = [
            attach_input_execution(material[k], native["execution_attachments"])
            for k in (i, j)
        ]
        a, b = left["id"], right["id"]
        identity = pair_identity(left, right)
        if (a, b) in ranked and (i, j) not in new_links:
            origin = VALIDATION_USE
            relation = ranked[a, b]
            position = relation["rank"]
        else:
            origin = "condition_coverage"
            link = admitted[i, j]
            relation = {
                "A": a,
                "B": b,
                "common": link["common"],
                "anchors": link.get("anchors", []),
                "operation_sites": {
                    material[k]["id"]: operation_sites(profiles[k]) for k in (i, j)
                },
            }
            if right["kind"] == "interface_projection":
                relation["members_outside_validation"] = right["novelty"]
            if "basis" in link:
                relation["usage_basis"] = link["basis"]
                relation["usage_sites"] = usage_sites(left, right, relation)
            position = len(rankings[origin]) + 1
        choice = {
            "A": a,
            "B": b,
            "origin": origin,
            "complete_identity": identity,
            "host": [left["path"], left["name"]]
            if left["kind"] in {"formal_test", "repository_test"}
            else [a],
            "bytes": material_bytes(left) + material_bytes(right),
        }
        rankings[origin].append(choice)
        choices.append(dict(choice, rank=rank, local_rank=position))
        packages[identity] = [left, right]
        relations[identity] = [{"origin": origin, "relation": relation}]
    return {
        "candidate_count": len(
            {
                (material[i]["id"], material[j]["id"])
                for (i, j), link in admitted.items()
                if not link.get("returned_consumer_only")
            }
            | ranked.keys()
        ),
        "choices": choices,
        "rankings": dict(rankings),
        "packages": packages,
        "match_relations": relations,
        "unresolved": {"interfaces": issues},
    }


def validation_domain(
    authored, repository, sources, submitted, executions, issue, patch, replay, semantic
):
    """The ordinary static search is shared with the archived control experiment."""
    return search_program_pairs(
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
        semantic=semantic,
    )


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
    actions=(),
    usage=None,
    typescript=None,
    semantic=None,
):
    """Search supplied programs. Manifest-backed witnesses come from their collection's semantic context."""
    semantic = EvidenceSearch(SemanticEvidence() if semantic is None else semantic)
    sources = dict(sources)
    native = validation_domain(
        authored,
        repository,
        sources,
        submitted,
        executions,
        issue,
        patch,
        replay,
        semantic,
    )
    sources.update(native["derived_sources"])
    result = select_combinations(
        native, sources, submitted, issue, patch, actions, usage=usage
    )
    # Explicit TypeScript inspection only annotates an already selected directed pair.
    if typescript is not None:
        offers, report = javascript_combinations(
            authored,
            repository,
            native["programs"],
            sources,
            submitted,
            patch,
            typescript=typescript,
        )
        chosen = {(r["A"], r["B"]): r["complete_identity"] for r in result["choices"]}
        for origin, (rows, _) in offers.items():
            for row in rows:
                pair = row["A"], row["B"]
                if pair in chosen:
                    result["match_relations"][chosen[pair]].append(
                        {"origin": origin, "relation": row}
                    )
        if report.get("unresolved_declarations"):
            result["unresolved"]["declarations"] = report["unresolved_declarations"]
    result["sources"] = sources
    attach_contexts(result, native)
    return result


def attach_contexts(result, native):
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
    write_behavior_graph(out / "match_relations.json.gz", result["match_relations"])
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


def write_combinations(manifest_path, out, *, typescript=None, cited_examples=None):
    """Write selected originals and shared source excerpts to a new output directory."""
    semantic = SemanticEvidence()
    material = recover_materials(manifest_path, semantic=semantic)
    if cited_examples is not None:
        material["usage"].papers = read_json(cited_examples)
    return write_material_combinations(
        material, out, typescript=typescript, semantic=semantic
    )


def write_material_combinations(material, out, *, semantic, typescript=None):
    """Search an adapted material set with the evidence recovered alongside it."""
    out = Path(out)
    out.mkdir(parents=True)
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
        actions=material["actions"],
        usage=material["usage"],
        typescript=typescript,
        semantic=semantic,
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
        "candidates": result["candidate_count"],
        "selected": len(result["choices"]),
    }
    write_json(out / "summary.json", summary)
    return summary
