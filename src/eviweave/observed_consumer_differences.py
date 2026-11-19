"""Locate an already consumed result and material offering a second projection."""

import json
import re
from collections import Counter, defaultdict
from hashlib import sha256

from .anchors import _parser
from .material_io import material_bytes
from .pre_slice import covered
from .program_bindings import FUNCTIONS, GoBindings
from .source_parameter_relations import _nodes
from .validation_programs import _merge_ranges

TEMPLATE_ACTION = re.compile(r'\s*\{\{\s*([\w]+)((?:\s+(?:[+-]?\d+|"(?:\\.|[^"\\])*"))+)\s*\}\}\s*')


def _field(n, key):
    return n.child_by_field_name(key)


def _spelling(n):
    return n.text.decode()


def _span(n):
    return [n.start_byte, n.end_byte]


def _method_call(n):
    if n.type != 'call_expression':
        return None, ''
    sel = _field(n, 'function')
    if sel.type != 'selector_expression':
        return None, ''
    return _field(sel, 'operand'), _spelling(_field(sel, 'field'))


def _args(n):
    return _field(n, 'arguments').named_children


def _first_return_values(fn):
    found = []
    todo = [_field(fn, 'body')]
    while todo:
        node = todo.pop()
        if node.type == 'return_statement' and node.named_children:
            found.append(node.named_children[0].named_children[0])
        elif node.type != 'func_literal':
            todo.extend(reversed(node.named_children))
    return found


def _receiver_field(source, expr, receiver):
    if receiver is None or expr.type != 'selector_expression':
        return None
    operand = _field(expr, 'operand')
    if operand.type == 'identifier' and source.key(operand) == source.key(receiver, True):
        return _spelling(_field(expr, 'field'))


class _GoSource:
    def __init__(self, record):
        self.raw = record['text'].encode()
        self.root = _parser('.go').parse(self.raw).root_node
        self.bindings = GoBindings(self.raw, self.root)
        self.by_owner = {}
        self.imports = {}
        self.functions = {}
        for n in self.root.named_children:
            if n.type == 'method_declaration':
                declaration = _field(n, 'receiver').named_children[0]
                owner = _spelling(_field(declaration, 'type')).lstrip('*')
                self.by_owner[owner, _spelling(_field(n, 'name'))] = n
            if n.type == 'function_declaration':
                self.functions[_spelling(_field(n, 'name'))] = n
            if n.type == 'import_declaration':
                for spec in _nodes(n):
                    if spec.type != 'import_spec':
                        continue
                    path = _spelling(_field(spec, 'path')).strip('"')
                    alias = _field(spec, 'name')
                    self.imports[_spelling(alias) if alias else path.split('/')[-1]] = path

    def is_type(self, node, path, name):
        return (
            node is not None
            and node.type == 'qualified_type'
            and self.imports.get(_spelling(_field(node, 'package'))) == path
            and _spelling(_field(node, 'name')) == name
        )

    def local_callee(self, call):
        name = _field(call, 'function')
        if name.type == 'identifier' and self.key(name)[:-1] == self.bindings.file:
            return self.functions.get(_spelling(name))

    def exact(self, coords):
        a, b = coords
        node = self.root.descendant_for_byte_range(a, b - 1)
        return node if _span(node) == coords else None

    def key(self, n, declare=False):
        return self.bindings.key(_spelling(n), n, declaration=declare)

    def pkg(self, ident, path):
        return (
            ident is not None
            and ident.type == 'identifier'
            and self.key(ident)[:-1] == self.bindings.file
            and self.imports.get(_spelling(ident)) == path
        )


