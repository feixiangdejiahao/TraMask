"""Rank an executable contrast, rooted in a validation use, at an observed read."""

import re
from collections import defaultdict
from itertools import chain

from .agentic_construct import split_prod_patch_by_file
from .execution_evidence import observed_uses
from .material_combinations import validation_candidates, validation_domain
from .operation_contexts import operation_sites
from .program_ranking import _terms
from .recover_materials import recover_materials
from .relation_probe import OBSERVE, instruction, prompt
from .semantic_selection.evidence import EvidenceSearch, SemanticEvidence


def manifest_panel(manifest):
    """Build a ranker's input from an ordinary replay manifest, with no experiment cache."""
    evidence = SemanticEvidence()
    data = recover_materials(manifest, semantic=evidence)
    sources = dict(data["sources"])
    issue, patch, submitted = data["issue"], data["patch"], data["submitted"]
    native = validation_domain(
        data["agent"]["programs"],
        data["repository"]["programs"],
        sources,
        submitted,
        data["executions"],
        issue,
        patch,
        data["replay"],
        EvidenceSearch(evidence),
    )
    sources.update(native["derived_sources"])
    programs, profiles, links, selected, prior, _, issues = validation_candidates(
        native, sources, submitted, issue, patch, data["actions"], usage=data["usage"]
    )
    sites = [operation_sites(p) for p in profiles]
    workspace = panel(programs, sites, links, selected, issue, patch)
    failures = {
        "interfaces": issues,
        "carriers": data["carrier_issues"],
        "agent": data["agent"]["unresolved"],
        "repository": data["repository"]["unresolved"],
        "source_reads": data["unresolved_reads"],
        "unparsed_sources": data["unparsed_sources"],
        "interpreter_entries": data["interpreter_entries"]["unresolved"],
        "source_connections": native["uniform_unresolved"],
    }
    observed = observed_uses(
        programs,
        data["executions"],
        submitted,
        calls=data["replay"] / "runtime" / "calls",
    )
    return issue, workspace, sites, programs, prior, observed, failures


def _changed_source(patch):
    """Index post-image hunk lines by their delivered path and one-based coordinates."""
    for path, diff in split_prod_patch_by_file(patch):
        for hunk in re.split(r"(?m)^@@ ", diff)[1:]:
            header, _, body = hunk.partition("\n")
            start = int(header.split()[1][1:].split(",")[0])
            lines = [s[1:] for s in body.splitlines() if s.startswith(("+", " "))]
            for offset in range(0, len(lines), 60):
                part = lines[offset : offset + 60]
                row = start + offset
                yield {
                    "path": path,
                    "name": f"L{row}-{row + len(part) - 1}",
                    "kind": "implementation_change",
                    "text": "\n".join(part),
                }


def _coordinates(program, profile):
    """Project local input choices, crediting nested fields to the operation that takes them."""
    raw = program["text"].encode()
    for site in profile["sites"]:
        for inp, source in zip(site["inputs"], site["providers"], strict=True):
            slot = inp["slot"]
            assert slot == source["slot"]
            if slot in ("receiver", "callable"):
                continue
            begin, end = inp["range"]
            fields = [
                (kind[1], lo, hi)
                for kind, lo, hi in source["input_relations"]
                if kind[0] == "field_choice" and begin <= lo < hi <= end
            ]
            children = [
                (start, stop)
                for _, start, stop in source["operation_ranges"]
                if begin <= start < stop <= end
            ]
            for field, lo, hi in fields or [("", begin, end)]:
                if any(start <= lo and hi <= stop for start, stop in children):
                    continue
                value = raw[lo:hi].decode().strip()
                if len(value) > 120 or not value or not field and value.isidentifier():
                    continue
                yield (site["api"], slot, field), value


def _calls(profile):
    return {s["api"].rsplit(".", 1)[-1] for s in profile["sites"]}


