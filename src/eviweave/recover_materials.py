"""Restore validation units and the exact versions read during their execution."""

from hashlib import sha256
from pathlib import Path, PurePosixPath

from .anchors import SUFFIXES, changed_lines
from .artifacts import read_json
from .blobs import BlobStore
from .python_consumer_ports import python_launch_requests
from .source_recovery import (
    consumed_input_carriers,
    interpreter_entry_sources,
    observed_source_uses,
    unparsed_input_programs,
)
from .usage_closure import TEXT_EXTENSIONS, UsageContext, usage_test_path
from .validation_materials import collection_sources, validation_candidates
from .validation_programs import recover_validation_programs, repository_test_programs


def recover_program_catalog(
    carriers, catalog, versions, trajectory, read_bodies, repo_root, *, compiler_views=None
):
    """Build source-bound programs from validation carriers and recorded version reads."""
    catalog_versions = {
        row["id"]: versions[row["origin"]["source"]]
        for row in catalog
        if row["origin"]["source"] in versions
    }
    usage = observed_source_uses(catalog, catalog_versions, trajectory, repo_root)
    entries = interpreter_entry_sources(catalog, catalog_versions, usage["executions"])
    restored_carriers = consumed_input_carriers(
        catalog, catalog_versions, usage, carriers
    )
    selected = {c["source"] for c in carriers}
    selected.update(
        s["id"]
        for s in catalog
        if s["path"].startswith(repo_root.rstrip("/") + "/")
        and (
            PurePosixPath(s["path"]).suffix in SUFFIXES
            or PurePosixPath(s["path"]).name in {"go.mod", "package.json"}
        )
        and not {"node_modules", ".git", ".venv"} & set(PurePosixPath(s["path"]).parts)
    )
    excluded_build_sources = {
        sid: reason
        for sid, reason in usage["excluded_sources"].items()
        if sid not in selected
    }
    selected.update(
        sid for sid in usage["sources"] if sid not in usage["excluded_sources"]
    )
    selected.update(entries["sources"])
    raw = read_bodies(selected)
    rows = {s["id"]: s for s in catalog}
    for carrier in restored_carriers:
        carrier.update(start=0, end=len(raw[carrier["source"]]))
        assert sha256(raw[carrier["source"]]).hexdigest() == carrier["sha256"]
    carriers = [*carriers, *restored_carriers]
    sources, text, unparsed = {}, {}, []

    def load_sources(bodies):
        for sid, body in bodies.items():
            try:
                text[sid] = body.decode("utf-8")
            except UnicodeDecodeError as error:
                digest = sha256(body).hexdigest()
                unparsed.append(
                    {
                        "source": sid,
                        "path": rows[sid]["path"],
                        "sha256": digest,
                        "reason": "source_not_utf8",
                        "decode_error": str(error),
                        "origin": rows[sid]["origin"],
                        "carrier_ids": [
                            c["id"] for c in carriers if c["source"] == sid
                        ],
                    }
                )
                continue
            sources[sid] = {"path": rows[sid]["path"], "raw": body}

    load_sources(raw)
    parseable = [
        c
        for c in carriers
        if c["source"] in sources
        and PurePosixPath(sources[c["source"]]["path"]).suffix in SUFFIXES
    ]
    unparsed_carriers = [
        c
        for c in carriers
        if c["source"] in sources
        and PurePosixPath(sources[c["source"]]["path"]).suffix not in SUFFIXES
    ]
    agent = recover_validation_programs(parseable, sources, compiler_views=compiler_views)
    unsupported = unparsed_input_programs(unparsed_carriers, sources)
    for field in ("programs", "unresolved", "excluded"):
        agent[field].extend(unsupported[field])
    by_carrier = {carrier["id"]: carrier for carrier in carriers}
    for program in agent["programs"]:
        references = {
            reference
            for carrier_id in program["carrier_ids"]
            for reference in by_carrier[carrier_id].get("execution_refs", [])
        }
        references.update(
            use["execution"]
            for use in usage["sources"].get(program["source"], [])
            if use["action"] in program["execution_actions"]
        )
        program["execution_refs"] = sorted(references)
    carrier_sources = {carrier["source"] for carrier in carriers}
    discovery_sources = [
        sid
        for sid, source in sources.items()
        if sid in carrier_sources
        or (
            source["path"].startswith(repo_root.rstrip("/") + "/")
            and not {"node_modules", ".git", ".venv"}
            & set(PurePosixPath(source["path"]).parts)
        )
    ]
    stock = repository_test_programs(
        sources, discovery_sources=discovery_sources, compiler_views=compiler_views
    )
    launches = python_launch_requests(
        [*agent["programs"], *stock["programs"]],
        {
            sid: {
                "path": source["path"],
                "text": text[sid],
                "sha256": sha256(source["raw"]).hexdigest(),
            }
            for sid, source in sources.items()
        },
    )
    entries = interpreter_entry_sources(
        catalog,
        catalog_versions,
        usage["executions"],
        launch_requests=launches["requests"],
    )
    # Literal launches can name an installed script absent from observed argv.
    # These entries are metadata, not newly discovered validation programs.
    extra = read_bodies(set(entries["sources"]) - raw.keys())
    selected.update(extra)
    raw.update(extra)
    load_sources(extra)
    for entry in unparsed:
        stock["unresolved"].append(entry)
        agent["unresolved"].extend(
            {**entry, "carrier": carrier} for carrier in entry["carrier_ids"]
        )

    records = {
        sid: {
            "path": version["path"],
            "sha256": sha256(version["raw"]).hexdigest(),
            "text": text[sid],
            "origin": rows[sid]["origin"],
            "execution_refs": [
                use["execution"] for use in usage["sources"].get(sid, [])
            ],
        }
        for sid, version in sources.items()
    }
    return {
        "agent": agent,
        "repository": stock,
        "sources": records,
        "executions": usage["executions"],
        "observed_sources": usage["sources"],
        "carriers": carriers,
        "restored_carriers": restored_carriers,
        "unsupported_programs": unsupported["programs"],
        "unparsed_sources": unparsed,
        "excluded_build_sources": excluded_build_sources,
        "unresolved_reads": usage["unresolved_reads"],
        "interpreter_entries": entries,
        "python_launches": launches,
        "discovery_sources": discovery_sources,
        "selected_source_count": len(selected),
    }