class _ConsumerUses:
    def __init__(self, source, seed):
        self.source = source
        self.seed = seed
        fn = seed
        while fn is not None and fn.type not in FUNCTIONS:
            fn = fn.parent
        self.nodes = list(_nodes(_field(fn, 'body'))) if fn is not None else []
        self.writes = Counter()
        self.calls = defaultdict(list)
        self.buffers = set()
        self.comparisons = []
        for n in self.nodes:
            if n.type in {'short_var_declaration', 'assignment_statement'}:
                for ident in _field(n, 'left').named_children:
                    if ident.type == 'identifier':
                        self.writes[source.key(ident, n.type == 'short_var_declaration')] += 1
            elif n.type == 'call_expression':
                receiver, name = _method_call(n)
                if receiver is not None:
                    self.calls[name].append((receiver, n))
            elif n.type == 'var_spec':
                typ = _field(n, 'type')
                if source.is_type(typ, 'bytes', 'Buffer'):
                    for ident in n.children_by_field_name('name'):
                        self.buffers.add(source.key(ident, True))
            elif n.type == 'binary_expression' and _spelling(_field(n, 'operator')) in {'==', '!='}:
                self.comparisons.append(n)

    def binding(self, expr, slot=0):
        parent = expr.parent
        if not parent or parent.type != 'expression_list' or parent.named_children != [expr]:
            return None
        stmt = parent.parent
        if stmt.type != 'short_var_declaration' or parent != _field(stmt, 'right'):
            return None
        names = _field(stmt, 'left').named_children
        if len(names) <= slot or names[slot].type != 'identifier' or _spelling(names[slot]) == '_':
            return None
        key = self.source.key(names[slot], True)
        return key if self.writes[key] == 1 else None

    def is_ref(self, n, key):
        return n is not None and n.type == 'identifier' and key is not None and self.source.key(n) == key

    def observed_elements(self, slot):
        key = self.binding(self.seed, slot)
        observed = []
        for n in self.nodes:
            recv, name = _method_call(n)
            if recv is None or recv.type != 'index_expression' or _args(n):
                continue
            if not self.is_ref(_field(recv, 'operand'), key) or _field(recv, 'index').type != 'int_literal':
                continue
            if n.parent.type != 'argument_list':
                continue
            out = n.parent.parent
            sink, method = _method_call(out)
            if self.source.pkg(sink, 'fmt') and method in {'Print', 'Println', 'Printf'}:
                observed.append((name, _span(n), _span(out)))
        return observed

    def installed_templates(self, map_binding):
        for registration, parse in self.calls['Parse']:
            if len(_args(parse)) != 1 or _args(parse)[0].type != 'raw_string_literal':
                continue
            new, setter = _method_call(registration)
            if (
                setter != 'Funcs'
                or len(_args(registration)) != 1
                or not self.is_ref(_args(registration)[0], map_binding)
            ):
                continue
            package, ctor = _method_call(new)
            if (
                ctor != 'New'
                or not self.source.pkg(package, 'text/template')
                or parse.parent.type != 'argument_list'
            ):
                continue
            must = parse.parent.parent
            package, method = _method_call(must)
            if method != 'Must' or not self.source.pkg(package, 'text/template') or _args(must) != [parse]:
                continue
            action = TEMPLATE_ACTION.fullmatch(_spelling(_args(parse)[0])[1:-1])
            if action and '"' in action[2]:
                yield action[1], self.binding(must), [registration, parse]

    def buffer_comparisons(self, template_binding):
        for target, run in self.calls['Execute']:
            if not self.is_ref(target, template_binding) or len(_args(run)) != 2:
                continue
            writer = _args(run)[0]
            if writer.type != 'unary_expression' or writer.children[0].text != b'&':
                continue
            buffer = writer.named_children[0]
            if buffer.type != 'identifier' or self.source.key(buffer) not in self.buffers:
                continue
            for receiver, read in self.calls['String']:
                if not self.is_ref(receiver, self.source.key(buffer)) or read.start_byte <= run.end_byte:
                    continue
                value = self.binding(read)
                for comparison in self.comparisons:
                    if any(self.is_ref(n, value) for n in comparison.named_children):
                        yield [run, read, comparison]

    def template_uses(self, method):
        produced = self.binding(self.seed)
        for receiver, call in self.calls[method]:
            if not self.is_ref(receiver, produced) or _args(call):
                continue
            for name, template, installation in self.installed_templates(self.binding(call)):
                for observation in self.buffer_comparisons(template):
                    yield name, [_span(n) for n in [call, *installation, *observation]]


def _getter(source, owner, method):
    fn = source.by_owner.get((owner, method))
    if fn is None or _field(fn, 'parameters').named_children:
        return None
    statements = list(_nodes(_field(fn, 'body')))
    returned = _first_return_values(fn)
    if len(returned) == 1 and sum(n.type.endswith('_statement') for n in statements) == 1:
        recv = _field(_field(fn, 'receiver').named_children[0], 'name')
        attr = _receiver_field(source, returned[0], recv)
        if attr:
            return attr, fn


