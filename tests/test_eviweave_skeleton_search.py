import json

from eviweave.skeleton_search import search_skeletons


def source(identity, text):
    return {'id': identity, 'path': identity, 'raw': text.encode(),
            'kind': 'file', 'context': 'historical', 'origin': identity}


def agent(source, identity='a'):
    return {'id': identity, 'source': source['id'], 'ranges': [[0, len(source['raw'])]]}


def pairs(result, route):
    return [(result['operations'][result['requests'][binding['request']]['a']],
             result['operations'][bid])
            for binding in result['bindings'] if binding['route'] == route
            for bid, _ in binding['b']]


def canonical_domains(result):
    def operation(identity):
        row = result['operations'][identity]
        return tuple(row[key] for key in ('source', 'start', 'end', 'kind', 'name'))
    return {(operation(result['requests'][binding['request']]['a']), binding['route'], binding['a_slot']):
            {(operation(bid), slot) for bid, slot in binding['b']}
            for binding in result['bindings']}


def test_response_cross_api_observation_uses_same_constructor_provenance():
    a = source('probe.py', 'from httpx import Response\ndef probe():\n r=Response(b"bad")\n r.iter_multipart()\n')
    b = source('test.py', 'from httpx import Response\ndef check():\n other=Response(b"ok")\n assert other.is_closed\n')
    result = search_skeletons([a, b], [agent(a)])
    assert any(left['name'] == 'iter_multipart' and right['name'] == 'is_closed'
               for left, right in pairs(result, 'operation_on'))
    assert any(left['name'] == 'Response' and right['name'] == 'is_closed'
               for left, right in pairs(result, 'consumer_of'))
    # Serialized domains retain concrete source/scope supports and all holes.
    json.dumps(result)
    assert all(binding['holes'] for binding in result['bindings'])


def test_distinct_imported_nodes_are_incompatible_and_bare_node_stays_unknown():
    a = source('probe.ts', 'import {Node} from "first"; const n = new Node(); n.read();')
    b = source('other.ts', 'import {Node} from "second"; const n = new Node(); n.read();')
    c = source('unknown.ts', 'const n = new Node(); n.read();')
    result = search_skeletons([a, b, c], [agent(a)])
    assert not any(right['source'] == 'other.ts' for _, right in pairs(result, 'same_operation'))
    assert not any(right['source'] == 'other.ts' for _, right in pairs(result, 'operation_on'))
    assert any(right['source'] == 'unknown.ts' for _, right in pairs(result, 'same_operation'))
    assert any(request['unknowns'] for request in result['requests'])


def test_internal_operations_and_unresolved_ports_survive_deduplicated_supports():
    a = source('probe.py', 'def check(value):\n return len(str(value))\n')
    result = search_skeletons([a], [agent(a, 'first'), agent(a, 'second')])
    assert {result['operations'][r['a']]['name'] for r in result['requests']} == {'len', 'str'}
    assert all(r['agents'] == ['first', 'second'] for r in result['requests'])
    assert any('carrier_not_established' in row['reasons'] for row in result['unresolved'])
    assert any('exception_binding_not_extracted' in row['reasons'] for row in result['unresolved'])
    assert result['metrics']['operation_agent_supports'] == 4
    assert result['metrics']['seed_supported_operation_pairs'] == 2 * result['metrics']['concrete_operation_pairs']


def test_jsx_named_duplicate_and_spread_ports_are_not_collapsed():
    a = source('probe.tsx', 'import {Node} from "ui"; const node = <Node item={value} item={other} {...props}/>;')
    b = source('other.tsx', 'import {Node} from "ui"; const node = <Node/>;')
    result = search_skeletons([a, b], [agent(a)])
    aop = next(result['operations'][r['a']] for r in result['requests']
               if result['operations'][r['a']]['kind'] == 'jsx_element')
    assert [slot['role'] for slot in aop['slots'] if slot['direction'] == 'input'] == [
        'property:0:item', 'property:1:item', 'spread:2']
    assert any(right['source'] == 'other.tsx' for _, right in pairs(result, 'same_operation'))


