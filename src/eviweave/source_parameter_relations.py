"""Source conditions shared by public Go parameters and material input changes.

These are source-backed may-flow retrieval relations, never execution facts.
Only exact patch postimages are analyzed. Calls require a resolved receiver
owner; ordinary function outputs do not inherit their argument's provenance.
"""

from collections import defaultdict, deque
import hashlib
import re

from .anchors import _parser
from .program_bindings import GoBindings
from .task_contract import public_contract


_INTEGER_CASTS = frozenset({'int', 'int8', 'int16', 'int32', 'int64', 'uint',
                            'uint8', 'uint16', 'uint32', 'uint64', 'uintptr'})


def _nodes(root):
    pending = [root]
    while pending:
        node = pending.pop()
        yield node
        pending.extend(reversed(node.named_children))


def _span(node):
    return node.start_byte, node.end_byte


def _type_name(text):
    return text.removeprefix('*')


def _go_type_base(node):
    """Declared base of a pointer or generic Go type, at its own source site."""
    while node.type in {'pointer_type', 'generic_type', 'parenthesized_type'}:
        node = node.child_by_field_name('type') or node.named_children[0]
    return node


class _GoFile:
    """Binding-aware local definitions shared by source and material parsing."""

    def __init__(self, path, text):
        self.path, self.raw = path, text.encode()
        self.root = _parser('.go').parse(self.raw).root_node
        self.definitions = defaultdict(list)
        self.types, self.functions = {}, {}
        if self.root.has_error:
            self.bindings = None
            return
        self.bindings = GoBindings(self.raw, self.root)
        for node in _nodes(self.root):
            if node.type == 'parameter_declaration':
                kind = node.child_by_field_name('type')
                for name in node.children_by_field_name('name'):
                    self.types[self.key(name, declaration=True)] = kind
            elif node.type == 'var_spec':
                kind = node.child_by_field_name('type')
                names = node.children_by_field_name('name')
                if kind is not None:
                    for name in names:
                        self.types[self.key(name, declaration=True)] = kind
                values = node.child_by_field_name('value')
                if values is not None:
                    self._define(node, names, values.named_children, True)
            elif node.type in {'short_var_declaration', 'assignment_statement'}:
                self._define(node, node.child_by_field_name('left').named_children,
                             node.child_by_field_name('right').named_children,
                             node.type == 'short_var_declaration')
            elif node.type in {'inc_statement', 'dec_statement'}:
                target = node.named_children[0]
                if target.type == 'identifier':
                    self.definitions[self.key(target)].append((node.end_byte, None, 0))
            elif node.type == 'function_declaration':
                self.functions[self.text(node.child_by_field_name('name'))] = self.results(node)

    def text(self, node):
        return self.raw[node.start_byte:node.end_byte].decode()

    def key(self, node, *, declaration=False):
        return self.bindings.key(self.text(node), node, declaration=declaration)

    def _define(self, statement, names, values, declaration):
        if len(names) == len(values):
            assigned = [(name, value, 0) for name, value in zip(names, values)]
        elif len(values) == 1 and (values[0].type == 'call_expression' or
                                  values[0].type == 'type_conversion_expression'
                                  and values[0].child_by_field_name('type').type == 'generic_type' or
                                  len(names) == 2 and values[0].type == 'type_assertion_expression'):
            assigned = [(name, values[0], index) for index, name in enumerate(names)]
        else:
            return
        for name, value, output in assigned:
            if name.type == 'identifier':
                identity = self.bindings.key(self.text(name), statement, declaration=declaration)
                self.definitions[identity].append((statement.end_byte, value, output))

    def definition(self, identifier):
        """A single preceding definition; competing writes remain unresolved."""
        values = [row for row in self.definitions[self.key(identifier)] if row[0] <= identifier.start_byte]
        return values[0][1:] if len(values) == 1 and values[0][1] is not None else None

    def unbound_function_name(self, identifier):
        """Only a package/free name can refer to a source function or builtin."""
        key = self.key(identifier)
        return (key[:-1] == self.bindings.file and key not in self.types
                and not self.definitions[key])

    def result_nodes(self, declaration):
        """Keep the type's declaration position for lexical name resolution."""
        result = declaration.child_by_field_name('result')
        if result is None:
            return ()
        if result.type != 'parameter_list':
            return (result,)
        answer = []
        for parameter in result.named_children:
            if parameter.type == 'comment':
                continue
            answer.extend([parameter.child_by_field_name('type')]
                          * max(1, len(parameter.children_by_field_name('name'))))
        return tuple(answer)

    def results(self, declaration):
        return tuple(self.text(node) for node in self.result_nodes(declaration))

    def receiver_type(self, node, fields, methods, functions, seen=frozenset(), output=0):
        if node.type == 'identifier':
            key = self.key(node)
            if key in seen:
                return None
            if key in self.types:
                return _type_name(self.text(self.types[key]))
            definition = self.definition(node)
            return (None if definition is None else self.receiver_type(
                definition[0], fields, methods, functions, seen | {key}, definition[1]))
        if node.type == 'selector_expression':
            owner = self.receiver_type(node.child_by_field_name('operand'), fields, methods, functions, seen)
            kind = fields.get((owner, self.text(node.child_by_field_name('field'))))
            return None if kind is None else _type_name(kind)
        if node.type == 'call_expression':
            function = node.child_by_field_name('function')
            if function.type == 'identifier':
                if not self.unbound_function_name(function):
                    return None
                results = self.functions.get(self.text(function), functions.get(self.text(function), ()))
            elif function.type == 'selector_expression':
                owner = self.receiver_type(function.child_by_field_name('operand'), fields, methods, functions, seen)
                results = methods.get((owner, self.text(function.child_by_field_name('field'))), ())
            else:
                return None
            return _type_name(results[output]) if output < len(results) else None
        if node.type in {'parenthesized_expression', 'unary_expression'} and len(node.named_children) == 1:
            return self.receiver_type(node.named_children[0], fields, methods, functions, seen, output)
        if node.type == 'composite_literal':
            return _type_name(self.text(node.child_by_field_name('type')))
        return None

    def direct_parameter(self, node, parameters, seen=frozenset(), *, functions=()):
        if node.type == 'identifier':
            key = self.key(node)
            if key in seen:
                return None
            writes = [row for row in self.definitions[key] if row[0] <= node.start_byte]
            if key in parameters:
                return parameters[key] if not writes else None
            definition = self.definition(node)
            return (None if definition is None else self.direct_parameter(
                definition[0], parameters, seen | {key}, functions=functions))
        if node.type == 'parenthesized_expression':
            return self.direct_parameter(node.named_children[0], parameters, seen, functions=functions)
        if node.type == 'call_expression':
            function, arguments = node.child_by_field_name('function'), node.child_by_field_name('arguments').named_children
            if (function.type == 'identifier' and self.text(function) in _INTEGER_CASTS and len(arguments) == 1
                    and self.unbound_function_name(function) and self.text(function) not in self.functions
                    and self.text(function) not in functions):
                return self.direct_parameter(arguments[0], parameters, seen, functions=functions)
        return None

    def producers(self, node, fields, methods, functions, seen=frozenset()):
        if node.type == 'identifier':
            key = self.key(node)
            if key in seen:
                return set()
            definition = self.definition(node)
            return set() if definition is None else self.producers(definition[0], fields, methods, functions, seen | {key})
        if node.type == 'call_expression':
            function = node.child_by_field_name('function')
            if function.type == 'selector_expression':
                owner = self.receiver_type(function.child_by_field_name('operand'), fields, methods, functions)
                return {(owner, self.text(function.child_by_field_name('field')))} if owner is not None else set()
            if function.type == 'identifier':
                return {('', self.text(function))}
            return set()
        return set().union(*(self.producers(child, fields, methods, functions, seen) for child in node.named_children))