def _portfolio(programs, profiles, links, selected, issue, changed, budget):
    """Cover request terms, changed calls and concrete inputs once within the text budget."""
    prior = {i for pair in selected for i in pair}
    request = _terms(issue)
    active = prior | {i for link in links for i in (link["a"], link["b"])}
    active.update(i for i, p in enumerate(programs) if p["agent_eligible"])
    features = {}
    seen = set()
    for i in sorted(
        active, key=lambda i: (not programs[i]["agent_eligible"], i not in prior, i)
    ):
        p = programs[i]
        if len(p["text"]) > budget or (p["path"], p["text"]) in seen:
            continue
        common = _calls(profiles[i]) & changed
        if not p["agent_eligible"] and i not in prior:
            if p["kind"] not in (
                "repository_test",
                "registration_unknown",
                "usage_example",
            ):
                continue
            if not common and not request.intersection(_terms(p["name"])):
                continue
        seen.add((p["path"], p["text"]))
        words = _terms(p["name"] + " " + p["text"])
        f = {("request", w) for w in words & request}
        for site in profiles[i]["sites"]:
            name = site["api"].rsplit(".", 1)[-1]
            if name in common:
                arity = sum(
                    arg["slot"] not in ("receiver", "callable")
                    for arg in site["inputs"]
                )
                f.add(("call", name, arity))
        for key, value in _coordinates(p, profiles[i]):
            if (_terms(key[2] or key[0].rsplit(".", 1)[-1]) & request) and len(
                value
            ) < 72:
                f.add(("form", key, value))
        features[i] = f
    covered = set()
    chosen = []
    left = budget

    def score(i):
        return len(features[i] - covered), -len(programs[i]["text"]), -i

    while features:
        viable = [i for i in features if len(programs[i]["text"]) <= left]
        if not viable:
            break
        i = max(viable, key=score)
        chosen.append(i)
        covered.update(features.pop(i))
        left -= len(programs[i]["text"])
    return chosen


def _shapes(profile):
    for site in profile["sites"]:
        fields = set()
        for arg, source in zip(site["inputs"], site["providers"], strict=True):
            lo, hi = arg["range"]
            if arg["slot"] not in ("receiver", "callable"):
                fields.update(
                    rel[1]
                    for rel, start, stop in source["input_relations"]
                    if rel[0] == "field_choice" and lo <= start < stop <= hi
                )
        n = sum(a["slot"] not in ("receiver", "callable") for a in site["inputs"])
        yield (site["api"], n, tuple(sorted(fields))), site["range"]


def _neighbors(programs, profiles, links, indices, changed, request, limit):
    """Look outside the workspace for an unseen call shape or a new client of the same API."""
    covered = {shape for i in indices for shape, _ in _shapes(profiles[i])}
    apis = {key[0] for key in covered}
    clients = {
        (programs[i]["path"], key[0])
        for i in indices
        for key, _ in _shapes(profiles[i])
    }
    active = {i for link in links for i in (link["a"], link["b"])} - set(indices)
    offers = []
    for i in sorted(active):
        p = programs[i]
        if not p["agent_eligible"] and p["kind"] not in (
            "registration_unknown",
            "repository_test",
            "usage_example",
        ):
            continue
        for shape, span in _shapes(profiles[i]):
            api = shape[0]
            name = api.rsplit(".", 1)[-1]
            if api not in apis and name not in changed:
                continue
            key = (p["path"], api)
            if key in clients and shape in covered:
                continue
            cost = len(p["text"])
            score = (
                name in changed,
                api in apis,
                shape not in covered,
                bool(_terms(name) & request),
            )
            offers.append((tuple(-int(s) for s in score), cost, i, span, key, shape))
    # Take turns across operations. A variadic API may expose hundreds of
    # argument shapes, all less useful than the first alternative on another API.
    groups = defaultdict(list)
    for offer in sorted(offers):
        groups[offer[-1][0]].append(offer)
    queue = sorted(
        (j, offer) for group in groups.values() for j, offer in enumerate(group)
    )
    excerpts = {}
    seen = set()
    for _, (_, _, i, (lo, hi), key, shape) in queue:
        if i in excerpts or key in clients and shape in covered:
            continue
        snippet = programs[i]["text"].encode()[lo:hi].decode()
        excerpt = snippet if len(snippet) <= 310 else snippet[:310] + " …"
        if (shape[0], excerpt) in seen:
            continue
        seen.add((shape[0], excerpt))
        limit -= len(excerpt) + len(programs[i]["path"]) + len(programs[i]["name"]) + 16
        if limit < 0:
            break
        excerpts[i] = excerpt
        clients.add(key)
        covered.add(shape)
    return excerpts


def _use(program, label):
    return {
        "label": label,
        **{
            k: program[k]
            for k in (
                "id",
                "path",
                "name",
                "text",
                "kind",
                "source",
                "ranges",
                "agent_eligible",
            )
        },
    }


