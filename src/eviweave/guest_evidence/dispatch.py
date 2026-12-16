"""Connect an input's declared result type to an exported consumer's first parameter."""

from collections import defaultdict

from ..guest_value_supply import GoGuestResult


def resolved_flow(tree, module, ports, signatures):
    general = {"any", "interface{}"}
    direct = set()
    next_calls = defaultdict(set)
    options = defaultdict(set)
    for p in ports.values():
        lg = p["logical"]
        sig = lg["signature"]
        if (
            lg["module_package"] != module
            or lg["formal_position"] != 0
            or not sig["results"]
        ):
            continue
        name = lg["declaration"]
        first = sig["results"][0]
        if first in general:
            direct.add(name)
            continue
        for candidate, s in signatures.get(module, {}).items():
            if (
                s["inputs"]
                and s["inputs"][0] == first
                and s["outputs"]
                and s["outputs"][0] in general
            ):
                next_calls[name].add(candidate)
            if (
                s["inputs"]
                and s["inputs"][0] in general
                and s["outputs"]
                and s["outputs"][0] in sig["parameters"][1:]
            ):
                options[name].add(candidate)
    flow = GoGuestResult(tree, module, direct=direct, continuations=next_calls)
    flow.environment_options = options
    return flow
