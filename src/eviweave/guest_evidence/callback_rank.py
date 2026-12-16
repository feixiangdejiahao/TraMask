from functools import cache

from ..material_io import content_digest as digest
from . import language as old
from .callback_observers import (
    above,
    active_callback,
    error_row,
    guest_edit,
    lookup_env,
)
from .dispatch import resolved_flow


def rank(leads, s, signatures, programs, src, eligible, sizes):
    @cache
    def root(source):
        return old._parser(".go").parse(src[source]["text"].encode()).root_node

    @cache
    def flow(source, port):
        return resolved_flow(
            root(source),
            s["ports"][port]["logical"]["module_package"],
            s["ports"],
            signatures,
        )

    hosts, rejects = [], []
    raw = leads
    for t in raw:
        proposal = guest_edit(t["guest"], t["key"])
        if not proposal:
            rejects.append(
                {
                    "trace": t,
                    "reason": "no_single_intercepting_handler_and_outer_consumer",
                }
            )
            continue
        reg = s["registered"].get(proposal["observer"])
        if not reg:
            rejects.append({"trace": t, "reason": "missing_unary_registration"})
            continue
        tree = root(t["source"])
        host = tree.descendant_for_byte_range(*t["host_call_range"])
        arguments = old.fields(host, "arguments").named_children
        lit = tree.descendant_for_byte_range(*t["origin"]["range"])
        envs = [i for i, v in enumerate(arguments) if old.text(v) == t["env"]]
        path = flow(t["source"], t["port"])
        obs = path.observation(host, arguments.index(lit))
        registered_at = tree.descendant_for_byte_range(*t["panic"])
        fn = above(registered_at, "func_literal")
        is_direct = fn and registered_at.parent.parent.parent == old.fields(fn, "body")
        route = (
            lookup_env(path, host, arguments.index(lit), envs[0], obs)
            if obs and len(envs) == 1 and is_direct and active_callback(tree, host, t)
            else None
        )
        if not route or not all(
            any(a <= lo and hi <= b for a, b in programs[t["program"]]["ranges"])
            for lo, hi in (x["range"] for x in obs)
        ):
            rejects.append({"trace": t, "reason": "no_scoped_env_result_observation"})
            continue
        hosts.append(
            {
                "A": t["program"],
                "port": t["port"],
                "source": t["source"],
                "trace": t,
                "edit": proposal,
                "registration": reg,
                "environment": route,
                "host_observation": obs,
            }
        )
    donors = []
    for port in sorted({h["port"] for h in hosts}):
        logical = s["ports"][port]["logical"]
        decls = {logical["declaration"]: [port]}
        for p in programs.values():
            if (
                not p["path"].endswith("_test.go")
                or "Contains(" not in p["text"]
                or ".Error()" not in p["text"]
            ):
                continue
            inputs = old.table_payloads(p, src[p["source"]], s["ports"], decls)
            messages = []
            for item in inputs:
                recovered = error_row(item, root(p["source"]), flow(p["source"], port))
                if recovered:
                    messages.append(recovered)
            if messages:
                donors.append(
                    {
                        "B": p["id"],
                        "port": port,
                        "messages": messages,
                        "diversity": len(
                            {(m["input"], m["message"]["text"]) for m in messages}
                        ),
                    }
                )
    offers = []
    for h in hosts:
        for b in donors:
            if h["port"] == b["port"] and h["A"] != b["B"]:
                row = {"A": h["A"], "B": b["B"]}
                assert h["A"] in eligible
                key = digest({"A": programs[row["A"]], "B": programs[row["B"]]})
                rank = (
                    -b["diversity"],
                    h["environment"]["kind"] != "compile_env_and_run",
                    sum(sizes[e] for e in row.values()),
                    key,
                )
                offers.append(
                    (rank, h["edit"]["observer"], {**row, "complete_identity": key})
                )
    branch = []
    used = set()
    for _, consumer, row in sorted(offers, key=lambda r: r[0]):
        if consumer in used or any(b["B"] == row["B"] for b in branch):
            continue
        used.add(consumer)
        branch.append({"rank": len(branch) + 1, **row})
        if len(branch) == 3:
            break
    return branch, {
        "hosts": hosts,
        "rejected": rejects,
        "donors": donors,
        "pairs": len(offers),
    }
