"""Retrieve complementary evidence for one local read at a time.

A role is a search cue, not an execution fact. In particular, two calls to
the same API need not be substitutable or operate on the same subject.
"""

from collections import defaultdict
from dataclasses import dataclass

from .observation_gaps import HOSTS
from .program_ranking import WORDS, _terms


@dataclass(frozen=True)
class Reading:
    calls: tuple
    span: tuple | None


class Roles:
    """Use only addressable occurrences, both before and after projection."""

    def __init__(self, index, anchors):
        self.index = index
        self.ids = {}
        self.sources = defaultdict(dict)
        self.operands = {}
        self.peers = defaultdict(list)
        source_bytes = {}
        for key, anchor in anchors.items():
            label, j = at = anchor.at
            if j is None:
                if label not in source_bytes:
                    source_bytes[label] = index.uses[label]["text"].encode()
                line = source_bytes[label][slice(*anchor.span)].decode()
                for word in WORDS.findall(line):
                    self.sources[word].setdefault(label, key)
                continue
            self.ids[at] = key
            self.peers[index.calls[at]["api"]].append(at)
            self.operands[at] = index.operands(at)

        self.pairs = defaultdict(set)
        for relations in (index.relations, index.differences):
            for (a, b), facts in relations.items():
                for _, api, _ in facts:
                    self.pairs[a, api].add(b)
                    self.pairs[b, api].add(a)

        # Keep the input branches converging on the same occurrence together.
        grouped = defaultdict(dict)
        labels = dict.fromkeys(p[0] for p in self.ids)
        for path in index.routes:
            schedule = index.schedule(path)
            if all(at in self.ids for at in schedule):
                grouped[path.calls[-1], path.read].update(dict.fromkeys(schedule))
        readings = defaultdict(list)
        for (last, read), calls in grouped.items():
            del calls[last]
            readings[last[0]].append(Reading((*calls, last), read))
        public = {api: _terms(api) & index.request for api in self.peers}

        def order(r):
            terms = set().union(*(public[index.calls[p]["api"]] for p in r.calls))
            return (
                len(terms),
                any(p in index.dependencies or p in index.joins for p in r.calls),
                r.span is not None,
                len(r.calls) > 1,
            )

        self.focus = {}
        self.hosts = []
        for label in labels:
            choices = readings[label] + [
                Reading((at,), None)
                for at in index.by_label.get(label, ())
                if at in self.ids
            ]
            self.focus[label] = max(choices, key=order)
            if label.startswith("U") and index.uses[label]["kind"] in HOSTS:
                self.hosts.append(label)

    def offers(self, label):
        """Index donors by the role they could supply along this very path."""
        index = self.index
        calls = self.focus[label].calls
        apis = {index.calls[p]["api"] for p in calls}
        offered = defaultdict(dict)
        for at in calls:
            api = index.calls[at]["api"]
            for _, _, other in index.dependencies.get(at, ()):
                if other[0] != label and other in self.ids:
                    offered[other[0]].setdefault("dependency", self.ids[other])
            for _, donors in index.joins.get(at, ()):
                for other in sorted(donors):
                    if other in self.ids:
                        offered[other[0]].setdefault("flow", self.ids[other])
            for other in self.peers[api]:
                name, _ = other
                if name == label:
                    continue
                peer = self.ids[other]
                roles = offered[name]
                if name in self.pairs[label, api]:
                    roles.setdefault("pair", peer)
                roles.setdefault("example", peer)
                before, after = self.operands[at], self.operands[other]
                for slot in before.keys() | after.keys():
                    if slot.startswith("arg") and before.get(slot) != after.get(slot):
                        roles.setdefault("input", peer)
                event = index.events[other]
                for edge in event["consumers"]:
                    op = (name, edge["call"])
                    if op not in self.ids or index.calls[op]["api"] in apis:
                        continue
                    if edge["slot"] == "receiver" and edge["kind"] == "direct":
                        roles.setdefault("action", self.ids[op])
                    else:
                        roles.setdefault("read", self.ids[op])
                for j in event["state"]:
                    if (name, j) in self.ids:
                        roles.setdefault("action", self.ids[name, j])
                if any((name, tuple(r)) not in index.location for r in event["reads"]):
                    roles.setdefault("read", peer)
            for word in WORDS.findall(index.call(at)):
                if not _terms(word):
                    continue
                for name, key in self.sources.get(word, {}).items():
                    offered[name].setdefault("source", key)
        return offered

    def describe(self, label):
        reading = self.focus[label]
        found = {}
        for roles in self.offers(label).values():
            for kind, key in roles.items():
                found.setdefault(kind, key)
        end = self.ids[reading.calls[-1]]
        parts = [f"{end} read" if reading.span else f"{end} read unresolved"]
        if found:
            if len(found) > 1:
                found.pop("example", None)
            parts.append("possible " + " ".join(f"{k}={v}" for k, v in found.items()))
        missing = [k for k in ("input", "action", "read") if k not in found]
        if missing:
            parts.append("alternatives unlinked here for " + ", ".join(missing))
        return " | ".join(parts)
