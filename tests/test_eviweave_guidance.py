from eviweave.guidance import (add_operation, empty_operations, rank_material_groups, bounded_material_payload,
                               select_packet_candidates,
                               task_terms, text_features)
from eviweave.skeleton_search import search_skeletons


def parsed_features(raw):
    sources = [{'id': 's', 'path': 'test_converter.py', 'context': 's', 'raw': raw}]
    result = search_skeletons(sources, [{'id': 0, 'source': 's', 'ranges': [[0, len(raw)]]}])
    operations = empty_operations()
    for operation in result['operations']:
        add_operation(operations, operation)
    return text_features(raw, operations, path='test_converter.py', authored=True, creators=[])


def test_same_operation_input_contrast_precedes_exact_copy():
    a = parsed_features(b'from cattrs import Converter\nc = Converter()\nr = c.structure({"a": 1}, D)\n')
    changed = parsed_features(b'from cattrs import Converter\nc = Converter()\nr = c.structure({"a": "bad"}, D)\n')
    ranked = rank_material_groups({0: a}, {0: a, 1: changed}, {0: 3}, task_terms('Converter structure'))
    best = ranked['rankings']['task_contrast'][0]
    assert best['b_units'] == [1]
    assert best['features']['concrete_api_overlap'] > 0
    assert best['features']['contrast'] > 0


def test_shared_text_group_preserves_non_cartesian_domains():
    feature = parsed_features(b'from cattrs import Converter\nc = Converter()\n')
    ranked = rank_material_groups({0: feature, 1: feature}, {0: feature, 1: feature},
                                  {0: 1, 1: 2}, task_terms('Converter'))
    assert ranked['group_count'] == 1
    item = ranked['rankings']['task_contrast'][0]
    assert item['b_units'] == [0, 1]
    assert item['members'] == [[0, '1'], [1, '2']]
    assert sum(int(bits, 16).bit_count() for _, bits in item['members']) == 2


def test_unknown_generic_harness_remains_rankable_without_correspondence_bonus():
    a = parsed_features(b'from cattrs import Converter\nc = Converter()\nc.structure({"a": 1}, D)\n')
    generic = parsed_features(b'print("different")\n')
    ranked = rank_material_groups({0: a}, {0: generic}, {0: 1}, task_terms('Converter structure'))
    item = ranked['rankings']['structural'][0]
    assert item['members'] == [[0, '1']]
    assert item['features']['same_api'] == []
    assert item['features']['contrast'] == 0


def test_bounded_payload_preserves_actual_utf8_coordinates_and_whole_short_b():
    raw = ('注释 = 1\n' + 'assert object.value == 1\n' * 1000).encode()
    payload = bounded_material_payload([{'source': 'a', 'start': 27, 'raw': raw}],
        'b', b'assert received.value == 2\n', 41, task_terms('value received'), budget=2500)
    assert payload['code_chars'] <= 2500
    assert payload['whole_B_unit_shown']
    assert payload['available_chars'] > payload['code_chars']
    for snippet in payload['snippets']:
        offset = 27 if snippet['source'] == 'a' else 41
        original = raw if snippet['source'] == 'a' else b'assert received.value == 2\n'
        start, end = snippet['bytes']
        assert original[start-offset:end-offset] == snippet['text'].encode()


def test_concrete_packet_selection_cannot_borrow_an_inadmitted_richer_context():
    rich = parsed_features(b'from cattrs import Converter\nc = Converter()\nr = c.structure({"a": 1}, D)\nassert r.value\n')
    minimal = parsed_features(b'print("available")\n')
    route = {'b_units': [0], 'b_identity': 'body', 'features': {'task_contrast': 3}}
    queue = select_packet_candidates([route], {0: 0, 1: 1}, {0: rich, 1: minimal},
                                     {0: rich}, task_terms('Converter structure'))
    assert queue[0]['selected_packet'] == 1
    assert queue[0]['selected_b_unit'] == 0
    assert queue[0]['routing_candidate_packets'] == 1
