"""Compare a selected early read and a different input under the same trace requirements.

The two Python bodies are hand-written. The fixture logs its own public events
so the requested timing can be checked independently of the path recorder.
"""

import argparse
import subprocess
import sys
from pathlib import Path

from eviweave.artifacts import write_json
from eviweave.combination_guidance import writer_input
from eviweave.operation_contexts import operation_sites
from eviweave.path_selection import select
from eviweave.path_trace import assess_delivery, instrument_rows, trace_requirements
from eviweave.probe import (
    parse_graft_observations,
    select_probe_event,
    wrap_stage3_atomic_test,
)
from eviweave.program_search import program_profile

ISSUE = "The payload must be visible before the next tick."
FIXTURE = """class Machine:
    def __init__(self, seed=0):
        self.seed = seed

    def start(self):
        print("MACHINE start", self.seed)
        self.status = "ready"

    def advance(self):
        print("MACHINE advance")
        self.status = "done"

    @property
    def payload(self):
        print("MACHINE payload", self.status)
        return self.seed + int(self.status == "done")
"""

HOST = """from pkg import Machine
m = Machine()
m.start()
print(m.status)
m.advance()
print(m.status)
"""
DONOR = """from pkg import Machine
m = Machine()
m.start()
m.advance()
print(m.status, m.payload)
"""

EARLY_READ = """def observe(changed, point):
    m = Machine()
    point("input", m, m.seed)
    point.run("operation", m, lambda: point.invoke(m, "start"))

    def snapshot():
        result = {"initial": m.status}
        if changed:
            result["early"] = m.payload
        m.advance()
        result["late"] = [m.status, m.payload]
        return result

    return point.run("read", m, snapshot)
"""
OTHER_INPUT = """def observe(changed, point):
    m = Machine(5 if changed else 0)
    point("input", m, m.seed)
    point.run("operation", m, lambda: point.invoke(m, "start"))
    return point.run("read", m, lambda: m.status)
"""


def freeze(out):
    programs = [
        {
            "id": name,
            "name": name,
            "path": name + ".py",
            "source": name,
            "text": text,
            "ranges": [[0, len(text.encode())]],
            "parts": [],
            "agent_eligible": True,
            "kind": "direct_script",
        }
        for name, text in (("host", HOST), ("donor", DONOR))
    ]
    uses = [dict(p, label=f"U{i}") for i, p in enumerate(programs, 1)]
    workspace = {"uses": uses, "indices": [0, 1], "neighbors": []}
    sites = [operation_sites(program_profile(p)) for p in programs]
    issues = []
    (choice,) = select(
        workspace, programs, sites, [], ISSUE, [], issues=issues, observed={}
    )
    assert choice["path"]["slot"] == "observe payload"
    requirements = trace_requirements(choice["path"])
    system, prompt = writer_input(
        uses, choice, "test_machine.py", "pytest", witness=True
    )
    write_json(
        out / "inputs.json",
        {
            "issue": ISSUE,
            "uses": uses,
            "choice": choice,
            "requirements": requirements,
            "issues": issues,
        },
    )
    write_json(out / "question.json", {"system": system, "text": prompt})
    return requirements


def run(out, name, body, requirements):
    folder = out / name
    folder.mkdir()
    spec = {"imports": "from pkg import Machine", "body": body}
    write_json(folder / "author.json", spec)
    probe = wrap_stage3_atomic_test(
        instrument_rows(spec, "test_machine.py", requirements),
        slot_dest="test_machine.py",
        slot_cmd="pytest",
        check_submission=True,
    )
    assert probe["ok"], probe
    (folder / "test_machine.py").write_text(probe["code"])
    command = [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "-qs",
        "-p",
        "no:cacheprovider",
        f"{name}/test_machine.py",
    ]
    write_json(folder / "command.json", command)
    with (folder / "execution.log").open("x") as stream:
        result = subprocess.run(
            command, cwd=out, stdout=stream, stderr=subprocess.STDOUT, check=False
        )
    log = (folder / "execution.log").read_text()
    event, status, _ = select_probe_event(
        {
            "status": "completed",
            "returncode": result.returncode,
            "arms": parse_graft_observations(log),
        }
    )
    trace = assess_delivery(log, status, event, requirements)
    write_json(folder / "trace.json", trace)
    return {
        "code": result.returncode,
        "status": status,
        "event": event,
        "fixture_events": [s for s in log.splitlines() if s.startswith("MACHINE ")],
        "reached": trace["reached"],
        "issues": trace["issues"],
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    out = parser.parse_args().out
    out.mkdir(parents=True)
    (out / "pkg.py").write_text(FIXTURE)
    required = freeze(out)
    results = {}
    for name, body in (("early_read", EARLY_READ), ("other_input", OTHER_INPUT)):
        row = results[name] = run(out, name, body, required)
        print(name, row["status"], row["reached"], row["issues"])
    write_json(out / "summary.json", results)
