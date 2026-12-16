"""Project historical evidence onto occurrence roles, independently of edit pairs."""

from collections import defaultdict
from functools import cache


def connect(index, names, pairs):
    """Keep a definition, a second use, and a result consumer distinct.

    Operation ranges are local. Source receipts refer to the original file.
    An unresolved peer never becomes permission to transplant a value.
    """
    edges = defaultdict(dict)

    def add(at, kind, role, peer):
        if at and peer and at != peer:
            edges[at][kind, role, peer] = None

    def site(label, span):
        return index.location.get((label, tuple(span)))

    @cache
    def source_sites(label):
        program = index.programs[index.ids[label]]
        offsets = []
        offset = 0
        for lo, hi in program["ranges"]:
            offsets.append((offset, offset + hi - lo, lo - offset))
            offset += hi - lo + 1
        result = {}
        for at in index.by_label[label]:
            a, b = index.calls[at]["range"]
            for lo, hi, shift in offsets:
                if lo <= a and b <= hi:
                    result[a + shift, b + shift] = at
                    break
        return result

    def original(label, ref):
        p = index.programs[index.ids[label]]
        if p["source"] == ref["source"] and p["path"] == ref["path"]:
            return source_sites(label).get(tuple(ref["range"]))

    def returns(frame):
        # Verify the consumer on the *same* fragment even if the other
        # fragment was pruned. The target recipe alone can be ambiguous.
        label = names.get(frame["program"])
        source = frame["source_binding"]
        if label is None or source["basis"] != "exact_native_source_call":
            return
        outputs = {ref["output_slot"] for ref in source["output_refs"]}
        for binding in frame["target_port_bindings"]:
            role = binding["root_port"]
            # An embedded call belongs to the supplied program. Its literal
            # range is not a producer or consumer in the host's call index.
            if role == "input_program":
                continue
            for span in binding["target_ranges"]:
                at = site(label, span)
                if not at or index.calls[at]["api"] != binding["target"]:
                    continue
                event = index.events[at]
                # Two names bound by a single Go call can denote different
                # results. The source receipt licenses only its own output.
                part = event.get("components", {}).get(role)
                if part and part[1] not in outputs:
                    continue
                for api, lo, hi in binding["provider_ranges"]:
                    peer = site(label, (lo, hi))
                    if (
                        peer
                        and index.calls[peer]["api"] == api
                        and peer[1] in event["sources"].get(role, ())
                    ):
                        add(at, "return", role, peer)

    for pair in pairs:
        for frame in pair.get("source_frames", ()):
            if "returned_proposal_ref" in frame:
                if "program" in frame:
                    returns(frame)
            else:
                proposal = frame["proposal"]
                if "host_program" in proposal:
                    h = names.get(proposal["host_program"])
                    d = names.get(proposal["donor_program"])
                    add(
                        site(h, proposal["host_operation"]["range"]),
                        frame["kind"],
                        "input",
                        site(d, proposal["donor_operation"]["range"]),
                    )

        for relation in pair["source_relations"]:
            r = relation["receipt"]
            kind = relation["atom"][0]
            role = relation["port"]
            if "host_root" in r and "donor_root" in r:
                h, d = r["host_root"], r["donor_root"]
                for a in h["operation_ranges"]:
                    for b in d["operation_ranges"]:
                        add(
                            site(names.get(h["program"]), a),
                            kind,
                            role,
                            site(names.get(d["program"]), b),
                        )
                continue
            if "host_index" in r:
                h, d = (
                    index.labels.get(r["host_index"]),
                    index.labels.get(r["donor_index"]),
                )
            else:
                h, d = names.get(pair["A"]), names.get(pair["B"])
            if not h or not d:
                continue
            if "host_operation_ranges" in r and "donor_operation_ranges" in r:
                for a in r["host_operation_ranges"]:
                    for b in r["donor_operation_ranges"]:
                        add(site(h, a), kind, role, site(d, b))
            elif "A_call" in r and "B_call" in r:
                add(original(h, r["A_call"]), kind, role, original(d, r["B_call"]))
            elif "A_observation" in r and "B_production" in r:
                for obs in r["A_observation"]:
                    for write in r["B_production"]:
                        add(original(h, obs), kind, role, original(d, write))
            elif "call_range" in r and "definition_range" in r:
                caller = names.get(r["A"])
                definition = names.get(r["B"])
                at = site(caller, r["call_range"])
                if at and definition and index.calls[at]["api"] == r["api"]:
                    add(at, kind, "definition", (definition, None))

    for at, records in edges.items():
        index.dependencies[at].extend(records)
