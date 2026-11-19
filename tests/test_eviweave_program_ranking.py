from copy import deepcopy

from eviweave.program_ranking import (
    _coverage_group,
    _terms,
    pair_guidance,
    prepare_program_guidance,
    public_guidance,
    rank_program_pairs,
)
from eviweave.program_search import program_profile


def program(name, code):
    return {"name": name, "text": "package p\n" + code, "path": "example.go"}


def test_public_guidance_uses_changed_declarations_not_patch_local_words():
    guidance = public_guidance(
        "Callable closures assigned to another instance keep isolated captures.",
        "--- a/run.go\n+++ b/run.go\n@@ -1 +1 @@\n"
        "+func (c *Compiled) Assign(value Object) {\n+ temporary := unrelatedName\n",
    )
    assert "Assign" in guidance["api_names"]
    assert "unrelatedName" not in guidance["api_names"]
    assert "assign" in guidance["terms"]


def test_short_public_identifiers_survive_common_word_filtering():
    guidance = public_guidance('Expose `io`, `fs` and `fr` identifiers in the interface.', '')
    assert {"io", "fs", "fr"} <= guidance["terms"]
    assert {"io", "fs", "fr"} <= _terms("io fs fr")
    assert not _terms("in on if as by to of or")
    assert "fr" in _terms("1fr 2fr")


def test_unquoted_object_method_is_a_public_guidance_root():
    guidance = public_guidance('stopSession finishes the session.', '''+++ b/client.js
@@ -1 +1 @@
+  stopSession: function() {
+    unrelatedLocal = 7;
''')
    assert 'stopSession' in guidance['api_names']
    assert 'stopSession' in guidance['operation_contract']['operation_names']
    assert 'unrelatedLocal' not in guidance['api_names']


def test_object_method_repair_does_not_broaden_other_lexical_roots():
    guidance = public_guidance('Sessions can be stopped. Results are loaded.', '''+++ b/client.js
@@ -1 +1 @@
-  stopSession: function() {
+++ b/api.rs
@@ -1 +1 @@
+  fn load_results() {
''')
    assert 'stopSession' not in guidance['api_names']
    assert 'load_results' not in guidance['api_names']


def test_clause_requires_contributions_from_both_concrete_programs():
    source = program("CloneClosure", "func check(){ Run(`make := func() { n := 0; return func() { n += 1; return n } }; make()`) }")
    assigned = program("Assignment", "func check(){ Run(`a := 0; f := func() { a = 2; return a }; f()`) }")
    variadic = program("Variadic", "func check(){ Run(`f := func(args...) { return args }; f(1, 2)`) }")
    guidance = public_guidance("Closure captures assigned between instances remain isolated.", "")
    programs = [source, assigned, variadic]
    profiles = [program_profile(p) for p in programs]
    prepared, weights = prepare_program_guidance(programs, profiles, guidance)
    assignment = pair_guidance(prepared[0], prepared[1], ["Run"], guidance, weights)
    other = pair_guidance(prepared[0], prepared[2], ["Run"], guidance, weights)
    assert assignment["cells"]
    assert assignment["priority"] > other["priority"]
    assert any("assign" in row["B_terms"] for row in assignment["matches"])


def test_ranking_keeps_exact_profiles_and_emits_only_actual_pair_indices():
    programs = [
        program("Capture", "func check(){ Run(`f := func() { n := 0; return func() { n += 1; return n } }`) }"),
        program("Assignment", "func check(){ Run(`f := func() { a := 0; a = 2; return a }`) }"),
        program("Variadic", "func check(){ Run(`f := func(args...) { return args }`) }"),
    ]
    profiles = [program_profile(p) for p in programs]
    original = deepcopy(profiles)
    pairs = [
        {"a": 0, "b": 2, "common": ["Run"], "bits": 1, "bytes": 1},
        {"a": 0, "b": 1, "common": ["Run"], "bits": 2, "bytes": 2},
    ]
    result = rank_program_pairs(programs, profiles, pairs,
                                public_guidance("Captured closures preserve assignment isolation.", ""),
                                budget=1)
    assert result["choices"] == [(1, 1)]
    assert profiles == original
    assert "opaque_input" in repr(profiles)
    assert result["public_relation_cells"] > 0


def test_no_public_joint_relation_uses_remaining_raw_factor_budget():
    programs = [program("First", "func check(){ Run(1) }"),
                program("Second", "func check(){ Run(2) }")]
    profiles = [program_profile(p) for p in programs]
    pairs = [{"a": 0, "b": 1, "common": ["Run"], "bits": 3, "bytes": 2}]
    result = rank_program_pairs(programs, profiles, pairs,
                                public_guidance("Unrelated network capability.", ""), budget=1)
    assert result["choices"] == [(0, 2)]
    assert not result["evidence"][0]["matches"]


