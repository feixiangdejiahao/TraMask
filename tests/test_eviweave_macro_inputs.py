"""Rust macro tokens remain lexical input candidates, not macro evaluation."""
import json

import pytest

from eviweave.program_relations import program_relations
from eviweave.program_search import program_profile


def analyze(text):
    program = {'path': 'probe.rs', 'text': text}
    profile = program_profile(program)
    return program, profile, program_relations(program, profile)


@pytest.mark.parametrize('opening,closing', [('{','}'), ('[',']'), ('(',')')])
def test_macro_token_tree_payload_reaches_its_consumer_with_exact_ranges(opening, closing):
    literal = 'r#"let state = 0; create().next(() => state += 1);"#'
    macro = 'payload!' + opening + literal + closing
    program, profile, rows = analyze('fn check() { consume(' + macro + '); }')
    row, = rows['consume']
    assert ('input_call', 'create') in row['embedded_relations']
    assert ('input_call', 'next') in row['embedded_relations']
    assert 'create' not in profile['operations'] and 'next' not in profile['operations']
    candidate, = row['macro_input_candidates']
    kind, name, macro_range, literal_range, certainty = candidate
    assert (kind, name, certainty) == ('macro_opaque_input', 'payload', 'expansion_not_interpreted')
    raw = program['text'].encode()
    assert raw[slice(*macro_range)].decode() == macro
    assert raw[slice(*literal_range)].decode() == literal
    assert row['source_ranges'] == (literal_range,)
    assert dict(row['embedded_relation_sources'])[('input_call','create')] == (literal_range,)
    assert 'macro_opaque_input' in repr(row['input_roles'])
    assert rows['payload'][0]['macro_input_candidates'] == row['macro_input_candidates']
    assert program_relations(program, json.loads(json.dumps(profile))) == rows


def test_uninterpreted_macro_can_ignore_its_tokens_without_becoming_identity():
    text = '''macro_rules! discard { ($($tokens:tt)*) => { "not the input" } }
fn check() { consume(discard!(r#"factory();"#)); }
'''
    _, profile, rows = analyze(text)
    row, = rows['consume']
    assert ('input_call', 'factory') in row['embedded_relations']
    assert row['macro_input_candidates'][0][-1] == 'expansion_not_interpreted'
    assert 'macro_opaque_input' in repr(row['input_roles'])
    assert 'factory' not in profile['operations']
    assert 'not the input' not in repr(row['input_roles'])


def test_macro_payload_aliases_do_not_leak_unrelated_literals():
    _, _, rows = analyze('''fn check() {
 let script = first! {r#"create_one();"#};
 let ignored = second! {r#"create_two();"#};
 let alias = script;
 consume(alias);
}''')
    row, = rows['consume']
    assert ('input_call', 'create_one') in row['embedded_relations']
    assert ('input_call', 'create_two') not in row['embedded_relations']
    assert {candidate[1] for candidate in row['macro_input_candidates']} == {'first'}


def test_multiple_nested_token_literals_keep_separate_utf8_byte_ranges():
    literals = ['r##"emit(\'é\');"##', '"other();"']
    text = 'fn check() { consume(outer! { inner!(' + literals[0] + '), ' + literals[1] + ' }); }'
    program, _, rows = analyze(text)
    row, = rows['consume']
    assert len(row['macro_input_candidates']) == 2
    raw = program['text'].encode()
    assert [raw[slice(*c[3])].decode() for c in row['macro_input_candidates']] == literals
    assert ('input_call','emit') in row['embedded_relations']
    assert ('input_call','other') in row['embedded_relations']
    assert all(c[-1] == 'expansion_not_interpreted' for c in row['macro_input_candidates'])


def test_scalar_macro_string_is_retained_without_inventing_program_operations():
    _, _, rows = analyze('fn check() { consume(opaque!("plain")); }')
    row, = rows['consume']
    assert row['source_ranges']
    assert row['macro_input_candidates']
    assert row['embedded_relations'] == ()
