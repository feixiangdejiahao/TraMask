import hashlib
import json
import posixpath

from .identity_flow import IdentityFlow, snapshot_index


def flows(sources, executions):
    cli = [
        (eid, ex)
        for eid, ex in executions.items()
        if ex["repository_linked"]
        and not ex["build_execution"]
        and not any(arg.startswith("-test.") for arg in ex["argv"])
        and any(b["argument_bindings"] for b in ex["input_bindings"])
    ]
    case_result = {"cli": [], "source_views": {}}
    source_meta = {}
    indexes = {}
    for eid, execution in cli:
        sids = tuple(sorted(set(execution["producer_repository_sources"])))
        snapshot_id = hashlib.sha256(json.dumps(sids).encode()).hexdigest()
        if snapshot_id not in indexes:
            index, view = snapshot_index(sources, sids, source_meta)
            indexes[snapshot_id] = index
            case_result["source_views"][snapshot_id] = view
        index = indexes[snapshot_id]
        roots = [
            d
            for f in index.production
            for d in f.declarations
            if f.package[1] == "main"
            and d["kind"] == "callable"
            and d["name"] == "main"
            and not d["owner"]
        ]
        build = executions.get(execution["executable_producer_root"])
        main_binding = None
        if build is not None:
            argv = build["argv"]
            if (
                len(argv) == 5
                and argv[1:3] == ["build", "-o"]
                and (argv[4] == "." or argv[4].startswith("./"))
            ):
                package_dir = posixpath.normpath(posixpath.join(build["cwd"], argv[4]))
                roots = [d for d in roots if d["file"].package[0] == package_dir]
                main_binding = {
                    "basis": "recorded_go_build_single_relative_package",
                    "execution": execution["executable_producer_root"],
                    "argv": argv,
                    "cwd": build["cwd"],
                    "package_directory": package_dir,
                }
        if len(roots) != 1:
            case_result["cli"].append(
                {
                    "execution": eid,
                    "status": "unknown",
                    "reason": "cli_main_not_unique_in_producer_snapshot",
                    "main_candidates": [index.receipt(d) for d in roots],
                }
            )
            continue
        for binding in execution["input_bindings"]:
            if not binding["argument_bindings"]:
                continue
            flow = IdentityFlow(index, execution=execution, input_binding=binding)
            flow.walk(roots[0])
            result = {
                "execution": eid,
                "snapshot_id": snapshot_id,
                "executable_version": execution["executable_version"],
                "producer_root": execution["executable_producer_root"],
                "main_build_binding": main_binding,
                "input_binding": binding,
                "main": index.receipt(roots[0]),
                **flow.result(),
            }
            case_result["cli"].append(result)
    return case_result["cli"]