def test_typed_go_and_rust_carriers_and_javascript_aliases_match_without_name_closure():
    a = source('probe.go', 'package p\nfunc check(r Response) { r.Parse() }\n')
    b = source('other.go', 'package p\nfunc observe(x Response) { x.Closed() }\n')
    rust_a = source('probe.rs', 'fn check(r: Response) { r.parse(); }\n')
    rust_b = source('other.rs', 'fn observe(x: Response) { x.closed(); }\n')
    js_a = source('probe.js', 'import {Response as R} from "api"; const r=R(); r.parse();')
    js_b = source('other.js', 'import {Response} from "api"; const value=Response(); value.closed();')
    noise = source('noise.py', 'def unrelated(): return 0\n')
    sources = [a, b, rust_a, rust_b, js_a, js_b, noise]
    directed = search_skeletons(sources, [agent(a), agent(rust_a), agent(js_a)])
    eager = search_skeletons(sources, [agent(a), agent(rust_a), agent(js_a)], mode='eager')
    assert any(left['source'] == 'probe.go' and right['source'] == 'other.go'
               for left, right in pairs(directed, 'operation_on'))
    assert any(left['source'] == 'probe.rs' and right['source'] == 'other.rs'
               for left, right in pairs(directed, 'operation_on'))
    assert any(left['source'] == 'probe.js' and right['source'] == 'other.js'
               for left, right in pairs(directed, 'operation_on'))
    def concrete(result):
        return {(left['source'], left['start'], left['end'], right['source'], right['start'], right['end'])
                for route in ('same_operation', 'producer_of', 'consumer_of', 'operation_on', 'registration')
                for left, right in pairs(result, route)}
    assert concrete(directed) == concrete(eager)
    assert directed['metrics']['parsed_contents'] < eager['metrics']['parsed_contents']


def test_same_named_values_in_separate_scopes_keep_distinct_binder_supports():
    a = source('probe.py', '''def outer():
 n=Response()
 def observe(): return n.read()
 return observe
def unrelated():
 n=Other()
 return n.read()
''')
    result = search_skeletons([a], [agent(a)])
    reads = [result['operations'][r['a']] for r in result['requests']
             if result['operations'][r['a']]['name'] == 'read']
    slots = [next(slot for slot in op['slots'] if slot['role'] == 'receiver') for op in reads]
    assert slots[0]['binding']['origins'][0]['scope'] != slots[1]['binding']['origins'][0]['scope']
    assert slots[0]['producers'][0]['name'] == 'Response'
    assert slots[1]['producers'][0]['name'] == 'Other'


def test_parse_failure_is_saved_without_discarding_recovered_operations():
    a = source('broken.py', 'def check(:\n use(value)\n')
    result = search_skeletons([a], [agent(a)])
    assert any(issue['kind'] == 'source_parse_error' for issue in result['issues'])
    assert any(result['operations'][r['a']]['name'] == 'use' for r in result['requests'])


def test_signature_fixed_point_is_independent_of_source_order_when_type_token_already_known():
    a = source('probe.py', 'def check():\n T()\n factory().process()\n')
    method = source('method.py', 'class T:\n def process(self) -> U: return U()\n')
    factory = source('factory.py', 'def factory() -> T: return T()\n')
    donor = source('donor.py', 'def observe(value: U):\n return value.inspect()\n')
    left = search_skeletons([a, method, factory, donor], [agent(a)])
    right = search_skeletons([donor, factory, method, a], [agent(a)])
    for result in (left, right):
        assert any(op_a['name'] == 'process' and op_b['source'] == 'donor.py'
                   for op_a, op_b in pairs(result, 'consumer_of'))
    assert left['metrics']['concrete_operation_pairs'] == right['metrics']['concrete_operation_pairs']


