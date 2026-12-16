"""Use exact transient Go test compiler reads as a local helper source view."""

import json
from collections import defaultdict
from posixpath import basename, join, normpath
from eviweave.artifacts import read_json
from eviweave.blobs import BlobStore
from eviweave.invocations import named_results


def output_path(command):
    args = command["argv"]
    return normpath(join(command["cwd"], args[args.index("-o") + 1]))


def trace_views(trace, units):
    """Join a source read, linked archive and named report within one Go driver."""
    processes, drivers, executions = {}, {}, {}
    reads, writes, removals, stdout = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    exits = {}
    store = BlobStore(trace / "blobs")
    with (trace / "events.jsonl").open() as stream:
        for line in stream:
            event = json.loads(line)
            kind, process, execution = event["kind"], event["pid"], event["execution"]
            if kind == "fork":
                processes[event["child"]] = execution
            elif kind == "exec":
                command = event["argv"]
                driver = execution if basename(command[0]) == "go" and command[1:2] == ["test"] else drivers.get(processes.get(process))
                processes[process] = execution
                if driver is not None:
                    drivers[execution] = driver
                    executions[execution] = event
            elif kind == "exit" and execution in executions and process == executions[execution]["pid"]:
                exits[execution] = event["returncode"]
            elif kind == "read" and event["binding"] == "matches_read_bytes" and execution in drivers:
                reads[execution].append(event)
            elif kind == "write":
                writes[event["version"]["path"]].append(event)
            elif kind == "remove":
                removals[event["path"]].append(event)
            elif kind == "stream_write" and event["descriptor"] == 1 and execution in drivers:
                stdout[execution].append(event)

    def tool(name):
        return [event for event in executions.values()
                if basename(event["argv"][0]) == name and "-o" in event["argv"] and exits.get(event["id"]) == 0]

    compilers, linkers = tool("compile"), tool("link")
    by_name = defaultdict(list)
    for unit in units:
        by_name[unit["name"]].append(unit)
    for runner, command in executions.items():
        if not command["argv"][0].endswith(".test") or runner not in exits:
            continue
        reports = named_results(b"".join(store.read(row["data"]) for row in stdout[runner]).decode(errors="replace"), "go")
        observed = {row["name"]: row for row in reports if row["status"] in {"passed", "failed"}}
        wanted = {(unit["path"], unit["source_sha256"]): unit
                  for name in observed for unit in by_name[name]}
        if not wanted:
            continue
        binary = command["executable"]
        for linker in linkers:
            link_id = linker["id"]
            if drivers[runner] != drivers[link_id] or output_path(linker) != binary["path"] or link_id >= runner:
                continue
            linked = defaultdict(list)
            for read in reads[link_id]:
                linked[read["version"]["path"]].append(read)
            for compiler in compilers:
                cc = compiler["id"]
                archive = output_path(compiler)
                if drivers[cc] != drivers[link_id] or cc >= link_id or archive not in linked:
                    continue
                read_archive = linked[archive][0]
                archive_writes = [row for row in writes[archive] if cc < row["id"] < read_archive["id"]]
                if not archive_writes or archive_writes[0]["execution"] != cc:
                    continue
                if (any(row["execution"] not in (cc, drivers[cc]) for row in archive_writes)
                        or archive_writes[-1]["version"]["sha256"] != read_archive["version"]["sha256"]):
                    continue
                by_path = defaultdict(dict)
                for read in reads[cc]:
                    version = read["version"]
                    if version["path"].endswith(".go"):
                        by_path[version["path"]].setdefault(version["sha256"], read["id"])
                for path, digest in sorted(wanted):
                    if digest not in by_path[path]:
                        continue
                    source_read = by_path[path][digest]
                    create = [row for row in writes[path] if row["id"] < source_read and row["version"]["sha256"] == digest]
                    remove = [row for row in removals[path] if runner < row["id"] and row["previous"]["sha256"] == digest]
                    if not create or not remove:
                        continue
                    unit = wanted[path, digest]
                    yield {
                        "path": path, "sha256": digest, "name": unit["name"],
                        "write_event": create[-1]["id"], "compile": cc, "source_read_event": source_read,
                        "archive_read_event": read_archive["id"], "link": link_id, "runner": runner,
                        "binary": binary, "report": observed[unit["name"]], "remove_event": remove[0]["id"],
                        "co_reads": {p: {"sha256": s, "read_event": ds[s]} for p, ds in by_path.items()
                                     if len(ds) == 1 for s in ds},
                    }


def compiler_views(manifest_path, data):
    repo = (manifest_path.parent / data["replay"]).resolve()
    units = [row for row in data["tests"] if row["framework"] == "go"
             and not row["retained_at_submission"] and row["execution_status"] == "unconfirmed"]
    names = {row["name"] for row in units}
    sources = {(r["path"], r["sha256"]): f"{manifest_path}#/source_versions/{i}"
               for i, r in enumerate(data["source_versions"])}
    contexts = defaultdict(list)
    receipts = []
    for action in sorted({row["action_id"] for row in data["invocations"] if row["framework"] == "go"}):
        folder = repo / "runtime/calls" / action
        if not names.intersection(row["name"] for row in named_results((folder / "output.bin").read_text(errors="replace"), "go")):
            continue
        for receipt in trace_views(folder / "trace", units):
            path, digest = receipt["path"], receipt["sha256"]
            snapshots = read_json(manifest_path.parent / "executions" / f"{action}.json")
            bracketing = {}
            for side in ("before_snapshot", "after_snapshot"):
                state = read_json(manifest_path.parent / "snapshots" / f"{snapshots[side]}.json")
                bracketing[side] = next((row.get("sha256") for row in state["files"] if row["path"] == path), None)
            if digest in bracketing.values():
                continue
            source = sources[path, digest]
            view = {p: sources[p, row["sha256"]] for p, row in receipt["co_reads"].items()
                    if (p, row["sha256"]) in sources}
            contexts[source].append(view)
            receipts.append({**receipt, "action": action, "source": source, "bracketing": bracketing,
                             "trace_path": str(folder / "trace")})
    views = {source: dict(set.intersection(*(set(view.items()) for view in views)))
             for source, views in contexts.items()}
    return views, receipts