def _struct_projection(s, fn, owner, seen):
    opened = _getter(s, owner, seen)
    if not opened or _field(fn, 'parameters').named_children:
        return []
    oldfield, old = opened
    ret = _first_return_values(fn)
    if len(ret) != 1:
        return []
    n = ret[0]
    if n.type == 'unary_expression' and n.children[0].text == b'&':
        n = n.named_children[0]
    if n.type != 'composite_literal' or _field(n, 'type').type != 'type_identifier':
        return []
    typ = _spelling(_field(n, 'type'))
    receiver_name = _field(_field(fn, 'receiver').named_children[0], 'name')
    if receiver_name is None:
        return []
    copies = {}
    for pair in _field(n, 'body').named_children:
        if pair.type == 'keyed_element':
            key, expr = _field(pair, 'key'), _field(pair, 'value').named_children[0]
            src = _receiver_field(s, expr, receiver_name)
            if src:
                copies[_spelling(key)] = src
    out = []
    for obj, method in s.by_owner:
        if obj != typ:
            continue
        g = _getter(s, obj, method)
        if g and g[0] in copies and copies[g[0]] != oldfield:
            out.append(
                {
                    'kind': 'copied_receiver_field',
                    'old': seen,
                    'old_field': oldfield,
                    'alternative': [_spelling(_field(fn, 'name')), method],
                    'old_declaration': _span(old),
                    'new_field': copies[g[0]],
                    'return': _span(n),
                    'getter': _span(g[1]),
                }
            )
    return out


def _variadic_string_reads(s, target):
    closures = [
        n
        for n in _first_return_values(target)
        if n.type == 'func_literal'
        and _field(n, 'result') is not None
        and _spelling(_field(n, 'result')) == 'string'
    ]
    typed_inputs = []
    for cb in closures:
        params = _field(cb, 'parameters').named_children
        if len(params) != 1 or params[0].type != 'variadic_parameter_declaration':
            continue
        arg = _field(params[0], 'name')
        if arg is None:
            continue
        argkey = s.key(arg, True)
        for node in _nodes(_field(cb, 'body')):
            if node.type != 'type_assertion_expression' or _spelling(_field(node, 'type')) != 'string':
                continue
            index = _field(node, 'operand')
            if (
                index.type == 'index_expression'
                and _field(index, 'operand').type == 'identifier'
                and s.key(_field(index, 'operand')) == argkey
                and _spelling(_field(index, 'index')) == '0'
            ):
                typed_inputs.append(_span(node))
    return typed_inputs


def _map_projection(s, fn, current):
    ret = _first_return_values(fn)
    if len(ret) != 1 or ret[0].type != 'call_expression':
        return []
    maker = s.local_callee(ret[0])
    if maker is None:
        return []
    out = []
    for expr in _first_return_values(maker):
        if expr.type != 'composite_literal':
            continue
        t = _field(expr, 'type')
        if not s.is_type(t, 'text/template', 'FuncMap'):
            continue
        entries = {}
        for kv in _field(expr, 'body').named_children:
            if kv.type == 'keyed_element':
                k = _field(kv, 'key').named_children[0]
                if k.type == 'interpreted_string_literal' and '\\' not in _spelling(k):
                    entries[_spelling(k)[1:-1]] = _field(kv, 'value').named_children[0]
        if current not in entries:
            continue
        cur = entries[current]
        for key, val in entries.items():
            if key == current or val.type != 'call_expression' or cur.type == val.type:
                continue
            target = s.local_callee(val)
            if target is None:
                continue
            typed_inputs = _variadic_string_reads(s, target)
            if not typed_inputs:
                continue
            out.append(
                {
                    'kind': 'returned_callable_key',
                    'old': current,
                    'alternative': [key],
                    'old_value': _span(cur),
                    'factory': _span(target),
                    'consumed_string': typed_inputs,
                    'provider': _span(maker),
                    'old_declaration': _span(fn),
                    'key_value': _span(val),
                }
            )
    return out


def _material_packet(ref, old_decls, sources):
    pieces = []
    for i, part in enumerate([ref, *ref['parts']]):
        sid = part['source']
        ranges = _merge_ranges([tuple(r) for r in part['ranges']] + (old_decls if i == 0 else []))
        pieces.append(
            {'source': sid, 'path': sources[sid]['path'], 'sha256': sources[sid]['sha256'], 'ranges': ranges}
        )
    primary = pieces[0]
    raw = sources[primary['source']]['text'].encode()
    key = sha256(json.dumps(pieces, sort_keys=True).encode()).hexdigest()
    return dict(
        primary,
        name=ref['name'],
        kind='observed_selection_alternative',
        id=key,
        agent_eligible=False,
        text=b'\n'.join(raw[a:b] for a, b in primary['ranges']).decode(),
        parts=pieces[1:],
    )


