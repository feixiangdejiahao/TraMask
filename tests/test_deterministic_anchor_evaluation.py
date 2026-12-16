"""Evaluation must preserve donor identity and distinguish data from code."""
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from evaluate_deterministic_anchors import align
from audit_deterministic_anchor_donors import cited_sources, source
from eviweave.anchors import _parser
from run_slicing_pilot import token_ranges


def test_nested_test_owns_quotation_instead_of_surrounding_suite():
    raw = b'describe("suite", () => { test("a", () => { a.send() }); test("b", () => { b.check() }); });'
    item = source('H:1', 'test.ts', raw)
    _, owners = align({'code': 'b.check()'}, [item])
    texts = [raw[start:end] for _, start, end in owners]
    assert texts == [b'test("b", () => { b.check() })']


def test_equal_short_quote_does_not_identify_a_different_donor_function():
    first = source('H:1', 'x.py', b'def first():\n    setup_a()\n    assert x.closed\n')
    second = source('H:2', 'x.py', b'def second():\n    setup_b()\n    assert x.closed\n')
    _, a = align({'code': 'assert x.closed'}, [first])
    _, b = align({'code': 'assert x.closed'}, [second])
    hashes_a = {hashlib.sha256(first['raw'][s:e]).hexdigest() for _, s, e in a}
    hashes_b = {hashlib.sha256(second['raw'][s:e]).hexdigest() for _, s, e in b}
    assert hashes_a.isdisjoint(hashes_b)


def test_original_definition_action_controls_gold_source():
    item = {'code_span': {'kind': 'exact_command_span', 'command_action': 's7_c0'}}
    writes = [{'action_id': 's7_c0', 'path': 'x.py', 'content': 'original()\n'},
              {'action_id': 's8_c0', 'path': 'x.py', 'content': 'different()\n'}]
    donors, _ = cited_sources(item, {}, {}, writes, [])
    assert [d['raw'] for d in donors] == [b'original()\n']


def test_recorded_state_is_not_recovered_via_equal_code_literal():
    item = {'code_span': {'kind': 'recorded_output_substring'},
            'fragment_content_kind': 'recorded_state_data'}
    donors, status = cited_sources(item, {}, {}, [], [])
    assert donors == [] and status == 'recorded_state_data'


def test_slicing_coverage_checks_text_between_string_escape_children():
    raw=b's = "hello     world\\nbye"\n'
    a=raw.index(b'hello');b=a+len(b'hello     world')
    root=_parser('.py').parse(raw).root_node
    assert token_ranges(root,a,b)==[[a,b]]
    assert token_ranges(root,a,b,core=True)==[[a,b]]


def test_slicing_core_score_keeps_comments_but_separates_function_docstrings():
    raw=b'def check():\n    """Description."""\n    # nosec-begin\n    run()\n'
    root=_parser('.py').parse(raw).root_node
    ranges=token_ranges(root,0,len(raw),core=True)
    kept=b''.join(raw[a:b] for a,b in ranges)
    assert b'# nosec-begin' in kept and b'Description' not in kept
