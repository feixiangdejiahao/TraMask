"""Diagnostic only. Change the closed record supplied to a producer, holding its next use fixed."""

from collections import defaultdict, Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import sys

from eviweave.artifacts import read_json, write_json
from eviweave.joint_inputs import _inputs, _children
from eviweave.path_selection import Uses, syntax_key, HOSTS
from experiments.behavioral_masking.construct_format_20261215.report import save
from experiments.behavioral_masking.ecgc_joint_20261216.materials import inputs, PANEL


def one(key):
    args, _, obs = inputs(key, True)
    index = Uses(*args[:5], obs, syntax_key=syntax_key)
    groups = defaultdict(list)
    mapping = defaultdict(list)
    for at, call in index.calls.items():
        for port, shape, span, node in _inputs(index, at):
            if shape[0] not in ("object", "dictionary"):
                continue
            others = tuple(
                (slot, val)
                for slot, val in index.operands(at).items()
                if slot.startswith("arg") and slot != port.split(".")[0]
            )
            fields = {k: v.text for k, v in _children(node).items()}
            mapping[at].append(fields)
            groups[call["api"], port, others, shape[0]].append(
                (at, fields, node.text.decode())
            )
    by_call = defaultdict(list)
    for (_, slot, _, _), items in groups.items():
        for at, before, source in items:
            for donor, after, value in items:
                if before.keys() < after.keys() and all(
                    after[k] == v for k, v in before.items()
                ):
                    by_call[at].append(
                        (
                            slot,
                            source,
                            donor,
                            value,
                            {k: after[k] for k in after.keys() - before.keys()},
                        )
                    )
    proposals = {}
    for path in index.routes:
        if len(path.calls) < 2 or path.kinds[-1] != "direct":
            continue
        at, end = path.calls[-2:]
        label = at[0]
        if not label.startswith("U") or index.uses[label]["kind"] not in HOSTS:
            continue
        for slot, before, donor, after, added in by_call[at]:
            key_id = (at, end, slot, after)
            if key_id not in proposals:
                proposals[key_id] = dict(
                    key=key,
                    host=label,
                    producer=index.call(at),
                    port=slot,
                    before=before,
                    after=after,
                    consumer=index.call(end),
                    touched=sorted(
                        {
                            k.decode()
                            for fixed in mapping[end]
                            for k in added.keys() & fixed.keys()
                            if fixed[k] != added[k]
                        }
                    ),
                    read=[],
                    donors=[],
                    cross_fragment=False,
                )
            v = proposals[key_id]
            v["cross_fragment"] |= label != donor[0]
            peer = "%s.%d" % (donor[0], donor[1] + 1)
            if peer not in v["donors"]:
                v["donors"].append(peer)
            read = index.text(end[0], path.read)
            if read not in v["read"]:
                v["read"].append(read)
    return list(proposals.values())


if __name__ == "__main__":
    dest = Path(sys.argv[1])
    dest.mkdir()
    keys = [k for k, v in read_json(PANEL / "summary.json").items() if v["external"]]
    with ProcessPoolExecutor(5) as pool:
        rows = [r for batch in pool.map(one, keys) for r in batch]
    summary = {
        mode: Counter(v["key"] for v in rows if mode == "all" or v["cross_fragment"])
        for mode in ("all", "cross")
    }
    save(dest / "proposals.tsv", rows)
    save(dest / "joint.tsv", [r for r in rows if r["touched"]])
    write_json(dest / "summary.json", dict(deliveries=len(keys), **summary))
    print(len(rows), summary)
