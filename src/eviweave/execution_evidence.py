"""Join recovered code with its own historical interpreter or test runner."""

from collections import defaultdict

from .check_history import _processes, _syntax_check
from .validation_materials import _program_paths, _runner


def observed_uses(programs, executions, submitted, *, calls):
    """Match versioned runner reads and inline source bytes, including deleted tests.

    stdout indexes the action's trace/events.jsonl. A suite opening a test file
    does not establish that a particular test ran. Even a script's exit says
    nothing about the correctness of an assertion or a particular branch.
    """
    files = defaultdict(list)
    inline = defaultdict(lambda: defaultdict(list))
    for i, p in enumerate(programs):
        if p["kind"] not in {
            "formal_test",
            "repository_test",
            "registration_unknown",
            "direct_script",
        }:
            continue
        if p["path"].startswith("<inline>"):
            for action in p["execution_actions"]:
                inline[action][p["sha256"]].append(i)
        else:
            files[p["source"], p["path"], p["sha256"]].append(i)

    # Runner reads remain useful when a repository test is not an agent-authored
    # carrier. Exact source bindings exclude editors and unrelated version reads.
    entries = defaultdict(list)
    for ref, ex in executions.items():
        if _syntax_check(ex["argv"]):
            continue
        suite = _runner(ex["argv"])
        paths = set() if suite else _program_paths(ex["argv"], ex["cwd"])
        for b in ex["input_bindings"]:
            key = b["source"], b["path"], b["sha256"]
            for i in files.get(key, ()):
                if suite or b["path"] in paths:
                    scope = (
                        "script"
                        if not suite and programs[i]["kind"] == "direct_script"
                        else "suite"
                    )
                    entries[ex["action"]].append((i, int(ref.split(":")[1]), scope))

    runs = defaultdict(list)
    for action in sorted(entries.keys() | inline.keys()):
        exits, scripts, stdout = _processes(calls / action / "trace", action in inline)
        for proc, digest in scripts.items():
            for i in inline[action].get(digest, ()):
                entries[action].append((i, proc, "script"))
        for i, proc, scope in entries[action]:
            runs[i].append(
                {
                    "ref": f"{action}:{proc}",
                    "scope": scope,
                    "exit": exits.get(proc),
                    "stdout": stdout.get(proc),
                }
            )

    observed = {}
    for i, records in runs.items():
        p = programs[i]
        path = p["path"]
        if path.startswith("<inline>"):
            version = "inline"
        elif path not in submitted:
            version = "temporary"
        elif submitted[path] == p["sha256"]:
            version = "submitted"
        else:
            version = "earlier"
        observed[i] = {"version": version, "runs": records}
    return observed