def test_semantic_postings_retain_each_historical_signature_support():
    a = source('probe.py', 'def check():\n value=factory()\n return value.read()\n')
    declaration = 'def factory() -> Response: return Response()\n'
    first = source('first.py', declaration)
    second = source('second.py', declaration)
    b = source('observe.py', 'def check(other: Response):\n return other.closed()\n')
    result = search_skeletons([a, first, second, b], [agent(a)])
    read = next(op for op in result['operations'] if op['source'] == a['id'] and op['name'] == 'read')
    receiver = next(slot for slot in read['slots'] if slot['role'] == 'receiver')
    supports = {row['support'][0] for row in receiver['types'] if row['leaf'] == 'Response'}
    assert supports == {'first.py', 'second.py'}
    assert any(left['name'] == 'read' and right['name'] == 'closed'
               for left, right in pairs(result, 'operation_on'))
    assert result['metrics']['evidence_carriers'] > result['metrics']['semantic_carriers']


def test_selective_expansion_preserves_full_domains_and_evidence_across_languages():
    python = source('probe.py', '''from api import Response
def check():
 response=factory()
 alias=response
 return alias.read()
''')
    factory = source('factory.py', 'from api import Response\ndef factory() -> Response: return Response()\n')
    python_b = source('observe.py', '''from api import Response
def check(response: Response):
 alias=response
 alias=alias
 return alias.closed()
''')
    go = source('probe.go', 'package p\nfunc check(r Response) { r.Parse() }\n')
    go_b = source('observe.go', 'package p\nfunc observe(x Response) { x.Closed() }\n')
    rust = source('probe.rs', 'fn check(r: Response) { r.parse(); }\n')
    rust_b = source('observe.rs', 'fn observe(x: Response) { x.closed(); }\n')
    jsx = source('probe.tsx', 'import {Box} from "ui"; const box=<Box item={value}><Box/></Box>;')
    jsx_b = source('observe.tsx', 'import {Box} from "ui"; const box=<Box {...props}/>;')
    # This source is parsed because its comment mentions a query token. Its
    # unrelated ports need no enrichment to rule out all current A routes.
    noise = source('noise.py', '# Response\ndef ignored():\n value=Unrelated()\n return value.unrelated()\n')
    sources = [python, factory, python_b, go, go_b, rust, rust_b, jsx, jsx_b, noise]
    agents = [agent(row, row['id']) for row in (python, go, rust, jsx)]
    selective = search_skeletons(sources, agents)
    complete = search_skeletons(sources, agents, endpoint_expansion='all')
    assert canonical_domains(selective) == canonical_domains(complete)
    assert selective['operations'] == complete['operations']
    assert selective['requests'] == complete['requests']
    assert selective['unresolved'] == complete['unresolved']
    assert selective['issues'] == complete['issues']
    assert selective['metrics']['expanded_operations'] < complete['metrics']['expanded_operations']
    assert complete['metrics']['operations_not_expanded'] == 0
    assert all(row['source'] != 'noise.py' for row in selective['operations'])


def test_selective_bounds_include_later_shadowed_assignments_and_ancestor_aliases():
    a = source('probe.py', 'def check(value: Response):\n return value.read()\n')
    b = source('observe.py', '''root=Response()
def outer():
 alias=root
 def nested():
  alias.closed()
  alias=Other()
 return nested
''')
    selective = search_skeletons([a, b], [agent(a)])
    complete = search_skeletons([a, b], [agent(a)], endpoint_expansion='all')
    assert canonical_domains(selective) == canonical_domains(complete)
    assert any(right['source'] == b['id'] and right['name'] == 'closed'
               for _, right in pairs(selective, 'operation_on'))


def test_registration_counterparts_expand_without_shared_value_carriers():
    a = source('probe.py', 'program="check()"\n')
    registration = source('registry.py', 'register("check", handle)\n')
    callback = source('callback.py', 'def handle(): return unrelated()\n')
    sources = [a, registration, callback]
    selective = search_skeletons(sources, [agent(a)])
    complete = search_skeletons(sources, [agent(a)], endpoint_expansion='all')
    assert canonical_domains(selective) == canonical_domains(complete)
    assert any(left['name'] == 'check' and right['source'] == callback['id'] and right['name'] == 'handle'
               for left, right in pairs(selective, 'registration'))
    assert selective['operations'] == complete['operations']