def test_public_target_context_follows_input_recipe_not_every_host_operation():
    source = program("CloneClosure", "func check(){ src := Run(`make := func() { n := 0; return func() { n += 1 } }`); "
                     "clone := src.Clone(); ProjectLog(42); _ = clone }")
    guidance = public_guidance("Cloned closures preserve captured locals.",
                               "--- a/compiled.go\n+++ b/compiled.go\n+func (c *Compiled) Clone() {}")
    profile = program_profile(source)
    prepared, _ = prepare_program_guidance([source], [profile], guidance)
    operations = prepared[0]["operations"]
    bridges = operations["Run"][0]["target_bridges"]
    assert {row["target"] for row in bridges} == {"Clone"}
    assert bridges[0]["basis"] == "target_input_recipe"
    assert not operations["ProjectLog"][0]["target_bridges"]


def test_patch_test_declarations_do_not_become_production_targets():
    guidance = public_guidance("Callable closures keep isolated captures. `Call` is public.",
                               "--- a/call_test.go\n+++ b/call_test.go\n"
                               "+func TestClosure() {}\n+func closureHelper() {}\n"
                               "--- a/compiled.go\n+++ b/compiled.go\n+func (c *Compiled) Call() {}")
    assert guidance["api_names"] == {"Call"}
    assert guidance["changed_declarations"] == {"Call"}


def test_reverse_host_is_not_covered_by_a_selected_direction():
    programs = [program("One", "func check(){ Run(1) }"),
                program("Two", "func check(){ Run(2) }")]
    profiles = [program_profile(p) for p in programs]
    pairs = [{"a": 0, "b": 1, "common": ["Run"], "bits": 1, "bytes": 2},
             {"a": 1, "b": 0, "common": ["Run"], "bits": 2, "bytes": 2}]
    result = rank_program_pairs(programs, profiles, pairs,
                                public_guidance("Unrelated network capability.", ""), budget=2)
    assert len(result["choices"]) == 1
    assert result["covered"] == 1
    assert result["evidence"][0]["covered_search_directions"] == [0]


def test_concrete_shared_local_capture_cell_keeps_its_own_literal_ranges():
    source = program("CloneClosure", "func check(){ c := Run(`make := func() { n := 0; return func() { n += 1; return n } }`); c.Clone() }")
    donor = program("SharedCapture", "func check(){ Run(`make := func() { n := 0; return [func() { n += 1; return n }, func() { return n }] }; make()`); "
                    "Other(`unrelated := 3`) }")
    guidance = public_guidance("Cloned closures preserve captured locals.",
                               "--- a/compiled.go\n+++ b/compiled.go\n+func (c *Compiled) Clone() {}")
    profiles = [program_profile(p) for p in [source, donor]]
    prepared, weights = prepare_program_guidance([source, donor], profiles, guidance)
    feature = pair_guidance(prepared[0], prepared[1], ["Run"], guidance, weights)
    fact = ("capture_cell_candidate", "local", "shared", ("read", "write"))
    assert any(key[3] == "concrete_relation" and key[5] == fact for key in feature["cells"])
    supports = [support for match in feature["matches"] for support in match["concrete_relation_support"]
                if support["fact"] == fact]
    assert supports
    for support in supports:
        assert support["direction"] == "B_embedded_A_context"
        assert len(support["source_ranges"]) == 1
        start, end = support["source_ranges"][0]
        assert donor["text"].encode()[start:end].startswith(b"`make := func()")


def test_target_bridge_matches_actual_provider_call_not_same_api_other_profile():
    source = program("Clone", "func check(){ first := Run(1); first.Clone(); second := Run(2); _ = second }")
    guidance = public_guidance("Cloned instances preserve isolated state.",
                               "--- a/compiled.go\n+++ b/compiled.go\n+func (c *Compiled) Clone() {}")
    prepared, _ = prepare_program_guidance([source], [program_profile(source)], guidance)
    seen = {}
    raw = source["text"].encode()
    for row in prepared[0]["operations"]["Run"]:
        for start, end in row["roles"]["operation_ranges"]:
            seen[raw[start:end].decode()] = row["target_bridges"]
    assert len(seen["Run(1)"]) == 1
    assert seen["Run(1)"][0]["basis"] == "target_input_recipe"
    assert seen["Run(1)"][0]["provider_ranges"]
    assert not seen["Run(2)"]


