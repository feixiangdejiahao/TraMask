"""Selection over edits to an observation path.

A direct use is stronger evidence than an API name. A process receipt supplies
context provenance, never an expected value, call reachability or a verdict.
"""

import json
import re
from collections import defaultdict

from .activation import preserve_activation
from .behavior_paths import Contrast, Edit, Uses, _context, source_position
from .consumer_paths import lexical_inputs, ordered_inputs, scoped_inputs, shared_inputs
from .event_routes import event_routes, first_reads
from .exit_windows import exit_windows
from .guard_interactions import guard_interactions
from .implicit_observations import implicit_observations
from .input_bindings import input_bindings
from .interventions import decision, form, overlaps, subject
from .joint_inputs import joint_inputs
from .observation_gaps import HOSTS
from .observation_search import joint_condition, returns
from .observation_windows import callback_windows, windows
from .program_ranking import _terms
from .role_alignment import syntax_key
from .state_interactions import state_interactions
from .structural_inputs import structural_inputs
from .value_routes import value_routes


def _record(index, edit, origin, info):
    host, donor = edit.at[0], edit.donor[0]
    if host == donor or not host.startswith("U"):
        raise ValueError((edit.at, edit.donor))
    row = dict(
        a=index.ids[host],
        b=index.ids.get(donor, donor),
        host=host,
        donor=donor,
        keep=edit.keep,
        control=edit.control,
        variant=edit.variant,
        read=edit.read,
        path=index.path(edit, origin),
        **info,
    )
    row["path"]["decision"] = decision(index, edit)
    if edit.assumption:
        row["hypothesis"] = {
            "role": edit.slot,
            "status": "unverified",
            "condition": edit.assumption,
        }
    if edit.support:
        row["support"] = edit.support[0][0]
    return row


def _execution(index, at):
    """Script evidence dominates file reads. Preserve all exits in the record."""
    history = index.observed.get(at[0])
    if history is None:
        return 0
    return (
        2
        if any(r["scope"] == "script" and r["exit"] == 0 for r in history["runs"])
        else 1
    )


def _witnessed_interval(index, edit):
    """An explicit intervention between dependent events has
    a temporal question of its own. A lone input difference still needs a
    contract to tell whether it matters. This is evidence for one path only.
    """
    if not edit.window or not index.request.intersection(
        _terms(index.call(edit.at) + " " + edit.slot)
    ):
        return False
    if edit.proof:
        return True
    # A trace can establish entry into a particular script. Reading a file
    # from a test runner does not. A call between observations may be pure.
    return bool(
        index.events[edit.at]["read"]
        and not index.events[edit.at]["state"]
        and all(_execution(index, loc) == 2 for loc in (edit.at, edit.donor))
    )


def _priority(index, edit):
    """Evidence predicates only. One kind of evidence cannot buy off another."""
    direct = (
        edit.donor[1] is not None
        and index.calls[edit.donor]["api"] == index.calls[edit.at]["api"]
    )
    context = subject(index, edit.at)
    comparable = (
        direct
        and context is not None
        and form(index, context) == form(index, subject(index, edit.donor))
    )
    return frozenset(
        name
        for name, exists in (
            ("source", bool(edit.proof or index.links(edit))),
            ("role_evidence", any(index.evidence(edit))),
            ("distinction", bool(edit.conditions or edit.kind != "input")),
            ("joint_flow", bool(index.joins_at(edit))),
            ("comparable", comparable),
            ("interval", bool(edit.window)),
            ("witnessed_interval", _witnessed_interval(index, edit)),
            (
                "executed_clients",
                all(_execution(index, at) == 2 for at in (edit.at, edit.donor)),
            ),
        )
        if exists
    )


def _fronts(profiles):
    """Depth in the strict inclusion order. Equal-sized sets never dominate."""
    sizes = defaultdict(set)
    for profile in profiles:
        sizes[len(profile)].add(profile)
    levels = {}
    for n in sorted(sizes, reverse=True):
        levels.update(
            {
                s: 1 + max((depth for t, depth in levels.items() if s < t), default=-1)
                for s in sizes[n]
            }
        )
    return levels


