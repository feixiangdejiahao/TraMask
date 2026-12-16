"""Resolve previously frozen answers against the current program analysis.

Only the old transcript has free quotations and G-number proposals. Ranking
of the actual candidate rows is delegated to the current selector.
"""

from eviweave.activation import preserve_activation
from eviweave.behavior_paths import Contrast, Edit
from eviweave.observation_gaps import HOSTS
from eviweave.path_selection import _portfolio, _record, analyze
from experiments.behavioral_masking.ecgc_20261215.transcript import bind


def select(
    workspace,
    programs,
    sites,
    prior,
    issue,
    sources,
    propose,
    *,
    issues,
    observed,
    study=None,
    review=None,
):
    index, bindings, mechanical, has_client = analyze(
        workspace,
        programs,
        sites,
        prior,
        issue,
        sources,
        issues=issues,
        observed=observed,
        study=study,
    )
    if review is not None and has_client:
        if propose:
            raise ValueError("Use either live selection or frozen proposals")
        offers = preserve_activation(_portfolio(mechanical), programs, index)
        reply = review(index, bindings, offers)
        return _reviewed(workspace, index, offers, reply)
    draft = propose() if propose and has_client else []
    ideas = []
    fixed = {}
    for row in draft:
        if "invalid" in row:
            fixed[row["rank"]] = row
        elif index.uses[row["host"]]["kind"] not in HOSTS:
            fixed[row["rank"]] = {
                "rank": row["rank"],
                "invalid": "host is not a validation use",
            }
        else:
            edit, info = _hypothesis(index, row)
            ideas.append(_record(index, edit, "semantic", info))

    ranked = _portfolio([*mechanical, *ideas])
    it = iter(ranked)
    rows = [
        fixed[k] if k in fixed else dict(next(it), rank=k)
        for k in range(1, min(10, len(ranked) + len(fixed)) + 1)
    ]
    return preserve_activation(rows, programs, index)


def _locate(index, label, quote):
    """Bind an exact quoted range, then its narrowest enclosing call and input.

    A quote can identify a declaration rather than a call. Neither a
    spelling match on an API nor a repeated expression binds an instance.
    """
    raw = index.uses[label]["text"].encode()
    text = quote.strip().encode()
    start = raw.find(text)
    if not text or start == -1 or raw.find(text, start + 1) >= 0:
        return (label, None), None, None
    span = start, start + len(text)

    def covers(pair):
        return pair[0] <= start and span[1] <= pair[1]

    calls = [
        (hi - lo, at)
        for at in index.by_label[label]
        for lo, hi in [index.calls[at]["range"]]
        if covers((lo, hi))
    ]
    if not calls:
        # The quoted source can include the whole assignment or await.
        # Only bind a unique call completely inside a complete statement.
        contained = [
            at
            for at in index.by_label[label]
            for lo, hi in [index.calls[at]["range"]]
            if start <= lo and hi <= span[1]
        ]
        if len(contained) == 1:
            node = index.roots[label].named_descendant_for_byte_range(*span)
            if (
                node.type
                in {
                    "await",
                    "await_expression",
                    "assignment",
                    "variable_declarator",
                    "lexical_declaration",
                    "variable_declaration",
                    "expression_statement",
                }
                and node.start_byte == start
                and node.text.removesuffix(b";") == text.removesuffix(b";")
            ):
                return contained[0], "invocation", span
        return (label, None), None, span
    at = min(calls)[1]
    args = [a["slot"] for a in index.calls[at]["inputs"] if covers(a["range"])]
    return at, (args[0] if len(args) == 1 else "invocation"), span


def _hypothesis(index, row):
    host, donor = row["host"], row["donor"]
    at, slot, target = _locate(index, host, row.get("target", ""))
    other, _, source = _locate(index, donor, row.get("source", ""))
    # Do not reinterpret a prose mention of a configuration option as a
    # request to drop it. A declaration demonstrates availability, not intent.
    delta = Edit(row["control"], row["variant"], row["read"], target)
    return Contrast(
        at,
        other,
        slot or "unresolved",
        row["keep"],
        row["control"],
        row["variant"],
        row["read"],
        delta=delta,
    ), {
        "citations": {"target": target, "source": source},
        "decision": row.get("decision"),
    }


def _reviewed(workspace, index, offers, reply):
    """Resolve selections against this request. An invalid rank stays spent."""

    supplied = {f"G{i}": r for i, r in enumerate(offers, 1)}
    rows = reply["selected"][:10]
    # Parse free edits with the same boundary as other model proposals.
    bound = iter(
        bind(
            workspace,
            {
                "selected": [
                    r for r in rows if not isinstance(r, dict) or "choose" not in r
                ]
            },
        )
    )
    selected = []
    seen = set()

    def invalid(rank, reason):
        return {"rank": rank, "invalid": reason}

    for rank, item in enumerate(rows, 1):
        if isinstance(item, dict) and "choose" in item:
            name = item["choose"]
            if (
                not isinstance(name, str)
                or name not in supplied
                or set(item) != {"choose"}
            ):
                row = invalid(rank, "unknown or modified program choice")
            else:
                row = dict(supplied[name], rank=rank, candidate=name)
        else:
            proposal = next(bound)
            if "invalid" in proposal:
                row = invalid(rank, proposal["invalid"])
            elif index.uses[proposal["host"]]["kind"] not in HOSTS:
                row = invalid(rank, "host is not a validation use")
            else:
                edit, info = _hypothesis(index, proposal)
                if edit.at[1] is None or info["citations"]["source"] is None:
                    row = invalid(rank, "ambiguous or missing call or source citation")
                else:
                    row = dict(_record(index, edit, "semantic", info), rank=rank)
        if "invalid" not in row:
            key = tuple(
                row[k].strip()
                for k in ("host", "donor", "keep", "control", "variant", "read")
            )
            if key in seen:
                row = invalid(rank, "duplicate instruction")
            seen.add(key)
        selected.append(row)
    custom = iter(
        preserve_activation(
            [r for r in selected if "candidate" not in r], index.programs, index
        )
    )
    return [r if "candidate" in r else next(custom) for r in selected]
