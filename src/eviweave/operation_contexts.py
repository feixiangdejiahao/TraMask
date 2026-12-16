"""Locate uses in the exact selected fragments, in UTF-8 byte coordinates."""

from collections import defaultdict


def operation_sites(analysis):
    """Keep occurrences separate even when the ranker shares their profile."""
    sites = []
    for call in analysis["occurrences"]:
        sites.append(
            {
                "api": call["api"],
                "range": call["range"],
                "scope": call["scope"],
                "inputs": call["input_expressions"],
                "providers": call["input_sources"],
                "possible_reads": call["observations"],
            }
        )
    return {"sites": sites, "issues": analysis["issues"]}


def locate_contexts(relation, programs):
    """Resolve one ranking view. A frame index belongs to that view alone."""
    index = defaultdict(list)
    for program, data in programs.items():
        for i, call in enumerate(data["sites"]):
            index[program, call["api"], tuple(call["range"])].append(i)

    def bind(endpoint):
        if "frame_offer" in endpoint:
            return {"frame": relation["source_frames"][endpoint["frame_offer"]]}
        sites, unresolved = [], []
        for span in endpoint["operation_ranges"]:
            key = (endpoint["program"], endpoint["api"], tuple(span))
            if key in index:
                sites.extend(index[key])
            else:
                unresolved.append(span)
        return {**endpoint, "sites": sites, "unresolved_ranges": unresolved}

    witnesses = relation["context_witnesses"]
    return {**witnesses, "sources": [bind(s) for s in witnesses["sources"]]}