def _question(index, row):
    """A repeated use can offer alternate operands for one experiment."""
    path, joint = row["path"], row["joint"]
    at, span, _, after = joint["change"]
    site = index.calls[at]
    context = subject(index, at)
    receiver = index.fixed_call(context) if context else ()
    read = re.sub(r"(^|, )[\w$]+(?=\.)", r"\1", joint["projection"])
    if path["slot"] == "exit_read":
        read = tuple(sorted(read.split(", ")))
    destination = path["edit"]["destination"]
    option = any(
        k[0] == "field_choice" and k[1] == path["slot"]
        for source in site["providers"]
        for k, _, _ in source["input_relations"]
    )
    ordered = "creation_order" in path["requirements"]
    position = tuple(offset - site["range"][0] for offset in span)
    history = tuple(
        index.fixed_call(p)
        for p in joint["history"]
        if p[0] == at[0] or path["kind"] != "exit"
    )
    return (
        joint["phase"],
        json.dumps(path["requirements"].get("checkpoint"), sort_keys=True),
        index.fixed_call(joint["consumer"]),
        receiver,
        index.reverse.held(at, None),
        after if option or ordered or joint["phase"] == "reentry" else None,
        site["api"],
        path["slot"],
        history,
        read,
        index.call(at),
        position,
        (row["donor"], destination) if destination else None,
    )


def _experiment(row):
    """Identity of an intervention at a particular observation, independent of its author."""
    p = row["path"]
    joint = row["joint"]
    d = p["decision"]
    at, span, before, after = joint["change"]
    consumer = joint["consumer"]
    projection = joint["projection"]
    # A bare return is the same regardless of qualified/local callee spelling.
    api = d["consumer"]
    if p.get("whole_result") or returns(api, projection):
        projection = "$return"
    read = sorted(part.strip() for part in projection.split(", "))
    checkpoint = p["requirements"].get("checkpoint")
    destination = p["edit"]["destination"]
    # A role name describes provenance for a bound operand. For changes to
    # histories and checkpoints it is part of the intervention itself.
    if joint["applied"]:
        axis, after = joint["applied"]
        span = before = (
            None  # The anchored occurrence already specifies the old argument.
        )
    else:
        axis = None if joint["operand"] else p["slot"]
    return json.dumps(
        (
            at,
            span,
            axis,
            before,
            after,
            consumer,
            joint["phase"],
            read,
            checkpoint,
            (row["donor"], destination) if destination else None,
            joint["versions"],
            joint["history"],
        ),
        sort_keys=True,
    )


def _source(row):
    p = row["path"]
    return {
        "generator": row["generator"],
        "host": (row["host"], p["at"]["call"]),
        "donor": row["donor"],
        "call": p["from_use"]["call"],
        "support": [(v["use"], v["call"]) for v in p["support"]],
        "proof": p["source_proof"],
    }


def _merge(groups, row):
    key = _experiment(row)
    if key not in groups:
        groups[key] = row
        return True
    chosen = groups[key]
    _add_sources(chosen, row)
    return False


def _add_sources(chosen, row):
    for source in (_source(row), *row.get("other_sources", ())):
        if source != _source(chosen) and source not in chosen.get("other_sources", ()):
            chosen.setdefault("other_sources", []).append(source)


def _representatives(index, proposals):
    """Rank and coalesce evidence for both program and client proposals."""

    def distinctions(row):
        p = row["path"]
        if p["kind"] != "input":
            return frozenset((p["kind"],))
        return frozenset(c[0] for c in row["joint"]["predicates"])

    fronts = _fronts(frozenset(row["evidence"]) for row in proposals)
    strata = _fronts(distinctions(row) for row in proposals)
    for row in proposals:
        row["front"] = fronts[frozenset(row["evidence"])]
        row["distinction_front"] = strata[distinctions(row)]

    def priority(row):
        path = row["path"]
        at, donor = path["at"], path["from_use"]
        return (
            row["distinction_front"],
            row["front"],
            not bool(path["requirements"]),
            source_position(index, (row["host"], at["call"])),
            source_position(index, (row["donor"], donor["call"])),
            path["slot"],
            row["variant"],
            row["read"],
        )

    experiments = {}
    questions = {}
    for row in sorted(proposals, key=priority):
        _merge(experiments, row)
    for row in experiments.values():
        question = _question(index, row)
        if question not in questions:
            questions[question] = row
            continue
        representative = questions[question]
        after = row["joint"]["change"][-1]
        if after != representative["joint"]["change"][-1]:
            modes = representative["alternatives"]
            if all(item["after"] != after for item in modes):
                modes.append(
                    {
                        "after": after,
                        "source": (row["donor"], row["path"]["from_use"]["call"]),
                    }
                )
        else:
            _add_sources(representative, row)
    return list(questions.values())