def _patch_sources(patch, sources, *, suffixes=('.go',)):
    """Resolve postimage files using Git blob identity, never a latest version."""
    captured = defaultdict(list)
    for identity, source in sources.items():
        raw = source['text'].encode()
        blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
        captured[(source['path'], blob)].append((identity, source))
    files, unresolved = [], []
    for section in patch.split('diff --git ')[1:]:
        lines = section.splitlines()
        new_path = next((line[6:] for line in lines if line.startswith('+++ b/')), None)
        if new_path is None or not new_path.endswith(suffixes) or new_path.endswith('_test.go'):
            continue
        if '--- /dev/null' in lines:
            headers = [i for i,line in enumerate(lines) if line.startswith('@@ ')]
            match = re.fullmatch(r'@@ -0,0 \+1,(\d+) @@.*', lines[headers[0]]) if len(headers) == 1 else None
            if match is None:
                unresolved.append({'path':new_path,'reason':'incomplete_new_file_hunk'})
                continue
            text = '\n'.join(line[1:] for line in lines[headers[0]+1:] if line.startswith('+')) + '\n'
            if lines[-1] == '\\ No newline at end of file':
                text = text.removesuffix('\n')
            if len(text.splitlines()) != int(match.group(1)):
                unresolved.append({'path':new_path,'reason':'incomplete_new_file_hunk'})
                continue
            files.append((new_path, text, 'complete_added_patch_file'))
            continue
        index = next((line for line in lines if line.startswith('index ')), None)
        if index is None:
            unresolved.append({'path':new_path,'reason':'missing_patch_postimage_identity'})
            continue
        postimage = index.split()[1].split('..')[1]
        matches = [(identity, source) for (path, blob), rows in captured.items()
                   if (path == new_path or path.endswith('/' + new_path)) and blob.startswith(postimage)
                   for identity, source in rows]
        texts = {source['text'] for _, source in matches}
        if len(texts) != 1:
            unresolved.append({'path':new_path,'reason':'postimage_source_unresolved','git_blob_prefix':postimage})
            continue
        files.append((new_path, texts.pop(), matches[0][0]))
    return files, unresolved


