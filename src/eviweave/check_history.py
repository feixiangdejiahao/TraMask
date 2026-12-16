"""Project the original developer's validation programs and their revisions."""

import hashlib
import json
import re
from collections import defaultdict
from difflib import unified_diff
from functools import lru_cache
from itertools import zip_longest
from pathlib import Path

from .blobs import BlobStore
from .shell import interpreter_entry
from .validation_materials import _program_paths, _runner

_OBSERVE = re.compile(
    r"\b(?:assert\w*|expect|verify|check|print|console\.(?:log|error|dir|warn)|"
    r"deepEqual|strictEqual|throw|raise)\b"
)


def _step(ref):
    return int(ref.split("_", 1)[0][1:])


def _syntax_check(argv):
    """A Node check reads the entry bytes without evaluating the script."""
    if Path(argv[0]).name not in {"node", "nodejs"}:
        return False
    _, _, args = interpreter_entry(argv)
    return any(t in {"-c", "--check"} for t in argv[1 : len(argv) - len(args)])


def _processes(trace, inline):
    """Read each process's own exit, never its children or the enclosing shell."""
    processes, exits, scripts = {}, {}, {}
    stdout = {}
    stdin = {}
    read = lru_cache(maxsize=256)(BlobStore(trace / "blobs").read)
    with (trace / "events.jsonl").open() as events:
        for line in events:
            row = json.loads(line)
            kind, ref = row["kind"], row["execution"]
            if kind == "exec":
                processes[ref] = row["pid"]
                if (
                    inline
                    and row["argv"]
                    and re.fullmatch(
                        r"python(?:[23](?:\.\d+)?)?|node|nodejs|tsx|ts-node",
                        Path(row["argv"][0]).name,
                    )
                    and not _syntax_check(row["argv"])
                ):
                    role, value, _ = interpreter_entry(row["argv"])
                    if role == "command" and value is not None:
                        scripts[ref] = hashlib.sha256(value.encode())
                    elif role == "stdin":
                        stdin[ref] = hashlib.sha256()
            elif kind == "exit" and processes.get(ref) == row["pid"]:
                exits[ref] = row["returncode"]
            elif kind == "stream_read" and ref in stdin and row["descriptor"] == 0:
                stdin[ref].update(read(row["data"]))
            elif (
                kind == "stream_write"
                and row["descriptor"] == 1
                and processes.get(ref) == row["pid"]
                and row["bytes"]
            ):
                record = stdout.setdefault(ref, {"first": row["id"], "bytes": 0})
                record["last"] = row["id"]
                record["bytes"] += row["bytes"]
    return exits, {i: h.hexdigest() for i, h in (scripts | stdin).items()}, stdout


def validation_processes(programs, executions, calls):
    """Bind each validation version to an actual entry process, retaining unresolved uses."""
    per_action = defaultdict(dict)
    for p in programs:
        if p["kind"] in {"formal_test", "direct_script"}:
            for action in p["execution_actions"]:
                per_action[action][p["source"]] = p

    evidence = defaultdict(list)
    for action, group in per_action.items():
        inline = any(p["path"].startswith("<inline>") for p in group.values())
        exits, scripts, _ = _processes(calls / action / "trace", inline)
        for source, p in group.items():
            observed = []
            if p["path"].startswith("<inline>"):
                matched = [n for n, digest in scripts.items() if digest == p["sha256"]]
            else:
                matched = []
                for ref in p["execution_refs"]:
                    ex = executions[ref]
                    if ex["action"] != action:
                        continue
                    if not any(
                        b["source"] == source
                        and b["sha256"] == p["sha256"]
                        and b["path"] == p["path"]
                        for b in ex["input_bindings"]
                    ):
                        continue
                    argv = ex["argv"]
                    if not _syntax_check(argv) and (
                        _runner(argv) or p["path"] in _program_paths(argv, ex["cwd"])
                    ):
                        matched.append(int(ref.split(":")[1]))
                    else:
                        observed.append({"ref": ref, "status": "file read only"})
            for n in matched:
                code = exits.get(n)
                status = (
                    "exit unobserved"
                    if code is None
                    else ("runner" if code == 0 else f"runner exit {code}")
                )
                observed.append({"ref": f"{action}:{n}", "status": status})
            if not observed:
                observed.append({"ref": action, "status": "entry unconfirmed"})
            evidence[source].extend(observed)
    return dict(evidence)