def _observed(index, bindings, sources, issues, callback_check):
    """Index proposals by actual consumption. Only concrete read paths can seed an experiment."""
    from .operand_paths import operand_relations

    reverse = index.reverse
    clients = tuple(path for path in index.routes if path.calls[0] in reverse.hosts)

    def evidence():
        # Preparation and publication add implicit observation edges before
        # any projection can consume them. The remaining sources describe
        # operand domains, history constraints and observable checkpoints.
        def facts(function, *args, **options):
            for fact in function(index, *args, **options):
                yield function.__name__, fact

        yield from facts(ordered_inputs, index.sites, sources=sources)
        yield from facts(callback_windows)
        for name, relations in operand_relations(index):
            for fact in relations:
                yield name, fact
        # Exit projections and returned callbacks can be the first known
        # observation of an otherwise ignored value.
        yield from facts(exit_windows)
        yield from facts(value_routes, callback_check=callback_check)
        if not reverse.hosts:
            return
        yield from facts(joint_inputs, bindings)
        yield from facts(
            state_interactions, index.routes, sources=sources, issues=issues
        )
        yield from facts(guard_interactions, clients, sources, issues=issues)
        yield from facts(implicit_observations, clients)
        yield from facts(scoped_inputs, bindings)
        yield from facts(lexical_inputs)
        yield from facts(event_routes, align="order")
        for extract in (
            structural_inputs,
            overlaps,
            shared_inputs,
            first_reads,
            windows,
        ):
            yield from facts(extract)

    return reverse.enumerate(evidence())


def analyze(
    workspace,
    programs,
    sites,
    prior,
    issue,
    sources,
    *,
    issues,
    observed,
    study=None,
    callback_check=None,
):
    sources = tuple(sources)
    index = Uses(
        workspace,
        programs,
        sites,
        prior,
        issue,
        observed,
        syntax_key=syntax_key,
        issues=issues,
    )
    bindings = input_bindings(index, sources)
    candidates = [
        (_priority(index, edit), edit, origin, path)
        for origin, edit, path in _observed(
            index, bindings, sources, issues, callback_check
        )
    ]
    count = len(candidates)
    proposals = [
        _record(
            index,
            edit,
            "program",
            {
                "generator": origin,
                "joint": joint_condition(index, edit, path),
                "evidence": sorted(profile),
                "context": _context(index, edit.at),
                "alternatives": [],
            },
        )
        for profile, edit, origin, path in candidates
    ]
    mechanical = _representatives(index, proposals)
    has_client = any(
        label.startswith("U") and p["kind"] in HOSTS for label, p in index.uses.items()
    )
    if study is not None:
        study.update(
            raw=count,
            origins=[name for _, _, name, _ in candidates],
            bindings=len(bindings),
            program=mechanical,
            needs_contract=has_client,
        )
    return index, bindings, mechanical, has_client