def source_parameter_model(issue, patch, sources=None):
    """Return typed parameter-to-condition paths from exact Go postimages."""
    texts, unresolved = _patch_sources(patch, {} if sources is None else sources)
    receipts, fields, methods, functions, declarations = [], {}, {}, {}, {}
    owner_packages, function_packages, method_locations = defaultdict(set), defaultdict(set), defaultdict(set)
    target_names = set(public_contract(issue, patch)['operation_names'])
    for path, text, basis in texts:
        source = _GoFile(path, text)
        receipt = {'path':path,'sha256':hashlib.sha256(source.raw).hexdigest(),'basis':basis}
        receipts.append(receipt)
        if source.root.has_error:
            unresolved.append({**receipt,'reason':'source_parse_error'})
            continue
        packages = [node for node in source.root.named_children if node.type == 'package_clause']
        if len(packages) != 1:
            unresolved.append({**receipt,'reason':'source_package_unresolved'})
            continue
        package = packages[0]
        namespace = path.rpartition('/')[0], source.text(package)
        for name in source.functions:
            function_packages[name].add(namespace)
        functions.update(source.functions)
        for node in _nodes(source.root):
            if node.type == 'type_spec' and node.child_by_field_name('type').type == 'struct_type':
                name = node.child_by_field_name('name')
                if source.key(name, declaration=True)[:-1] != source.bindings.file:
                    continue
                owner = source.text(name)
                owner_packages[owner].add(namespace)
                members = node.child_by_field_name('type').named_children
                for member in ([] if not members else members[0].named_children):
                    if member.type == 'field_declaration':
                        for name in member.children_by_field_name('name'):
                            fields[owner,source.text(name)] = source.text(member.child_by_field_name('type'))
            if node.type == 'method_declaration':
                receiver = node.child_by_field_name('receiver').named_children[0]
                owner = _type_name(source.text(receiver.child_by_field_name('type')))
                owner_packages[owner].add(namespace)
                key = owner,source.text(node.child_by_field_name('name'))
                method_locations[key].add((path, _span(node)))
                methods[key] = source.results(node)
                declarations[key] = source,node
    ambiguous_owners = {owner for owner, packages in owner_packages.items() if len(packages) > 1}
    ambiguous_functions = {name for name, packages in function_packages.items() if len(packages) > 1}
    ambiguous_methods = {key for key, locations in method_locations.items() if len(locations) > 1}
    for owner in sorted(ambiguous_owners):
        unresolved.append({'reason':'owner_namespace_conflict','owner':owner,
                           'namespaces':sorted(owner_packages[owner])})
    for name in sorted(ambiguous_functions):
        unresolved.append({'reason':'function_namespace_conflict','function':name,
                           'namespaces':sorted(function_packages[name])})
    for key in sorted(ambiguous_methods):
        unresolved.append({'reason':'method_declaration_conflict','method':key,
                           'locations':sorted(method_locations[key])})
    fields = {key:value for key,value in fields.items() if key[0] not in ambiguous_owners}
    methods = {key:value for key,value in methods.items() if key[0] not in ambiguous_owners and key not in ambiguous_methods}
    declarations = {key:value for key,value in declarations.items() if key in methods}
    functions = {key:value for key,value in functions.items() if key not in ambiguous_functions}
    summaries = {}
    for key,(source,node) in declarations.items():
        parameters, parameter_types = {}, []
        for declaration in node.child_by_field_name('parameters').named_children:
            for name in declaration.children_by_field_name('name'):
                parameters[source.key(name,declaration=True)] = len(parameter_types)
                parameter_types.append(source.text(declaration.child_by_field_name('type')))
        guards, calls = [], []
        body = node.child_by_field_name('body')
        if body is None:
            continue
        for part in _nodes(body):
            if part.type == 'binary_expression':
                left,right = part.child_by_field_name('left'),part.child_by_field_name('right')
                operator = source.raw[left.end_byte:right.start_byte].decode().strip()
                if operator not in {'<','<=','>','>=','==','!='}:
                    continue
                for argument,state in ((left,right),(right,left)):
                    parameter = source.direct_parameter(argument,parameters,functions=functions)
                    if parameter is None or state.type != 'selector_expression':
                        continue
                    owner = source.receiver_type(state.child_by_field_name('operand'),fields,methods,functions)
                    field = source.text(state.child_by_field_name('field'))
                    if (owner,field) in fields:
                        guards.append({'parameter':parameter,'state':(owner,field),'operator':operator,
                                       'range':_span(part),'path':source.path,'text':source.text(part),
                                       'condition_owner':key})
            if part.type == 'call_expression':
                function = part.child_by_field_name('function')
                if function.type != 'selector_expression':
                    continue
                owner = source.receiver_type(function.child_by_field_name('operand'),fields,methods,functions)
                method = source.text(function.child_by_field_name('field'))
                for slot,arg in enumerate(part.child_by_field_name('arguments').named_children):
                    parameter = source.direct_parameter(arg,parameters,functions=functions)
                    if parameter is not None:
                        calls.append({'callee':(owner,method),'argument':slot,'parameter':parameter,
                                      'range':_span(part),'path':source.path})
        summaries[key] = {'parameter_types':parameter_types,'guards':guards,'calls':calls}
    targets = {}
    for key,summary in summaries.items():
        if key[1] not in target_names:
            continue
        entries = []
        for slot,kind in enumerate(summary['parameter_types']):
            todo = deque([(key,slot,[])]);seen=set()
            while todo:
                current,parameter,route = todo.popleft()
                if (current,parameter) in seen:
                    continue
                seen.add((current,parameter))
                for guard in summaries[current]['guards']:
                    if guard['parameter'] == parameter:
                        entries.append({'input_slot':slot,'input_type':kind,'guard':guard,'route':route})
                for call in summaries[current]['calls']:
                    if call['parameter'] != parameter:
                        continue
                    if call['callee'] not in summaries:
                        unresolved.append({'reason':'forward_receiver_or_method_unresolved','target':key,**call})
                    else:
                        todo.append((call['callee'],call['argument'],route+[call]))
        targets[key] = {'parameters':entries,'result_types':methods[key]}
    return {'targets':targets,'fields':fields,'methods':methods,'functions':functions,
            'sources':receipts,'unresolved':unresolved,'certainty':'static_may_flow'}


