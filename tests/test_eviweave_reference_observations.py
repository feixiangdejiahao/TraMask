from textwrap import dedent

import pytest

from eviweave.reference_observations import reference_observation_pairs


def program(name, source, *, method=False):
    pieces = ['from ledger import inspect as view', dedent(source).strip()]
    if method:
        pieces[-1] = '\n'.join('    ' + line for line in pieces[-1].splitlines())
    # Recovery may carry nonadjacent imports and a class method from the same file.
    ranges = [[10, 10 + len(pieces[0].encode())], [400, 400 + len(pieces[1].encode())]]
    return {'id': name, 'path': 'cases/test_source.py', 'name': ('Case::' if method else '') + 'probe',
            'kind': 'formal_test', 'ranges': ranges, 'text': '\n'.join(pieces)}


HOST = '''
def probe(writer, prefix):
    location = prefix / 'entry'
    opened = writer.begin(f'[{location}]')
    finished = writer.finish()
    record = view(finished)
'''
DONOR = '''
def probe(writer, prefix, other, stand_in):
    target = prefix / 'entry'
    started = writer.begin(f'{target}')
    assert started == str(prefix / 'entry.txt')
    ended = writer.finish()
    assert ended == started
    record = view(ended)
'''


def test_independent_input_can_replace_consumed_return_and_preserves_receipts():
    a, b = program('a', HOST), program('b', DONOR, method=True)
    pairs, unresolved = reference_observation_pairs([b, a], {'a'})
    assert not unresolved
    (pair,) = pairs
    assert (pair['A'], pair['B']) == ('a', 'b')
    (relation,) = pair['relations']
    assert relation['consumer'] == ('ledger', 'inspect')
    assert relation['A_path']['input_shape'] != relation['B_path']['input_shape']

    def body(part, span):
        return part['text'].encode()[slice(*span)].decode()

    route = relation['B_path']
    (proof,) = route['independent']
    assert body(b, route['consumed_argument']) == 'ended'
    assert body(b, proof['reference']) == "str(prefix / 'entry.txt')"
    assert [body(b, s) for s in route['input_definitions']] == ["target = prefix / 'entry'"]
    assert [body(b, s) for s in proof['reference_roots']] == ['prefix']
    assert [body(b, s) for s in proof['output_equalities']] == ['ended == started']


@pytest.mark.parametrize(('before', 'after'), [
    ('str(prefix /', 'str(other /'),
    ('str(prefix /', 'str(started + prefix /'),
    ('ended == started', 'ended != started'),
    ('ended == started', 'ended == stand_in'),
    ('writer.finish()', 'stand_in.finish()'),
    ('ended = writer.finish()', 'writer = stand_in\n    ended = writer.finish()'),
    ('view(ended)', 'view(stand_in)'),
    ('view(ended)', 'view = stand_in\n    record = view(ended)'),
    ('record = view(ended)', 'record = view(stand_in, ended)'),
])
def test_different_value_receiver_time_and_consumer_slot_do_not_bind(before, after):
    b = program('b', DONOR.replace(before, after))
    assert reference_observation_pairs([program('a', HOST), b], {'a'}) == ([], [])


def test_joins_on_import_identity_and_requires_a_distinct_input_context():
    a, b = program('a', HOST), program('b', DONOR)
    other = dict(b, text=b['text'].replace('ledger', 'other_'))
    same = program('a', HOST.replace("f'[{location}]'", "f'{location}'"))
    for host, donor in [(a, other), (same, b), (a, program('b', DONOR.replace('assert ended == started', 'pass')))]:
        assert reference_observation_pairs([host, donor], {'a'}) == ([], [])


def test_parse_failure_keeps_primary_material_identity():
    a, b = program('a', HOST), program('b', DONOR.replace('assert ended == started', 'assert ended = started'))
    pairs, unresolved = reference_observation_pairs([a, b], {'a'})
    assert not pairs
    assert unresolved == [{'program': 'b', 'reason': 'primary_python_syntax_error', 'line': 7}]