def find_observed_consumer_differences(tables, sources, eligible_agents):
    """Return A+B offers, their source material and unsupported call locations.

    Accepts returned-consumer recovery tables, source records including decoded
    Go payloads, and eligible A IDs. An offer connects an alternative projection
    to the same return value consumed in A; it describes source evidence only.
    """
    trees = {}

    def source(sid):
        if sid not in trees:
            trees[sid] = _GoSource(sources[sid])
        return trees[sid]

    refs = {m['id']: m for m in tables['material_refs']}
    offers = []
    materials = {}
    uses = {}
    failed = set()
    for connection in tables['recovery']['connections']:
        if (
            connection['A'] not in eligible_agents
            or connection['kind'] != 'returned_object_consumer_declaration'
            or connection['consumer']['method_layer'] != 1
        ):
            continue
        producer = connection['seed']
        call = producer['A_call']
        observer = connection['observer']
        observer_source = source(observer['source'])
        method = observer_source.exact(observer['range'])
        ref = refs[connection['B']]
        key = (call['source'], tuple(call['range']))
        caller_source = source(call['source'])
        if key not in uses:
            seed = caller_source.exact(call['range'])
            uses[key] = (
                _ConsumerUses(caller_source, seed)
                if seed and seed.type == 'call_expression' and not seed.has_error
                else None
            )
        consumer = uses[key]
        if consumer is None or method is None or method.has_error:
            failed.add((call['source'], *call['range'], 'unparsed_or_unsupported_seed_or_observer'))
            continue
        traces = []
        # A first-level collection element (a container origin on the receiver route).
        route = connection['object_route']
        containers = sum('returned_container_write' in step for step in route)
        through_field = any('field' in step for step in route)
        if through_field or producer['output'] != 0:
            continue
        if containers == 1 and producer['type'].startswith('[]'):
            for old, pos, sink in consumer.observed_elements(producer['output']):
                traces.extend(
                    dict(path, positions=[pos, sink])
                    for path in _struct_projection(observer_source, method, observer['owner'], old)
                )
        elif containers == 0:
            for old, positions in consumer.template_uses(observer['name']):
                traces.extend(
                    dict(path, positions=positions) for path in _map_projection(observer_source, method, old)
                )
        # Every continuation comes from source owned by B. Only the actually-used
        # prior selector declaration can be newly brought into the material.
        accepted = []
        for path in traces:
            spans = [
                path[k]
                for k in ('return', 'getter', 'factory', 'key_value', 'provider', 'old_value')
                if k in path
            ]
            if all(covered(i, j, ref['ranges']) for i, j in spans):
                accepted.append(path)
        if not accepted:
            continue
        material = _material_packet(ref, [tuple(path['old_declaration']) for path in accepted], sources)
        materials[material['id']] = material
        offers.append(
            {
                'A': connection['A'],
                'B': material['id'],
                'initial_B': connection['B'],
                'seed': call,
                'producer': producer['callee'],
                'observer': observer,
                'receiver_type': connection['consumer']['receiver_type'],
                'paths': accepted,
                'source_context': producer['source_context_certainty'],
            }
        )
    return offers, materials, sorted(failed)


def observed_consumer_sites(record):
    code=record['text']
    map_calls=all(name in code for name in ('text/template','New','Funcs','Parse','Must','Execute','String','Buffer'))
    element_print='fmt' in code and 'Print' in code and '[' in code
    if not (map_calls or element_print):return set()
    root=_parser('.go').parse(code.encode()).root_node
    found=set()
    for n in _nodes(root):
        if n.type!='call_expression':continue
        recv,method=_method_call(n)
        if map_calls and method=='Parse' and recv is not None and _method_call(recv)[1]=='Funcs':
            found.add('registered_template')
        if element_print and recv is not None and recv.type=='index_expression' and n.parent.type=='argument_list':
            sink,operation=_method_call(n.parent.parent)
            if operation in {'Print','Println','Printf'}:
                found.add('printed_element_method')
    return found


def rank_observed_consumers(offers,programs):
    cells = {}
    for r in offers:
        producer = [r['producer'][k] for k in ('path','owner','name')]
        names = {(tuple(producer),p['kind'],p['old'],tuple(p['alternative'])) for p in r['paths']}
        cells.setdefault((r['A'],r['B']),set()).update(names)
    branch=[];covered=set();used=set()
    while len(branch)<10:
        candidates=[(pair,paths-covered) for pair,paths in cells.items() if paths-covered and pair[1] not in used]
        if not candidates:break
        (a,b),new=min(candidates,key=lambda p:(-len(p[1]),sum(material_bytes(programs[k])for k in p[0]),p[0]))
        branch.append({'A':a,'B':b,'rank':len(branch)+1,'paths':sorted(new)})
        used.add(b);covered.update(new)
    return branch
