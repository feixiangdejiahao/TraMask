from eviweave.program_ranking import public_guidance
from eviweave.program_search import analyze_programs
from eviweave.uniform_material_selection import project_material_ports
from eviweave.uniform_search import prepare_port_sources
from eviweave.validation_scenarios import ScenarioIndex, order_by_coverage


def index_for(*tests):
    programs = [{"id": str(i), "path": "/app/test_worker.py", "text": text, "agent_eligible": True,
                 "kind": "formal_test", "source": str(i), "ranges": [(0, len(text))], "parts": []}
                for i, text in enumerate(tests)]
    guidance = public_guidance("Use `run`.", "")
    analyses, relations, _ = analyze_programs(programs)
    prepared = prepare_port_sources(programs, analyses, guidance, relation_rows=relations)
    projection = project_material_ports(programs, analyses, guidance, prepared=prepared,
                                        fact_port_binding="source")
    return ScenarioIndex(programs, projection, analyses, {}, {})


def test_joint_change_uses_one_scene_and_local_renames_are_equivalent():
    original = """from worker import run
def test_base():
    output = run({"limit": 10, "strict": False}, {"window": "short"})
    assert output.count == 1
"""
    donor = """from worker import run
def test_donor():
    output = run({"limit": 20, "strict": True}, {"window": "long"})
    assert output.length == 2
"""
    alias = donor.replace("test_donor", "test_alternative").replace("output", "answer")
    index = index_for(original, donor, alias)
    edits = list(index.propose(0, 1))
    inputs, = (e for e in edits if e.witness[0] == "joint_inputs")
    assert inputs.witness[-1] == ("arg0", "arg1")
    assert inputs.after.observation == inputs.before.observation
    assert {e.after for e in edits} == {e.after for e in index.propose(0, 2)}


def test_same_result_read_before_and_after_a_receiver_event_have_distinct_scenes():
    template = """from worker import Pipeline
def test_timing():
    worker = Pipeline()
    output = worker.run()
{operations}
"""
    before = template.format(operations="    assert output.count == 1\n    worker.flush()")
    after = template.format(operations="    worker.flush()\n    assert output.count == 1")
    index = index_for(before, after)
    early, = (s for s, r, _ in index.local(0) if r["api"] == "run")
    late, = (s for s, r, _ in index.local(1) if r["api"] == "run")
    assert early.operation == late.operation
    assert early.conditions == late.conditions
    assert early.observation != late.observation
    assert next(index.propose(0, 1)).after == late


def test_marginal_coverage_skips_duplicate_scene_and_can_reuse_B():
    baseline = """from worker import run
def test_base():
    result = run({"limit": 10})
    assert result.count == 1
"""
    index = index_for(baseline, baseline.replace("10", "20"), baseline.replace("10", "30"))
    old, = (s for s, r, _ in index.local(0) if r["api"] == "worker.run")
    first, = (e.after for e in index.propose(0, 1))
    second, = (e.after for e in index.propose(0, 2))
    offers = [
        {"complete_identity": "duplicate", "B": "another", "bytes": 4},
        {"complete_identity": "first", "B": "shared", "bytes": 3},
        {"complete_identity": "old", "B": "old", "bytes": 2},
        {"complete_identity": "second", "B": "shared", "bytes": 10},
    ]
    mappings = {"duplicate": {first}, "first": {first}, "old": {old}, "second": {second}}
    assert order_by_coverage(offers, mappings, {old}, 2) == ["first", "second"]
