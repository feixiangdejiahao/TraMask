"""Infer a possible representation change from finite recursive examples.

The caller groups closed literal arguments by producer and reader. A pointer
identifies a definition. Repetition of an input projection is evidence for a
recurrence, not proof of the meaning or legality of an alternative.
"""

import re
from copy import deepcopy


def _walk(value, path=()):
    yield path, value
    if isinstance(value, (dict, list)):
        for key, child in (
            value.items() if isinstance(value, dict) else enumerate(value)
        ):
            yield from _walk(child, (*path, key))


def _references(value):
    for path, item in _walk(value):
        if path and isinstance(item, str) and item.startswith("#/"):
            yield path, item


def _definition(document, pointer):
    """Resolve plain local pointer fragments into object definitions."""
    if "%" in pointer or re.search(r"~(?![01])", pointer):
        return
    path = []
    node = document
    for token in pointer[2:].split("/"):
        key = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, dict) or key not in node:
            return
        node = node[key]
        path.append(key)
    if isinstance(node, dict):
        return tuple(path), node


def _routes(value, labels, path=()):
    """Only use fields shared by a sample and the path to the back edge."""
    if path and not isinstance(value, list):
        yield path
    if isinstance(value, list):
        for item in value:
            yield from _routes(item, labels, (*path, None))
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in labels:
                yield from _routes(v, labels[labels.index(k) + 1 :], (*path, k))


def _step(value, route, path=()):
    if not route:
        yield path, value
    elif route[0] is None and isinstance(value, list):
        for i, v in enumerate(value):
            yield from _step(v, route[1:], (*path, i))
    elif isinstance(value, dict) and route[0] in value:
        key = route[0]
        yield from _step(value[key], route[1:], (*path, key))


def _samples(reads, route, branching):
    # Follow one fixed projection repeatedly. Preserve exact argument indices
    # so a terminal occurring only inside a nested input stays locatable.
    stopped = [i for i, x in enumerate(reads) if not list(_step(x, route))]
    if not stopped:
        return
    for i, root in enumerate(reads):
        layer = list(_step(root, route))
        depth = 1
        while layer:
            for path, value in layer:
                if not branching and isinstance(value, dict):
                    return {"read": i, "path": path, "stop": stopped[0]}
                if branching and not isinstance(value, (dict, list)):
                    direct = next(
                        (
                            j
                            for j in stopped
                            if type(reads[j]) is type(value) and reads[j] == value
                        ),
                        None,
                    )
                    if direct is not None or depth > 1:
                        return {
                            "read": i,
                            "path": path,
                            "stop": direct,
                            "terminal": value,
                        }
            layer = [
                child for parent, data in layer for child in _step(data, route, parent)
            ]
            depth += 1


def _separate_arms(reads, kinds, route, choice, root):
    """Both arms can be sampled separately, with explicit syntax tags.

    In the absence of a terminal on the loop, require a direct alignment of
    both argument syntaxes with a common discriminant and an isolated edge.
    """
    arms = choice["wrapper"][choice["key"]]
    active, other = arms[choice["arm"]], arms[1 - choice["arm"]]
    for tag in choice["tags"]:
        if set(active) != {tag, root} or set(other) != {tag}:
            continue
        for i, value in enumerate(reads):
            if active[tag] != kinds[i] or not any(
                isinstance(x, dict) for _, x in _step(value, route)
            ):
                continue
            for j, kind in enumerate(kinds):
                if other[tag] == kind and not isinstance(reads[j], (dict, list)):
                    return {"read": j, "path": (), "stop": j, "terminal": reads[j]}


def infer(document, reads, *, kinds=None):
    """Find one unambiguous local loop and its observed finite projection."""
    entries = [(p[0], s) for p, s in _references(document) if len(p) == 1]
    if len(entries) != 1:
        return
    field, pointer = entries[0]
    target = _definition(document, pointer)
    if not target:
        return
    prefix, body = target
    refs = list(_references(body))
    if len(refs) != 1:
        return
    path, link = refs[0]
    if link != pointer or path[-1] != field or len(path) < 2:
        return
    tail = path[:-1]
    choice = None
    if any(isinstance(k, int) for k in tail):
        # A closed, discriminated pair gives a unique other branch. A list
        # can also denote a sequence, so this is only a structural hypothesis.
        if len(body) != 1 or len(tail) < 3 or not isinstance(tail[1], int):
            return
        options = body[tail[0]]
        if len(options) != 2 or not all(isinstance(x, dict) for x in options):
            return
        tags = sorted(
            k
            for k in options[0].keys() & options[1].keys()
            if all(not isinstance(x[k], (dict, list)) for x in options)
            and options[0][k] != options[1][k]
        )
        if not tags:
            return
        choice = {"wrapper": body, "key": tail[0], "arm": tail[1], "tags": tags}
        tail = tail[2:]
    routes = dict.fromkeys(
        r for value in reads if isinstance(value, dict) for r in _routes(value, tail)
    )
    matches = []
    for r in routes:
        sample = _samples(reads, r, choice is not None)
        if not sample and kinds and choice:
            sample = _separate_arms(reads, kinds, r, choice, tail[0])
        if sample:
            matches.append((r, sample))
    if len(matches) == 1:
        route, sample = matches[0]
        return {
            "field": field,
            "site": (*prefix, *path[:-1]),
            "route": route,
            "choice": choice,
            "sample": sample,
        }


def transplant(document, host, donor):
    """Rebind the recursive arm to the host, retaining its local annotations."""
    choice = donor["choice"]
    if host["choice"] or not choice or host["field"] != donor["field"]:
        return
    original = document
    for key in host["site"]:
        original = original[key]
    replacement = deepcopy(choice["wrapper"])
    replacement[choice["key"]][choice["arm"]] = deepcopy(original)
    return {
        "site": host["site"],
        "before": original,
        "after": replacement,
        "input": host["sample"],
        "from_input": donor["sample"],
    }