def _usage_context(submitted, initial, patch, store, result):
    """Use only submitted tests, edited files and their original source versions."""
    changed = {"/app/" + path for path in changed_lines(patch)}
    known = {s["sha256"]: s["text"] for s in result["sources"].values()}

    def texts(versions):
        for path, digest in versions.items():
            if digest in known:
                yield path, known[digest]
                continue
            try:
                text = store.read(digest).decode()
            except UnicodeDecodeError as error:
                result["unparsed_sources"].append(
                    {
                        "path": path,
                        "sha256": digest,
                        "reason": "source_not_utf8",
                        "decode_error": str(error),
                        "origin": "usage_context",
                    }
                )
                continue
            yield path, text

    files = {
        p: d
        for p, d in submitted.items()
        if p.startswith("/app/")
        and (p in changed or usage_test_path(p))
        and PurePosixPath(p).suffix.lower() in TEXT_EXTENSIONS
        and not set(PurePosixPath(p).parts)
        & {"vendor", "target", "build", "dist", "node_modules", ".venv"}
    }
    originals = {
        row["path"]: row["sha256"]
        for row in initial["files"]
        if row["kind"] == "file"
        and row["path"] in changed
        and row["path"] in files
        and PurePosixPath(row["path"]).suffix in SUFFIXES
    }
    return UsageContext(dict(texts(files)), dict(texts(originals)))


def recover_materials(manifest_path, *, semantic=None):
    """Read one Step A manifest into the source and program inputs for combination search."""
    manifest_path = Path(manifest_path).resolve()
    data = collection_sources(manifest_path, catalog_only=True)
    manifest = data["manifest"]
    if not manifest["submission_state_validated"]:
        raise ValueError("Evidence search requires a validated submission checkpoint")
    replay = Path(manifest["replay"])
    versions = {
        f"{manifest_path}#/source_versions/{i}": row
        for i, row in enumerate(manifest["source_versions"])
    }
    catalog = {source["id"]: source for source in data["sources"]}
    store = BlobStore(manifest_path.parent / "blobs")
    selection = validation_candidates(
        data["sources"], data["actions"], data["consumed_inputs"]
    )
    carriers = [{"id": i, **row} for i, row in enumerate(selection["candidates"])]
    def read_bodies(ids):
        result = {}
        for sid, source in catalog.items():
            if sid in ids:
                if "original_raw" in source:
                    result[sid] = source["original_raw"]
                elif "sha256" in source:
                    result[sid] = store.read(source["sha256"])
                else:
                    result[sid] = source["raw"]
        return result

    compiler_views = semantic.bind_manifest(manifest_path, manifest) if semantic is not None else None
    result = recover_program_catalog(
        carriers,
        catalog.values(),
        versions,
        data["trajectory"].data,
        read_bodies,
        "/app",
        compiler_views=compiler_views,
    )
    submitted = read_json(manifest_path.parent / "snapshots/submission.json")
    submitted_versions = {
        row["path"]: row["sha256"] for row in submitted["files"] if row["kind"] == "file"
    }
    if semantic is not None:
        semantic.add_native_programs(result, submitted_versions)
    initial = read_json(manifest_path.parent / "snapshots/initial.json")
    usage = _usage_context(submitted_versions, initial, data["patch"], store, result)
    return {
        **result,
        "usage": usage,
        "submitted": submitted_versions,
        "replay": replay,
        "actions": data["actions"],
        "issue": (replay / "inputs/instruction.md").read_text(),
        "patch": data["patch"],
        "carrier_issues": [*data["authorship_issues"], *selection["issues"]],
    }
