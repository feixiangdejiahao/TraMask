from .language import payload_evidence


def producer_score(producer, consumer, binder, unary, public_calls):
    """Prefer calls named in the issue at the producer, then compact evidence at both ends."""
    return public_calls, -len(producer["payload"]), -len(consumer["payload"])


def rank(raw, issue, regs, eligible, pool, *, score=producer_score):
    producer = []
    consumer = []
    for r in raw:
        pp, cc, pub = payload_evidence(r["payload"], issue, regs)
        if pp and r["program"] in eligible:
            own_consumers = {name for name, _ in cc}
            for kw, var in sorted(set(pp)):
                producer.append((r, kw, var, pub, own_consumers))
        for name, arg in sorted(set(cc)):
            consumer.append((r, name, arg))
    best = {}
    for pr, kw, var, pub, own_consumers in producer:
        for co, name, arg in consumer:
            if (
                pr["port"] != co["port"]
                or pr["program"] == co["program"]
                or name in own_consumers
            ):
                continue
            if (
                pool[pr["program"]]["path"] == pool[co["program"]]["path"]
                and pool[pr["program"]]["name"] == pool[co["program"]]["name"]
            ):
                continue
            priority = score(pr, co, (kw, var), (name, arg), pub)
            owner = (
                pool[pr["program"]]["path"],
                pool[pr["program"]]["name"],
                pool[co["program"]]["path"],
                pool[co["program"]]["name"],
                name,
            )
            item = (priority, pr["program"], co["program"], pr, co, kw, var, name, arg)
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
        for r, kw, var, _, _ in producer
    ]
    pairs = [
        {"A": item[1], "B": item[2], "consumer": owner[4]}
        for owner, item in sorted(best.items())
    ]
    return chosen, bindings, pairs
