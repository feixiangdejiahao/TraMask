"""Connect observed field, schema, callback and order evidence to material ports."""

from collections import defaultdict

from ..program_ranking import WORDS
from . import (
    client_observer_handoff,
    context_order,
    field_alias_uses,
    registry_callback,
    schema_scalar_handoff,
    wire_schema_handoff,
)
from .field_alias_class_config import class_config_links


def connected_facts(programs, pairs, sources, submitted, issue, semantic):
    """Read the source links once for the qualified pair domain shared by all views."""
    issue_names = frozenset(WORDS.findall(issue))
    orders = context_order.order_links(programs, pairs, sources, submitted)
    wire_profile = {}
    return {
        "fields": class_config_links(programs, pairs),
        "schemas": semantic.schema_links(programs, pairs, sources, submitted),
        "callbacks": registry_callback.callback_links(programs, pairs, sources, submitted),
        "orders": {
            index: matched
            for index, links in orders.items()
            if (matched := [row for row in links if row["host"]["field"] in issue_names])
        },
        "wires": wire_schema_handoff.wire_links(programs, pairs, sources, submitted, wire_profile),
        "wire_profile": wire_profile,
        "clients": client_observer_handoff.link(programs, pairs, sources, submitted),
    }


def connected_relations(programs, pairs, projection, facts):
    """Attach the confirmed source relations at exact operation roots for this view."""
    fields = field_alias_uses.ranking_relations(
        programs, pairs, projection, facts["fields"], port="observed_output"
    )
    callbacks, _ = registry_callback.ranking_relations(programs, projection, facts["callbacks"])
    groups = (
        fields,
        schema_scalar_handoff.ranking_relations(programs, pairs, projection, facts["schemas"]),
        callbacks,
        context_order.ranking_relations(programs, pairs, projection, facts["orders"]),
        wire_schema_handoff.ranking_relations(programs, projection, facts["wires"]),
        client_observer_handoff.ranking_relations(programs, projection, facts["clients"]),
    )
    by_pair = defaultdict(list)
    for group in groups:
        for index, rows in group.items():
            by_pair[index].extend(rows)
    return dict(by_pair)