def _excerpt(text, limit=2200):
    """Retain ordered lines around observations or changed statements."""
    if len(text) <= limit:
        return text
    lines = text.splitlines()
    anchors = [i for i, s in enumerate(lines) if s.startswith(("-", "+"))]
    if not anchors:
        anchors = [i for i, s in enumerate(lines) if _OBSERVE.search(s)]
    keep = set()
    # Keep the setup and the last observation, then widen each window equally.
    for radius in range(min(13, len(lines))):
        for i in [0, *reversed(anchors), len(lines) - 1]:
            for j in (i - radius, i + radius):
                if 0 <= j < len(lines) and j not in keep:
                    size = len(lines[j]) + 5
                    if size <= limit:
                        keep.add(j)
                        limit -= size
        if limit < 5:
            break
    result = []
    prev = -1
    for i in sorted(keep):
        if i != prev + 1:
            result.append("…")
        result.append(lines[i])
        prev = i
    return "\n".join(result)


def check_history(programs, sources, submitted, processes, *, clean, budget=26000):
    """Only zero-exit processes supply runner examples. They do not establish verdicts."""
    uses = defaultdict(lambda: defaultdict(set))
    for p in programs:
        if p["kind"] not in {"formal_test", "direct_script"}:
            continue
        source = sources[p["source"]]
        if p["execution_actions"]:
            refs = processes[p["source"]]
        else:
            refs = [
                {"ref": ref, "status": "file read only"}
                for ref in source["execution_refs"]
            ]
        if not refs:
            continue
        start, end = p["body_range"]
        script = p["kind"] == "direct_script"
        body = clean(source["text"].encode()[start:end].decode(), script=script).strip()
        if not body or (script and not _OBSERVE.search(body)):
            continue
        path = p["path"]
        inline = path.startswith("<inline>")
        # Inline commands share a virtual path. They are independent programs.
        key = (path, p["source"] if inline else p["name"])
        if inline:
            status = "inline"
        elif path not in submitted:
            status = "absent from submitted inventory"
        elif submitted[path] == p["sha256"]:
            status = "submitted version"
        else:
            status = "earlier version"
        # Edits and lints that read a known program do not extend its execution history.
        entries = [
            r
            for r in refs
            if r["status"] not in {"entry unconfirmed", "file read only"}
        ]
        for row in entries or refs:
            uses[key][_step(row["ref"])].add((body, status, row["status"]))

    edits, temporary, earlier, retained = [], [], [], []
    recovered = set()
    for by_step in uses.values():
        # Multiple definitions at the same step make the lineage ambiguous.
        previous = None
        for step, group in sorted(by_step.items()):
            for body, status, evidence in sorted(group):
                if status == "submitted version":
                    pool = retained
                elif status == "earlier version":
                    pool = earlier
                else:
                    pool = temporary
                pool.append((step, f"{status}, {evidence}", body))
                if previous and len(group) == 1 and previous[1] != body:
                    before, old, prior = previous
                    if evidence == "runner" and prior.startswith("runner exit"):
                        recovered.add(body)
                    diff = unified_diff(
                        old.splitlines(), body.splitlines(), n=4, lineterm=""
                    )
                    change = "\n".join(list(diff)[2:])
                    edits.append(
                        (step, f"edit {before} -> {step}, {status}, {evidence}", change)
                    )
            previous = (step, body, evidence) if len(group) == 1 else None

    # Reserve space for displaced checks, one-off experiments and retained tests.
    # Prefer the latest zero-exit example and retain setup changes after failures.
    pools, seen = [], set()
    for pool in (edits, retained, temporary, earlier):
        distinct = {
            item[2]: item
            for item in sorted(
                pool, key=lambda item: (item[1].endswith(", runner"), item)
            )
            if item[2] not in seen
        }
        seen.update(distinct)
        pools.append(
            sorted(
                distinct.values(),
                key=lambda item: (item[2] in recovered, item),
                reverse=True,
            )
        )
    selected = []
    for row in zip_longest(*pools):
        for item in row:
            if item is None:
                continue
            step, label, code = item
            excerpt = _excerpt(code)
            entry = f"[step {step}, {label}]\n{excerpt}"
            if excerpt and len(entry) + 2 <= budget:
                selected.append((step, entry))
                budget -= len(entry) + 2
    return "\n\n".join(entry for _, entry in sorted(selected))