def select(
    workspace,
    programs,
    sites,
    prior,
    issue,
    sources,
    *,
    issues,
    observed,
    study=None,
    callback_check=None,
    ask=None,
    prepare=None,
):
    """Use at most one completion request for uncovered observations."""
    if ask is not None and prepare is not None:
        raise ValueError("A request can be frozen or answered, not both")
    sources = tuple(sources)
    index, _, mechanical, has_client = analyze(
        workspace,
        programs,
        sites,
        prior,
        issue,
        sources,
        issues=issues,
        observed=observed,
        study=study,
        callback_check=callback_check,
    )
    first = _portfolio(mechanical)
    ranked = preserve_activation(first, programs, index)
    if not has_client or (ask is None and prepare is None):
        return ranked
    # A second setting of the same behavior is provisional. Preserve the
    # first executable witness for each distinct input, effect and phase.
    locked, repeats = _partition(ranked)
    if study is not None:
        study["provisional"] = repeats
    if len(locked) == 10:
        return ranked
    extra = _bind_open_path(index, issue, sources, issues, ask, locked, prepare=prepare)
    if not extra:
        return ranked
    # Invalid attempts cost one rank. Valid proposals must compete for the
    # remaining positions under the same effect and input rotation as edits.
    pool = {
        _experiment(row): {
            **row,
            "alternatives": list(row["alternatives"]),
            **(
                {"other_sources": list(row["other_sources"])}
                if "other_sources" in row
                else {}
            ),
        }
        for row in mechanical
    }
    invalid = []
    for row in extra:
        if "invalid" in row:
            invalid.append(row)
        elif not _merge(pool, row):
            invalid.append({"invalid": "duplicate intervention"})
    required = {_experiment(row) for row in locked}
    # Locked choices already shown to the model own their mode. Only
    # unprotected comparisons participate in representative replacement.
    fixed = {_question(index, row): row for key, row in pool.items() if key in required}
    for row in extra:
        if "invalid" not in row:
            row["alternatives"] = []
    representatives = _representatives(index, list(pool.values()))
    merged = [fixed.get(_question(index, row), row) for row in representatives]
    selected = _portfolio(merged, limit=10 - len(invalid), protected=required)
    final = preserve_activation(selected, programs, index) + invalid
    return [dict(row, rank=i) for i, row in enumerate(final, 1)]


def _read_set(text):
    """A path to a member also visits its parent; keep unrelated projections incomparable."""
    result = set()
    for projection in text.split(", "):
        parts = projection.split(".")
        if len(parts) > 1 and all(p.isidentifier() for p in parts):
            result.update(tuple(parts[1 : i + 1]) for i in range(1, len(parts)))
        else:
            result.add((projection,))
    return frozenset(result)


def _effect(row):
    d = row["path"]["decision"]
    if d is None:
        return row["host"], row["donor"], row["read"]
    return d["consumer"], d["exit"]


def _partition(ranked):
    """Retain one witness per role and protect explicit schedules and exits."""
    locked, repeats = [], []
    seen, changes = set(), set()
    for row in ranked:
        path = row["path"]
        d = path["decision"]
        role = (
            _effect(row),
            path["kind"],
            path["slot"],
            d["setup"],
            row["context"],
            path["conditions"],
            json.dumps(path["requirements"].get("checkpoint"), sort_keys=True),
        )
        question = role, _read_set(d["observer"])
        change = role, path["edit"]["before"], path["edit"]["after"]
        # A repeated literal substitution need not lock another slot solely
        # because a different member was printed. Preserve proof obligations.
        repeated = question in seen or change in changes
        # A movable literal with no condition or continuation is a lead.
        # It can use idle capacity, but cannot veto contract interpretation.
        unbound = path["kind"] == "input" and not (
            path["conditions"]
            or path["window"]
            or path["source_proof"]
            or path["requirements"]
        )
        # A witnessed change with a checkable activation still deserves a
        # trial when the link to its public effect remains a hypothesis.
        speculative_role = "hypothesis" in row and not (
            path["conditions"] and path["requirements"]
        )
        if (
            unbound
            or speculative_role
            or (repeated and not (path["source_proof"] or path["requirements"]))
        ):
            repeats.append(row["rank"])
        else:
            locked.append(row)
            seen.add(question)
            changes.add(change)
    return locked, repeats


