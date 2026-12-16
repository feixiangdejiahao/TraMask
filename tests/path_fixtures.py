"""Build the production path selector's inputs from small, real source files."""

from hashlib import sha256

from eviweave.operation_contexts import operation_sites
from eviweave.path_selection import select
from eviweave.program_search import program_profile


def call_sites(programs):
    return [
        operation_sites(program_profile(p, collect_material_facts=True))
        for p in programs
    ]


def rank_paths(
    programs, sites, *, issue="", prior=(), sources=(), ideas=(), issues=None
):
    workspace = {
        "indices": [0],
        "neighbors": list(range(1, len(programs))),
        "uses": [
            dict(p, label=f"X{i}" if i else "U1", kind="formal_test")
            for i, p in enumerate(programs)
        ],
    }
    opts = {"issues": [] if issues is None else issues, "observed": {}}
    if ideas:
        from experiments.behavioral_masking.ecgc_20261215.selection import (
            select as replay,
        )
        from experiments.behavioral_masking.ecgc_20261215.transcript import bind

        return replay(
            workspace,
            programs,
            sites,
            prior,
            issue,
            sources,
            lambda: bind(workspace, {"selected": ideas}),
            **opts,
        )
    return select(
        workspace,
        programs,
        sites,
        prior,
        issue,
        sources,
        **opts,
    )


def proposals(host, *clients, suffix="ts", **options):
    programs = []
    for text in (host, *clients):
        digest = sha256(text.encode()).hexdigest()
        programs.append(
            {
                "id": digest,
                "text": text,
                "source": digest,
                "path": f"/app/demo.{suffix}",
                "sha256": digest,
                "ranges": [[0, len(text.encode())]],
                "parts": [],
            }
        )
    return rank_paths(programs, call_sites(programs), **options)