def test_public_embedded_call_is_a_source_ingredient_distinct_from_host_conversion():
    source = program("Catch", 'func check(){ out := Run(`try { throw(42) } catch e { e }`); Observe(out) }')
    embedded = program("Convert", 'func check(){ out := Run(`string(5)`); Observe(out) }')
    host = program("Convert", 'func check(){ out := Run(string(value)); Observe(out) }')
    guidance = public_guidance('Caught `throw(value)` preserves its exact message through string conversion.', '')
    analyses = [program_profile(p) for p in [source, embedded, host]]
    prepared, weights = prepare_program_guidance([source, embedded, host], analyses, guidance)
    feature = pair_guidance(prepared[0], prepared[1], ["Run"], guidance, weights)
    cross = [support for match in feature["matches"] for support in match["cross_input_relation_support"]]
    assert any(support["B_fact"] == ("input_call", "string") for support in cross)
    embedded_facts = set().union(*(set(row["clause_facts"][0]) for row in prepared[1]["operations"]["Run"]))
    host_facts = set().union(*(set(row["clause_facts"][0]) for row in prepared[2]["operations"]["Run"]))
    assert ("input_call", "string") in embedded_facts
    assert ("input_call", "string") not in host_facts
    assert ("host_provider", "string") in host_facts


def test_host_provider_panic_stays_with_its_actual_input_profile():
    source = program("Transport", 'func check(){ first := Run(func(){ panic("boom") }); second := Run(1); _ = first; _ = second }')
    guidance = public_guidance('Handle runtime panics through `errtype(e)`.', '')
    prepared, _ = prepare_program_guidance([source], [program_profile(source)], guidance)
    raw = source["text"].encode()
    seen = {}
    for row in prepared[0]["operations"]["Run"]:
        for start, end in row["roles"]["operation_ranges"]:
            seen[raw[start:end].decode()] = row["fact_sources"]
    assert ("host_provider", "panic") in seen['Run(func(){ panic("boom") })']
    assert ("host_provider", "panic") not in seen['Run(1)']
    for start, end in seen['Run(func(){ panic("boom") })'][("host_provider", "panic")]:
        assert raw[start:end] == b'panic("boom")'


def test_observer_atoms_share_assertion_detail_without_changing_original_profiles():
    def observed(expected):
        return program("ObserveCapture", 'import "github.com/stretchr/testify/require"\n'
                       'func check(){ out := Run(`make := func() { n := 0; return func() { n += 1; return n } }`); '
                       'require.Equal(t, "' + expected + '", out) }')
    programs = [observed("first"), observed("second")]
    analyses = [program_profile(p) for p in programs]
    prepared, _ = prepare_program_guidance(programs, analyses, public_guidance('Captured closures preserve state.', ''))
    assert analyses[0]["operations"]["Run"] != analyses[1]["operations"]["Run"]
    assert prepared[0]["operations"]["Run"][0]["context_atoms"] == prepared[1]["operations"]["Run"][0]["context_atoms"]


def test_source_ingredients_can_join_across_public_clauses_without_namespace_merging():
    producer = program("Producer", 'func check(){ out := Run(func(){ panic("boom") }); Observe(out) }')
    classifier = program("Classifier", 'func check(){ out := Run(`try { 1 + s } catch e { errtype(e) }`); Observe(out) }')
    guidance = public_guidance('Runtime panics must be handled.\nUse `errtype(e)` to classify caught errors.', '')
    analyses = [program_profile(p) for p in [producer, classifier]]
    prepared, weights = prepare_program_guidance([producer, classifier], analyses, guidance)
    feature = pair_guidance(prepared[0], prepared[1], ["Run"], guidance, weights)
    supports = [row for match in feature["matches"] for row in match["cross_input_relation_support"]
                if row["A_fact"] == ("host_provider", "panic") and row["B_fact"] == ("input_call", "errtype")]
    assert supports
    assert supports[0]["A_clauses"] == (0,)
    assert supports[0]["B_clauses"] == (1,)
    assert supports[0]["A_source_ranges"]
    assert supports[0]["B_source_ranges"]
    compact = pair_guidance(prepared[0], prepared[1], ["Run"], guidance, weights, collect_evidence=False)
    assert compact["cells"] == feature["cells"]
    assert compact["priority"] == feature["priority"]
    assert compact["matches"] == []


