"""Read the delivered source for native executable guidance."""


def interface_sources(programs, store):
    """Read the delivered source once per distinct interface when needed."""
    seen = set()
    for p in programs:
        if p["kind"] != "interface_projection" or p["path"] in seen:
            continue
        seen.add(p["path"])
        yield p["path"], store.read(p["sha256"])