def program_workspace(ws, programs, sites):
    """Do not use a prompt's character budget as a reachability filter.

    All validation hosts that the agent exercised or wrote are eligible for
    path analysis. Keep registered callback bodies and other clients that
    may complete a return path. Only a complete contrast can consume a rank.
    """
    from .observation_gaps import HOSTS
    from .value_routes import return_clients

    hosts = dict.fromkeys(ws["indices"])
    callbacks = []
    for i, (program, profile) in enumerate(zip(programs, sites, strict=True)):
        if not profile["sites"]:
            continue
        if program["agent_eligible"] and program["kind"] in HOSTS:
            hosts[i] = None
        elif program["kind"] == "production_callback":
            callbacks.append(i)
    clients = {
        i: excerpt
        for i, excerpt in zip(ws["neighbors"], ws["excerpts"], strict=True)
        if i not in hosts
    }
    for i in chain(callbacks, return_clients(hosts, programs, sites)):
        if i not in hosts:
            clients.setdefault(i, programs[i]["text"])

    uses = [
        _use(programs[i], f"{prefix}{rank}")
        for prefix, entries in (("U", hosts), ("X", clients))
        for rank, i in enumerate(entries, 1)
    ]
    uses.extend(u for u in ws["uses"] if u["label"].startswith("D"))
    return dict(
        ws,
        indices=list(hosts),
        neighbors=list(clients),
        uses=uses,
        excerpts=list(clients.values()),
    )


def panel(programs, profiles, links, selected, issue, patch, *, limit=46000):
    """Keep two separate namespaces for observed uses and implementation conditions."""
    changes = list(_changed_source(patch))
    changed = set(
        re.findall(r"\b([a-zA-Z_$][\w$]*)\s*\(", "\n".join(p["text"] for p in changes))
    )
    request = _terms(issue)
    indices = _portfolio(programs, profiles, links, selected, issue, changed, limit)
    names = {i: f"U{j}" for j, i in enumerate(indices, 1)}
    other = _neighbors(programs, profiles, links, indices, changed, request, limit // 3)
    names.update({i: f"X{j}" for j, i in enumerate(other, 1)})
    uses = [_use(programs[i], label) for i, label in names.items()]
    uses.extend(dict(label=f"D{j}", **item) for j, item in enumerate(changes, 1))
    return {
        "indices": indices,
        "neighbors": list(other),
        "uses": uses,
        "excerpts": list(other.values()),
    }


def writer_input(uses, row, destination, runner, *, witness=False):
    """Prepare one comparison. Witness mode requires the path recorder."""
    by_label = {p["label"]: p for p in uses}
    pair = [
        dict(by_label[key], name=f"{by_label[key]['name']} [{key}]", parts=[])
        for key in (row["host"], row["donor"])
    ]
    evidence = prompt(pair, {}, destination, runner, None)
    support = row.get("support")
    if support and support not in (row["host"], row["donor"]):
        part = by_label[support]
        evidence += f"\n\nC {part['path']} {part['name']} [{support}]\n{part['text']}"
    if "occurrences" in row:
        from .behavior_paths import position

        evidence += "\n\nCITED SOURCE LOCATIONS (verify the proposed interpretation against these sites)"
        for role, key in row["occurrences"].items():
            raw = by_label[key.split(".")[0]]["text"].encode()
            start, end = row["citations"][role]
            evidence += (
                f"\n{role} {key} {position(raw, start)} | {raw[start:end].decode()}"
            )
    if not witness:
        return OBSERVE, evidence + "\n\nSTATIC MATCH\n" + instruction(row)
    from .path_trace import WITNESS, trace_instructions

    if instructions := trace_instructions(row["path"]):
        evidence += "\n\n" + instructions
    return WITNESS, evidence + "\n\nSTATIC MATCH\n" + instruction(row)


def rank_manifest(manifest, ask=None):
    """Rank delivered program paths, optionally binding unresolved public interactions.

    Protect distinct program paths. Repeated modes may yield their slot. The caller receives
    the public evidence, never the evaluation inputs or the reference patch.
    """
    from .blobs import BlobStore
    from .callback_types import CallbackCheck
    from .consumer_context import interface_sources
    from .path_selection import select

    issue, base, sites, programs, prior, observed, unresolved = manifest_panel(manifest)
    workspace = program_workspace(base, programs, sites)
    unresolved["contrasts"] = []
    check = CallbackCheck(manifest)
    choices = select(
        workspace,
        programs,
        sites,
        prior,
        issue,
        interface_sources(programs, BlobStore(manifest.parent / "blobs")),
        ask=ask,
        callback_check=check,
        issues=unresolved["contrasts"],
        observed=observed,
    )
    return {
        "uses": workspace["uses"],
        "choices": choices,
        "unresolved": unresolved,
        "callback_checks": check.records,
    }
