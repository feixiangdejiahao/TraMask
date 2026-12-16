"""Check a full run from a real manifest against isolated model transcripts."""

import argparse
from hashlib import sha256
from pathlib import Path

from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.ecgc_20261215.transcript import (
    ACCEPTANCE,
    DESIGN,
    REVIEW,
    bind,
    boundary_material,
    manifest_panel,
    message,
    review_message,
)


def rank_manifest(manifest, ask, *, use_draft=False):
    """Return a ranked delivery from replay and a structured model call.

    The caller owns model access and recording. No scoring inputs are needed.
    Each call receives a system prompt and a public evidence message and
    returns its decoded JSON object. Only the final ten reach writer_input.
    """
    from eviweave.activation import preserve_activation
    from eviweave.blobs import BlobStore
    from experiments.behavioral_masking.ecgc_20261215.consumer_context import (
        BOUNDARY,
        consumers,
    )
    from experiments.behavioral_masking.ecgc_20261215.interaction_basis import (
        COMPLEMENT,
        completion_material,
        context,
        extend,
        interleave,
    )

    issue, workspace, sites, programs, _, _, unresolved = manifest_panel(manifest)
    evidence = message(issue, workspace)
    first = bind(workspace, ask(ACCEPTANCE, evidence))
    extra = context(workspace, sites, issue)
    if use_draft:
        ideas = bind(workspace, ask(DESIGN, evidence))
        body = completion_material(extra, first, ideas)
        system = COMPLEMENT
    else:
        windows = consumers(
            workspace, programs, issue, BlobStore(manifest.parent / "blobs")
        )
        body = boundary_material(extra, windows, first)
        system = BOUNDARY
    review = bind(workspace, ask(REVIEW, review_message(evidence, first)))
    fill = bind(workspace, ask(system, evidence + "\n\n" + body))[:5]
    rest = interleave(workspace, sites, issue, fill, review, prioritize_joins=use_draft)
    return {
        "uses": workspace["uses"],
        "choices": preserve_activation(extend(first, rest), programs),
        "unresolved": unresolved,
    }


def replay(manifest, batches, out):
    out.mkdir()
    replies = iter(batches)
    keys = []

    def ask(system, evidence):
        text = (system + "\n\n" + redact(evidence)).encode()
        key = sha256(text).hexdigest()[:9]
        folder = next(replies) / key
        assert text == (folder / "input.txt").read_bytes()
        keys.append(key)
        return read_json(folder / "proposals.json")

    if len(batches) not in (3, 4):
        raise ValueError(
            "Use three batches for boundary search or four for draft search"
        )
    delivery = rank_manifest(manifest, ask, use_draft=len(batches) == 4)
    write_json(out / "delivery.json", delivery)
    write_json(out / "requests.json", keys)
    print(keys, len(delivery["choices"]))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("manifest", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument(
        "batches", type=Path, nargs="+", help="acceptance, [ideas,] review, supplement"
    )
    replay(**vars(p.parse_args()))