def _portfolio(rows, *, limit=10, protected=()):
    """Distribute visits over effects, then inputs. Within the same input and
    evidence frontier prefer a strict superset of publicly observable paths.
    """
    candidates = []
    buckets = defaultdict(lambda: defaultdict(list))
    for i, row in enumerate(rows):
        d = row["path"]["decision"]
        endpoint = _effect(row)
        slot = row["path"]["kind"], row["path"]["slot"]
        reads = _read_set(d["observer"] if d else row["read"])
        buckets[endpoint][slot].append((i, row, reads))
    for coordinates in buckets.values():
        group = []
        for entries in coordinates.values():
            layers = _fronts(reads for _, _, reads in entries)
            # Within one port, visit different guards, object versions
            # and receiver setups before spending another slot on a mode.
            entries.sort(
                key=lambda item: (
                    item[1].get("distinction_front", 0),
                    item[1].get("front", 0),
                    layers[item[2]],
                    item[0],
                )
            )
            visits = defaultdict(int)
            ordered = []
            for i, row, reads in entries:
                d = row["path"]["decision"]
                ctx = json.dumps((d["setup"], row.get("context"))) if d else ""
                ordered.append((visits[ctx], i, row, reads))
                visits[ctx] += 1
            ordered.sort(key=lambda entry: entry[0])
            for turn, (_, i, row, _) in enumerate(ordered):
                group.append((turn, i, row))
        for visit, (_, i, row) in enumerate(sorted(group)):
            candidates.append(((visit, i), row))
    ranked = sorted(candidates, key=lambda item: item[0])
    if protected:
        # Reserve enough room for every supported, distinct problem.
        spare = limit - len(protected)
        keep = []
        for item in ranked:
            if _experiment(item[1]) in protected:
                keep.append(item)
            elif spare:
                keep.append(item)
                spare -= 1
        ranked = keep
    return [dict(row, rank=i) for i, (_, row) in enumerate(ranked[:limit], 1)]


def _bind_open_path(index, issue, sources, issues, ask, locked, *, prepare):
    """Ask once. Use an exact role binding where the whole schedule is proved."""
    from . import open_paths
    from .field_lifetimes import lifetime_paths
    from .reentry_contrast import reentry_case, reentry_request, resolve_reentry

    paths, problems = lifetime_paths(index.uses.values(), sources)
    issues.extend(problems)
    if paths:
        case = reentry_case(index, issue, paths)
        if case is not None and (request := reentry_request(case, paths)):
            if prepare is not None:
                prepare(request["system"], request["text"])
                return []
            answer = ask(request["system"], request["text"])
            row = resolve_reentry(case, request, answer)
            if "invalid" not in row:
                row["generator"] = "reentry"
                row["evidence"] = ["distinction", "interval"]
                # Activation is installed once on the final selection.
                if case["context"]:
                    row["keep"] = row["keep"].removeprefix(case["context"] + "\n")
                path = row["path"]
                at = row["host"], path["at"]["call"]
                end = tuple(path["decision"]["consumed_at"])
                edit = Contrast(
                    at,
                    (row["donor"], path["from_use"]["call"]),
                    path["slot"],
                    row["keep"],
                    row["control"],
                    row["variant"],
                    row["read"],
                    kind="reentry",
                    window=(at, end),
                    consumer=end,
                    conditions=path["conditions"],
                    delta=Edit(
                        "pending",
                        path["decision"]["input"],
                        path["decision"]["observer"],
                        path["edit"]["span"],
                    ),
                )
                row["joint"] = joint_condition(index, edit, None)
            return [row]
    if not (
        index.differences
        or index.relations
        or sources
        or any(
            len(
                {
                    at[0]
                    for at in calls
                    if index.events[at]["read"] and index.calls[at]["inputs"]
                }
            )
            > 1
            for calls in index.by_api.values()
        )
    ):
        return []
    routes = {}
    material = open_paths.request(index, issue, locked, routes=routes)
    if not material:
        return []
    text, anchors = material
    if prepare is not None:
        prepare(open_paths.CONTRACT, text)
        return []
    answer = ask(open_paths.CONTRACT, text)
    if not isinstance(answer, dict) or not isinstance(answer.get("selected"), list):
        return [{"invalid": "no binding list"}]
    bound = []
    for row in answer["selected"][: 10 - len(locked)]:
        result = open_paths.resolve(index, anchors, row, routes=routes)
        if isinstance(result, str):
            bound.append({"invalid": result})
            continue
        edit, info = result
        # An unprinted connection is an explicit hypothesis. Do not give it
        # provenance from an unrelated path through the same target.
        path = edit.observation
        bound.append(
            _record(
                index,
                edit,
                "bound_contract",
                {
                    **info,
                    "generator": "contract",
                    "joint": joint_condition(index, edit, path),
                    "context": _context(index, edit.at),
                    "evidence": sorted(_priority(index, edit)),
                },
            )
        )
    return bound