def parameter_program_features(program, model):
    """Extract scalar target mutations and original producers with byte receipts."""
    answer = {'mutations':[],'invocations':[],'unresolved':[]}
    if not program['path'].endswith('.go'):
        return answer
    source = _GoFile(program['path'],program['text'])
    if source.root.has_error:
        answer['unresolved'].append({'reason':'program_parse_error','path':program['path']})
        return answer
    fields,methods,functions = model['fields'],model['methods'],model['functions']
    public_names = {name for owner,name in model['targets']}
    for node in _nodes(source.root):
        if node.type != 'call_expression':
            continue
        function = node.child_by_field_name('function')
        if function.type != 'selector_expression':
            continue
        name = source.text(function.child_by_field_name('field'))
        if name not in public_names:
            continue
        owner = source.receiver_type(function.child_by_field_name('operand'),fields,methods,functions)
        key = owner,name
        if key not in model['targets']:
            answer['unresolved'].append({'reason':'target_receiver_unresolved','operation':name,'range':_span(node)})
            continue
        arguments = node.child_by_field_name('arguments').named_children
        for target in model['targets'][key]['parameters']:
            slot = target['input_slot']
            if slot >= len(arguments):
                answer['unresolved'].append({'reason':'target_argument_arity_mismatch','operation':key,'range':_span(node)})
                continue
            argument = arguments[slot]
            invocation = {'target':key,'guard':target,'range':_span(node),'input_range':_span(argument),
                          'producers':tuple(sorted(source.producers(argument,fields,methods,functions))),
                          'result_types':model['targets'][key]['result_types']}
            answer['invocations'].append(invocation)
            expression = argument
            while expression.type == 'parenthesized_expression':
                expression = expression.named_children[0]
            if expression.type != 'binary_expression':
                continue
            left,right = expression.child_by_field_name('left'),expression.child_by_field_name('right')
            operator = source.text(expression.child_by_field_name('operator'))
            while left.type == 'parenthesized_expression':
                left = left.named_children[0]
            while right.type == 'parenthesized_expression':
                right = right.named_children[0]
            # Integer addition is commutative; subtraction is not. Keep the
            # original input range while giving either operand order one cell.
            if operator == '+' and left.type == 'int_literal':
                left,right = right,left
            if operator not in {'+','-'} or right.type != 'int_literal':
                continue
            origins = source.producers(left,fields,methods,functions)
            literal = source.text(right).replace('_','')
            base = 8 if len(literal) > 1 and literal[0] == '0' and literal[1].isdigit() else 0
            delta = int(literal,base) * (1 if operator=='+' else -1)
            if origins and delta:
                answer['mutations'].append({**invocation,'delta':delta,'operator':operator,
                                            'producers':tuple(sorted(origins)),'text':source.text(argument),
                                            'producer_expression_range':_span(left),'offset_range':_span(right)})
    return answer


