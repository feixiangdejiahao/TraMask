"""Compare an observation and its preceding actions as one local value graph."""

from functools import cache

from .anchors import STRINGS
from .event_flow import _block


def _shape(node, inputs):
    """Only a proved input edge can replace a name in the syntax tree."""
    if edge := inputs.get((node.start_byte, node.end_byte)):
        return edge
    # In Python, a string_content node can expose only its escapes as
    # children. Preserve the entire literal, including intervening bytes.
    if node.type in STRINGS or not node.children:
        return node.type, node.text
    return node.type, tuple(
        _shape(c, inputs) for c in node.children if c.type != "comment"
    )


def syntax_key(node):
    """Within one use, preserve identifiers, operator tokens and literal text."""
    return _shape(node, {})


def _graph(index, roots, api):
    """Number call results by first use, retaining repeated edges to one result."""
    order = list(roots)
    numbers = {at: i for i, at in enumerate(order)}
    graph = []
    for at in order:
        label = at[0]
        site = index.calls[at]
        node = index.roots[label].named_descendant_for_byte_range(*site["range"])
        direct = index.events[at]["direct"]
        inputs = {}
        for operand in site["inputs"]:
            slot = operand["slot"]
            if slot not in direct:
                continue
            source = label, direct[slot]
            if source not in numbers:
                numbers[source] = len(order)
                order.append(source)
            inline = operand["range"] == index.calls[source]["range"]
            inputs[tuple(operand["range"])] = (slot, numbers[source], inline)
        # A locally produced callable takes its identity from its factory.
        identity = None if "callable" in direct else api(index, at)
        graph.append((identity, _shape(node, inputs)))
    return graph, order


def _preceding(index, peer):
    """Standalone method actions in the donor's straight-line block."""
    root = index.roots[peer[0]]
    read = root.named_descendant_for_byte_range(*index.calls[peer]["range"])
    block = _block(read)
    if not block:
        return
    for at in index.by_label[peer[0]]:
        if index.events[at]["receiver"] is None:
            continue
        start, end = index.calls[at]["range"]
        if start < block.start_byte or end > read.start_byte:
            continue
        call = root.named_descendant_for_byte_range(start, end)
        if call.parent.type == "expression_statement" and _block(call) == block:
            yield at


def alignment(index, api, mode):
    """Build each read graph once per requested interval length."""
    if mode not in {"order", "interval"}:
        raise ValueError(mode)

    @cache
    def graph(at, count):
        event = index.events[at]
        actions = []
        if count:
            if event["previous"] is not None:
                actions = [(at[0], i) for i in event["state"]]
            else:
                actions = list(_preceding(index, at))[-count:]
            if len(actions) != count:
                return None, ()
        return _graph(index, [at, *actions], api)

    def compare(last, peer, *, interval=False):
        count = (
            len(index.events[last]["state"]) if interval or mode == "interval" else 0
        )
        left, host = graph(last, count)
        right, donor = graph(peer, count)
        return dict(zip(host, donor, strict=True)) if left == right else {}

    return compare