def test_controlled_receiver_setup_pairs_with_opposite_historical_text_category():
    setup = program("Retention", 'import "strings"\nfunc check(){ db := Open(); '
                    'for i := 0; i < retention+10; i++ { db.Set(key, value, Sync) }; '
                    'err := db.WaitForJobDurability(1); if !strings.Contains(err.Error(), "expired") { panic(err) } }')
    category = program("Unknown", 'import "strings"\nfunc check(){ db := Open(); '
                       'err := db.WaitForJobDurability(0); if !strings.Contains(err.Error(), "unknown") { panic(err) } }')
    guidance = public_guidance('`WaitForJobDurability(job)` retains a bounded retention history. Unknown or expired jobs return errors.',
                               '--- a/db.go\n+++ b/db.go\n+func (d *DB) WaitForJobDurability(job uint64) error {}')
    analyses = [program_profile(p) for p in [setup, category]]
    prepared, weights = prepare_program_guidance([setup, category], analyses, guidance)
    feature = pair_guidance(prepared[0], prepared[1], ["WaitForJobDurability"], guidance, weights)
    wanted = [cell for cell in feature["cells"] if cell[3] == "concrete_relation"
              and cell[4] == "A_controlled_setup_B_context"
              and cell[5][0] == "controlled_setup"
              and cell[6] == ("historical_text_predicate", "contains", '"unknown"')]
    assert wanted
    supports = [row for match in feature["matches"] for row in match["concrete_relation_support"]
                if row["fact"][0] == "controlled_setup"]
    assert supports
    for row in supports:
        for start, end in row["source_ranges"]:
            assert setup["text"].encode()[start:end] == b'db.Set(key, value, Sync)'
    assert not any(fact[0] == "controlled_setup" for row in prepared[0]["operations"]["Open"]
                   for fact in row["public_facts"])


def test_capture_scope_categories_have_distinct_coverage_groups():
    global_capture = program("Global", 'func check(){ Run(`n := 0; f := func(){ n += 1; return n }; g := func(){ return n }`) }')
    local_capture = program("Local", 'func check(){ Run(`make := func(){ n := 0; return [func(){ n += 1; return n }, func(){ return n }] }; make()`) }')
    observer = program("Observer", 'func check(){ out := Run(1); Observe(out) }')
    guidance = public_guidance('Captured locals and globals have an observer.', '')
    programs = [global_capture, local_capture, observer]
    prepared, weights = prepare_program_guidance(programs, [program_profile(p) for p in programs], guidance)
    cells = []
    for source in prepared[:2]:
        feature = pair_guidance(source, prepared[2], ["Run"], guidance, weights)
        cells.append(next(cell for cell in feature["cells"] if cell[3] == "concrete_relation"
                          and cell[4] == "A_embedded_B_context"
                          and cell[5][0] == "capture_cell_candidate"
                          and cell[5][2:] == ("shared", ("read", "write"))))
    assert {cell[5][1] for cell in cells} == {"local", "global"}
    assert _coverage_group(cells[0]) != _coverage_group(cells[1])


def test_owned_field_and_dispatch_conditions_join_without_patch_named_constructor():
    source = {"name": "StopOutput", "path": "source.js", "text": """
function probe() {
  const unused = {bail_on_test_failure: 99};
  const config = {bail_on_test_failure: 1};
  const instance = new Carrier({config: config}, stream);
  instance.finish();
}
"""}
    donor = {"name": "FileOutput", "path": "donor.js", "text": """
function probe() {
  const config = {get: function(key) {
    switch (key) { case 'reporter': return 'tap'; }
  }};
  const instance = new Carrier({config: config}, stream, path);
  instance.finish();
}
"""}
    guidance = public_guidance("bail_on_test_failure stops reporter output. The reporter can use tap and a file path.", "")
    analyses = [program_profile(p) for p in [source, donor]]
    prepared, weights = prepare_program_guidance([source, donor], analyses, guidance)
    field = ("field_choice", "bail_on_test_failure", ("number", "1"))
    unrelated = ("field_choice", "bail_on_test_failure", ("number", "99"))
    dispatch = ("dispatch_choice", ("string", "reporter"), ("string", "tap"))
    assert not guidance["api_names"]
    assert field in prepared[0]["operations"]["Carrier"][0]["public_facts"]
    assert unrelated not in prepared[0]["operations"]["Carrier"][0]["public_facts"]
    assert dispatch in prepared[1]["operations"]["Carrier"][0]["public_facts"]
    feature = pair_guidance(prepared[0], prepared[1], ["Carrier"], guidance, weights)
    supports = [row for match in feature["matches"] for row in match["cross_input_relation_support"]
                if row["A_fact"] == field and row["B_fact"] == dispatch]
    assert supports
    for start, end in supports[0]["A_source_ranges"]:
        assert source["text"].encode()[start:end] == b'bail_on_test_failure: 1'
    for start, end in supports[0]["B_source_ranges"]:
        assert donor["text"].encode()[start:end].startswith(b"case 'reporter': return 'tap';")
    assert any(cell[4] == "A_input_condition_B_context" for cell in feature["cells"])