def parameter_pair_cells(left, right, left_features, right_features):
    """Bind source-guarded displacements to concrete typed consumer slots.

    A same-named call elsewhere in the provider does not remove this relation:
    it may have another receiver, argument or guard. Shared cells handle exact
    duplicates after these source-supported edges have been constructed.
    """
    cells = {}
    for provider,consumer,pf,cf in (
            (left,right,left_features,right_features),
            (right,left,right_features,left_features)):
        for change in pf['mutations']:
            guard = change['guard']['guard']
            for invocation in cf['invocations']:
                other = invocation['guard']['guard']
                if (change['target']==invocation['target']
                        or change['guard']['input_type']!=invocation['guard']['input_type']
                        or (guard['path'],guard['range'],guard['parameter'])!=(other['path'],other['range'],other['parameter'])):
                    continue
                key = ('shared_state_parameter_mutation',guard['state'],invocation['target'],
                       invocation['guard']['input_slot'],change['producers'],change['operator'])
                receipt = {'certainty':'static_may_flow','provider':provider['id'],'consumer':consumer['id'],
                           'mutation':change,'target':invocation,
                           'producer_alignment':tuple(sorted(set(change['producers']) & set(invocation['producers'])))}
                score = not receipt['producer_alignment'],abs(change['delta'])
                if key not in cells or score < (not cells[key]['producer_alignment'],abs(cells[key]['mutation']['delta'])):
                    cells[key] = receipt
    return cells
