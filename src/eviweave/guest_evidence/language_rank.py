import re
from collections import Counter

from .language import payload_evidence


def rank(raw, issue, regs, eligible, pool):
    producer = []
    consumer = []
    kinds = Counter()
    words = set(re.findall(r"[A-Za-z_]\w*", issue.lower()))
    for r in raw:
        pp, cc, pub = payload_evidence(r["payload"], issue, regs)
        if pp and r["program"] in eligible:
            for kw, var in sorted(set(pp)):
                producer.append((r, kw, var, pub))
        for name, arg in sorted(set(cc)):
            kinds[name] += 1
            consumer.append((r, name, arg))
    # Prefer an explicitly public registered name/result, then an issue-named
    # producer call in the bound scope. Resolve ties by compact, complete examples.
    best = {}
    for pr, kw, var, pub in producer:
        for co, name, arg in consumer:
            if (
                pr["port"] != co["port"]
                or pr["program"] == co["program"]
                or name
                in {x for x, _ in payload_evidence(pr["payload"], issue, regs)[1]}
            ):
                continue
            if (
                pool[pr["program"]]["path"] == pool[co["program"]]["path"]
                and pool[pr["program"]]["name"] == pool[co["program"]]["name"]
            ):
                continue
            rank = (
                int(name in words),
                int(bool(set(name.split("_")) & words)),
                int(regs[name]["result"] in words),
                pub,
                -len(pr["payload"]),
                -len(co["payload"]),
            )
            owner = (
                pool[pr["program"]]["path"],
                pool[pr["program"]]["name"],
                pool[co["program"]]["path"],
                pool[co["program"]]["name"],
                name,
            )
            item = (rank, pr["program"], co["program"], pr, co, kw, var, name, arg)
            if owner not in best or item[:3] > best[owner][:3]:
                best[owner] = item
    chosen = []
    used_consumers = set()
    used_b = set()
    for _, aid, bid, pr, co, kw, var, name, arg in sorted(
        best.values(), key=lambda x: (x[0], x[1], x[2], x[7], x[8]), reverse=True
    ):
        # One exemplar per actual guest consumer and donor natural test; keep diversity.
        if name in used_consumers or bid in used_b:
            continue
        used_consumers.add(name)
        used_b.add(bid)
        chosen.append(
            {
                "A": aid,
                "B": bid,
                "producer": pr,
                "binder": [kw, var],
                "consumer": co,
                "unary": [name, arg],
                "registration": regs[name],
            }
        )
        if len(chosen) == 3:
            break
    bindings = [
        {
            "A": r["program"],
            "source": r["source"],
            "range": r["range"],
            "port": r["port"],
            "payload": r["payload"],
            "binder": kw,
            "value": var,
            "input_kind": r["kind"],
        }
        for r, kw, var, _ in producer
    ]
    pairs = [
        {"A": item[1], "B": item[2], "consumer": owner[4]}
        for owner, item in sorted(best.items())
    ]
    return chosen, bindings, pairs
