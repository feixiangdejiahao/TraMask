"""Nominal Rust call and Cell field footprints for source-guided retrieval.

Patch targets bind to their Git postimage blobs. Read/write overlap describes
static source candidates, not runtime activation. Unsupported types, calls and
macro productions remain explicit unresolved evidence.
"""
from collections import defaultdict
from pathlib import PurePosixPath
import hashlib
import json
import re

from .anchors import _parser
from .effect_control import extract_effect_control
from .regions import _decode_literal


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def module_name(path):
    root, sep, tail = path.partition('/src/')
    if not sep:
        return path.removesuffix('.rs').replace('/', '.')
    crate = root.rsplit('/', 1)[-1].replace('-', '_')
    tail = tail.removesuffix('.rs').removesuffix('/mod')
    if tail in {'lib', 'main', 'mod'}:
        tail = ''
    return '.'.join([crate, *tail.split('/')]).rstrip('.')


def imports(raw, root):
    answer = {}

    def visit(node, prefix=()):
        text = raw[node.start_byte:node.end_byte].decode()
        if node.type == 'scoped_use_list':
            path = node.child_by_field_name('path')
            pre = raw[path.start_byte:path.end_byte].decode().split('::')
            visit(node.child_by_field_name('list'), (*prefix, *pre))
        elif node.type == 'use_list':
            for child in node.named_children:
                visit(child, prefix)
        elif node.type == 'use_as_clause':
            path = node.child_by_field_name('path')
            alias = node.child_by_field_name('alias')
            parts = (*prefix, *raw[path.start_byte:path.end_byte].decode().split('::'))
            if parts[-1] == 'self' and len(parts) > 1:
                parts = parts[:-1]
            answer[raw[alias.start_byte:alias.end_byte].decode()] = '.'.join(parts)
        elif node.type in {'identifier', 'scoped_identifier', 'crate', 'self', 'super'}:
            parts = (*prefix, *text.split('::'))
            if parts[-1] == 'self' and len(parts) > 1:
                parts = parts[:-1]
            answer[parts[-1]] = '.'.join(parts)

    for node in [root] if root.type == 'use_declaration' else root.named_children:
        if node.type == 'use_declaration' and not node.has_error:
            visit(node.child_by_field_name('argument'))
    return answer


def patch_files(patch):
    files, current, new_line = [], None, None
    for line in patch.splitlines():
        if line.startswith('diff --git '):
            current = {'path': line.split()[-1].removeprefix('b/'), 'added_lines': []}
            files.append(current)
        elif line.startswith('index '):
            current['post_blob'] = line.split()[1].split('..')[-1]
        elif line.startswith('@@ '):
            new_line = int(re.search(r'\+(\d+)', line)[1])
        elif current is not None and new_line is not None:
            if line.startswith('+') and not line.startswith('+++'):
                current['added_lines'].append(new_line)
                new_line += 1
            elif line.startswith(' '):
                new_line += 1
    return files


def rust_syntax(source, cache):
    """Immutable syntax for one file version; the caller owns cache lifetime."""
    key = source['path'], source['sha256']
    if key in cache:
        return cache[key]
    raw = source['text'].encode()
    root = _parser('.rs').parse(raw).root_node
    errors = []
    if root.has_error:
        pending = [root]
        while pending:
            node = pending.pop()
            if node.type == 'ERROR' or node.is_missing:
                boundary = node.parent
                while boundary is not None and boundary.type not in {
                        'function_item', 'function_signature_item', 'struct_item', 'enum_item',
                        'type_item', 'impl_item', 'trait_item', 'use_declaration', 'macro_definition'}:
                    boundary = boundary.parent
                errors.append((node, boundary))
            pending.extend(reversed(node.children))
    units, containers = [], set()
    for node in root.named_children:
        if node.type in {'impl_item', 'trait_item'}:
            body = node.child_by_field_name('body')
            if (body is not None and not body.is_missing
                    and all(not child.has_error for child in node.children if child != body)
                    and all(not child.is_missing for child in body.children if not child.is_named)):
                containers.add(node.id)
                if node.has_error:
                    units.extend(child for child in body.named_children if not child.has_error)
        if not node.has_error:
            units.append(node)
    functions = tuple(node for unit in units for node in walk(unit)
                      if node.type in {'function_item', 'function_signature_item'})
    result = {'raw': raw, 'root': root, 'imports': imports(raw, root),
              'units': tuple(units), 'containers': frozenset(containers),
              'function_nodes': functions, 'parse_errors': tuple(errors)}
    cache[key] = result
    return result


def _macro_projection(raw, root):
    """Expand local declarative token patterns, retaining original byte origins.

    This deliberately handles a bounded syntax subset (ident/tt/type captures,
    nested token groups and repetitions). It does not recognize a configuration
    architecture, execute proc macros, or guess an unsupported expansion.
    """
    comments = {'line_comment', 'block_comment'}

    def children(node):
        return [child for child in node.children if child.type not in comments]

    def body(node):
        parts = children(node)
        return parts[2:-2] if node.type.startswith('token_repetition') else parts[1:-1]

    def repeat(node):
        parts = children(node)
        return raw[parts[-2].end_byte:parts[-1].start_byte].strip(), raw[parts[-1].start_byte:parts[-1].end_byte]

    type_cache = {}
    matcher_choices, ambiguous = {}, False

    def choice(token, pattern, capture):
        # Rust does not backtrack past competing fragment/literal choices at
        # one input token. Keep this bounded matcher conservative at that point.
        nonlocal ambiguous
        choices = matcher_choices.setdefault(token.start_byte, set())
        choices.add((pattern.start_byte, capture))
        if len(choices) > 1 and any(fragment for _, fragment in choices):
            ambiguous = True

    def match(patterns, tokens, position, captures, path):
        if ambiguous:
            return
        if not patterns:
            yield position, captures
            return
        pattern, remaining = patterns[0], patterns[1:]
        options = []
        if pattern.type == 'token_binding_pattern':
            name, fragment = pattern.named_children
            variable = raw[name.start_byte:name.end_byte].decode()
            kind = raw[fragment.start_byte:fragment.end_byte]
            if position < len(tokens):
                if kind in {b'ident', b'tt'}:
                    ends = [position + 1]
                    text = raw[tokens[position].start_byte:tokens[position].end_byte]
                    if kind == b'ident' and re.fullmatch(rb'(?:r#)?[A-Za-z_][A-Za-z_0-9]*', text) is None:
                        ends = []
                elif kind == b'ty':
                    ends = []
                    for end in range(position + 1, len(tokens) + 1):
                        text = raw[tokens[position].start_byte:tokens[end - 1].end_byte]
                        if text not in type_cache:
                            type_cache[text] = not _parser('.rs').parse(b'type __MacroType = ' + text + b';').root_node.has_error
                        if type_cache[text]:
                            ends.append(end)
                else:
                    ends = []
                if ends:
                    choice(tokens[position], pattern, True)
                for end in ends:
                    options.append((end, {**captures, (variable, path):
                                         (tokens[position].start_byte, tokens[end - 1].end_byte)}))
        elif pattern.type == 'token_repetition_pattern':
            separator, operator = repeat(pattern)

            def repetitions(at, state, count):
                if operator != b'?' or count < 1:
                    begin = at
                    if count and separator:
                        if at >= len(tokens) or raw[tokens[at].start_byte:tokens[at].end_byte] != separator:
                            begin = None
                        else:
                            begin += 1
                    if begin is not None:
                        for end, updated in match(body(pattern), tokens, begin, state, (*path, count)):
                            if end > begin:
                                yield from repetitions(end, updated, count + 1)
                if count or operator != b'+':
                    yield at, state

            options = repetitions(position, captures, 0)
        elif position < len(tokens):
            token = tokens[position]
            if pattern.type == 'token_tree_pattern' and token.type == 'token_tree':
                left, right = children(pattern), children(token)
                if (raw[left[0].start_byte:left[0].end_byte] == raw[right[0].start_byte:right[0].end_byte]
                        and raw[left[-1].start_byte:left[-1].end_byte] == raw[right[-1].start_byte:right[-1].end_byte]):
                    choice(token, pattern, False)
                    options = [(position + 1, updated) for end, updated in
                               match(body(pattern), body(token), 0, captures, path) if end == len(body(token))]
            elif raw[pattern.start_byte:pattern.end_byte] == raw[token.start_byte:token.end_byte]:
                choice(token, pattern, False)
                options = [(position + 1, captures)]
        for end, updated in options:
            yield from match(remaining, tokens, end, updated, path)

    def render_sequence(nodes, start, end, captures, declared, path):
        result, offset = [], start
        for child in nodes:
            result.append((offset, child.start_byte))
            result.extend(render(child, captures, declared, path))
            offset = child.end_byte
        result.append((offset, end))
        return result

    def render(node, captures, declared, path=()):
        previous = node.prev_named_sibling
        if (node.type == 'token_tree' and previous is not None and previous.prev_sibling is not None
                and previous.prev_sibling.type == '!' and previous.prev_sibling.prev_sibling is not None
                and raw[previous.prev_sibling.prev_sibling.start_byte:previous.prev_sibling.prev_sibling.end_byte] == b'macro_rules'):
            # A nested definition has its own matcher bindings. It stays opaque
            # here, just as other macro definitions do in the syntax index.
            return [(node.start_byte, node.end_byte)]
        if node.type == 'metavariable':
            name = raw[node.start_byte:node.end_byte].decode()
            span = next((captures[name, path[:depth]] for depth in range(len(path), -1, -1)
                         if (name, path[:depth]) in captures), None)
            return [span] if span is not None else [(node.start_byte, node.end_byte)]
        if node.type == 'token_repetition':
            names = {raw[part.start_byte:part.end_byte].decode() for part in walk(node)
                     if part.type == 'metavariable'}
            known = declared & names
            if not known:  # A nested macro's own variables belong to its scope.
                return [(node.start_byte, node.end_byte)]
            indices = sorted({location[len(path)] for name, location in captures
                              if name in names and location[:len(path)] == path and len(location) > len(path)})
            parts = children(node)
            result = []
            for index in indices:
                if result:
                    result.append((parts[-2].end_byte, parts[-1].start_byte))
                result.extend(render_sequence(body(node), parts[1].end_byte, parts[-2].start_byte,
                                              captures, declared, (*path, index)))
            return result
        return render_sequence(node.children, node.start_byte, node.end_byte, captures, declared, path)

    definitions, replacements, unresolved = {}, [], []
    local_names = {raw[node.child_by_field_name('name').start_byte:node.child_by_field_name('name').end_byte].decode()
                   for node in root.named_children if node.type == 'macro_definition' and not node.has_error}
    for invocation in root.named_children:
        if invocation.type == 'macro_definition' and not invocation.has_error:
            name = invocation.child_by_field_name('name')
            definitions[raw[name.start_byte:name.end_byte].decode()] = invocation
            continue
        if invocation.type == 'expression_statement' and len(invocation.named_children) == 1:
            invocation = invocation.named_children[0]
        if invocation.type != 'macro_invocation' or invocation.has_error:
            continue
        name = invocation.child_by_field_name('macro')
        spelling = raw[name.start_byte:name.end_byte].decode()
        definition = definitions.get(spelling)
        if definition is None:
            if spelling in local_names:
                unresolved.append((invocation, 'declarative_macro_not_yet_visible'))
            continue
        arguments = next(child for child in invocation.named_children if child.type == 'token_tree')
        chosen, reason = None, 'declarative_macro_pattern_not_supported'
        for rule in definition.named_children:
            if rule.type != 'macro_rule':
                continue
            pattern, template = rule.named_children
            bindings = [part for part in walk(pattern) if part.type == 'token_binding_pattern']
            names = [raw[part.named_children[0].start_byte:part.named_children[0].end_byte] for part in bindings]
            if (len(names) != len(set(names)) or any(
                    raw[part.named_children[1].start_byte:part.named_children[1].end_byte] not in {b'ident', b'tt', b'ty'}
                    for part in bindings)):
                # An unsupported earlier arm may be the one Rust selects. It
                # cannot be treated as a mismatch and skipped for a later arm.
                break
            matcher_choices, ambiguous, captures = {}, False, None
            for end, state in match(body(pattern), body(arguments), 0, {}, ()):
                if end == len(body(arguments)):
                    if captures is not None:
                        ambiguous = True
                        break
                    captures = state
            if ambiguous:
                reason = 'declarative_macro_match_ambiguous'
                break
            if captures is not None:
                declared = {raw[part.start_byte:part.end_byte].decode() for part in walk(pattern)
                            if part.type == 'metavariable'}
                parts = children(template)
                chosen = render_sequence(body(template), parts[0].end_byte, parts[-1].start_byte,
                                         captures, declared, ())
                break
        if chosen is None:
            unresolved.append((invocation, reason))
        else:
            replacements.append((invocation, definition, chosen))
    segments, output, cursor, expansions = [], bytearray(), 0, []

    def append(start, end):
        if start != end:
            segments.append((len(output), len(output) + end - start, start, end))
            output.extend(raw[start:end])

    for invocation, definition, chunks in replacements:
        append(cursor, invocation.start_byte)
        start = len(output)
        for a, b in chunks:
            append(a, b)
        expansions.append((start, len(output), invocation, definition))
        cursor = invocation.end_byte
    append(cursor, len(raw))
    return bytes(output), segments, expansions, unresolved


class RustFootprints:
    def __init__(self, sources, patch, *, module_context=None, include_tests=False, syntax_cache=None):
        self.original = sources
        self.module_context = module_context
        self.include_tests = include_tests
        self.syntax_cache = {} if syntax_cache is None else syntax_cache
        self.patch = patch_files(patch)
        self.issues = []
        self.selected = {}
        self.files = {}
        self.symbols = defaultdict(list)
        self.functions = {}
        self.methods = defaultdict(list)
        self.free = defaultdict(list)
        self.impl_traits = defaultdict(set)
        self.deref = {}
        self.memo = {}
        self._select_versions()
        self._index()
        # The same declaration can resolve differently against another source
        # snapshot (including a macro projection). Do not intern those local
        # summaries under one source-span identity.
        self.resolution_context_evidence = {
            'resolver': type(self).__name__, 'include_tests': self.include_tests,
            'sources': [{'source': sid, 'path': path, 'sha256': self.original[sid]['sha256'],
                         'module': self.module(path)} for path, sid in sorted(self.selected.items())]}
        self.resolution_context = hashlib.sha256(json.dumps(
            self.resolution_context_evidence, separators=(',', ':')).encode()).hexdigest()

    def _select_versions(self):
        by_path = defaultdict(list)
        for sid, source in self.original.items():
            if source['path'].endswith('.rs'):
                by_path[source['path']].append(sid)
        for path, sids in by_path.items():
            by_digest = defaultdict(list)
            for sid in sids:
                by_digest[self.original[sid]['sha256']].append(sid)
            matching = []
            for public in self.patch:
                if path.endswith('/' + public['path']):
                    for sid in sids:
                        raw = self.original[sid]['text'].encode()
                        blob = hashlib.sha1(b'blob ' + str(len(raw)).encode() + b'\0' + raw).hexdigest()
                        if blob.startswith(public['post_blob']):
                            matching.append(sid)
            if matching:
                chosen = matching[0]
                self.selected[path] = chosen
                for public in self.patch:
                    if path.endswith('/' + public['path']):
                        public['bound_source'] = chosen
                        public['version_basis'] = 'exact_git_patch_postimage_blob'
            elif len(by_digest) == 1:
                self.selected[path] = sids[0]
            else:
                self.issues.append({'kind': 'unbound_source_versions', 'path': path,
                                    'sources': sids})

    def text(self, sid, node):
        return self.files[sid]['raw'][node.start_byte:node.end_byte].decode()

    def receipt(self, sid, node, **other):
        return {'source': sid, 'path': self.original[sid]['path'],
                'sha256': self.original[sid]['sha256'],
                'start': node.start_byte, 'end': node.end_byte, **other}

    def canonical(self, sid, name):
        module = self.files[sid]['module']
        aliases = self.files[sid]['imports']

        def resolve(path, use_path=False, resolving=()):
            path = path.replace('::', '.')
            if path.startswith('.'):
                return path.lstrip('.')
            head, sep, tail = path.partition('.')
            if head == 'crate':
                return module.split('.')[0] + sep + tail
            if head == 'self':
                return module + sep + tail
            if head == 'super':
                parent = module
                while head == 'super':
                    parent = parent.rsplit('.', 1)[0]
                    head, sep, tail = tail.partition('.')
                return parent + ('.' + head + sep + tail if head else '')
            target = aliases.get(head)
            # A use path's original root is not its imported leaf binding.
            # In `use quote::{quote, ToTokens}`, the macro named quote cannot
            # rewrite the crate prefix of the type path quote::ToTokens.
            same_root = target is not None and target.split('.')[0] == head
            if target is not None and not (same_root and (use_path or sep)):
                if head in resolving:
                    issue = self.receipt(sid, self.files[sid]['root'], kind='import_binding_cycle',
                                         aliases=(*resolving, head))
                    if issue not in self.issues:
                        self.issues.append(issue)
                    return '?'
                origin = resolve(target, True, (*resolving, head))
                return origin if origin == '?' else origin + sep + tail
            if use_path or same_root or head in self.crates or head in {'std', 'core', 'alloc'}:
                return path
            if not sep and path in {'Option', 'Result', 'Vec', 'String', 'Box'}:
                return {'Option': 'std.option.Option', 'Result': 'std.result.Result',
                        'Vec': 'std.vec.Vec', 'String': 'std.string.String',
                        'Box': 'std.boxed.Box'}[path]
            return module + '.' + path

        return resolve(name)

    def _index(self):
        self.crates = {self.module(path).split('.')[0] for path in self.selected}
        for path, sid in self.selected.items():
            syntax = rust_syntax(self.original[sid], self.syntax_cache)
            self.files[sid] = {**syntax, 'module': self.module(path)}
            for node, boundary in syntax['parse_errors']:
                self.issues.append(self.receipt(
                    sid, node, kind='source_parse_error', syntax_kind=node.type,
                    missing=node.is_missing,
                    isolated_declaration=None if boundary is None else self.receipt(sid, boundary)))
        # First install nominal symbols. Aliases and Deref can be evaluated later.
        for sid, file in self.files.items():
            for node in file['root'].named_children:
                if node.type in {'struct_item', 'enum_item', 'trait_item', 'type_item'} and not node.has_error:
                    name = node.child_by_field_name('name')
                    if name is not None:
                        key = file['module'] + '.' + self.text(sid, name)
                        self.symbols[key].append((sid, node))
        for sid, file in self.files.items():
            for node in file['function_nodes']:
                # Test bodies are data consumers, not consumer implementations.
                previous = node.prev_named_sibling
                attributes = []
                while previous is not None and previous.type in {'attribute_item', 'line_comment', 'block_comment'}:
                    attributes.append(self.text(sid, previous))
                    previous = previous.prev_named_sibling
                if not self.include_tests and any(re.match(r'#\[\s*test\s*\]', a) for a in attributes):
                    continue
                parent = node.parent
                impl = parent.parent if parent is not None and parent.type == 'declaration_list' else None
                owner = None
                trait = None
                if impl is not None and impl.type == 'impl_item':
                    target = impl.child_by_field_name('type')
                    owner = self.type_expr(sid, target, None)[0]
                    trait_node = impl.child_by_field_name('trait')
                    if trait_node is not None:
                        trait = self.type_expr(sid, trait_node, None)[0]
                        self.impl_traits[owner].add(trait)
                elif impl is not None and impl.type == 'trait_item':
                    owner = self.canonical(sid, self.text(sid, impl.child_by_field_name('name')))
                key = sid, node.start_byte
                entry = {'source': sid, 'node': node, 'owner': owner, 'trait': trait,
                         'name': self.text(sid, node.child_by_field_name('name'))}
                self.functions[key] = entry
                (self.methods[owner, entry['name']] if owner else
                 self.free[file['module'], entry['name']]).append(key)
            for node in file['root'].named_children:
                if node.type != 'impl_item' or node.id not in file['containers']:
                    continue
                trait_node = node.child_by_field_name('trait')
                if trait_node is None:
                    continue
                trait = self.type_expr(sid, trait_node, None)[0]
                if trait not in {'std.ops.Deref', 'core.ops.Deref'}:
                    continue
                owner = self.type_expr(sid, node.child_by_field_name('type'), None)[0]
                for alias in node.child_by_field_name('body').named_children:
                    if (alias.type == 'type_item' and not alias.has_error
                            and self.text(sid, alias.child_by_field_name('name')) == 'Target'):
                        self.deref[owner] = (sid, alias.child_by_field_name('type'), node)

    def module(self, path):
        """Use an explicit compilation-unit map when a caller has resolved it."""
        return module_name(path) if self.module_context is None else self.module_context[path]

    def free_function(self, sid, name, call, bindings):
        """Default same-module lookup; source-link analysis can add imports/scopes."""
        return self.free.get((self.files[sid]['module'], name), [])

    def type_expr(self, sid, node, owner):
        if node is None:
            return ('?', ())
        if node.type in {'reference_type', 'pointer_type', 'bounded_type', 'dynamic_type'}:
            child = node.child_by_field_name('type')
            return self.type_expr(sid, child, owner) if child else ('?', ())
        if node.type == 'generic_type':
            head = self.type_expr(sid, node.child_by_field_name('type'), owner)[0]
            args_node = node.child_by_field_name('type_arguments')
            args = tuple(self.type_expr(sid, child, owner) for child in args_node.named_children
                         if child.type not in {'lifetime', 'lifetime_parameter'})
            return head, args
        if node.type == 'abstract_type':
            # impl Iterator<Item=T> retains T as the iterator item.
            trait = next((n for n in node.named_children if n.type in {'generic_type', 'type_identifier', 'scoped_type_identifier'}), None)
            return self.type_expr(sid, trait, owner)
        if node.type == 'type_binding':
            return self.type_expr(sid, node.child_by_field_name('type'), owner)
        spelling = self.text(sid, node)
        if spelling == 'Self' and owner:
            return owner, ()
        return self.canonical(sid, spelling), ()

    def normalized(self, typ, seen=frozenset()):
        head, args = typ
        if head in seen:
            return typ
        declarations = self.symbols.get(head, ())
        if len(declarations) == 1:
            sid, node = declarations[0]
            if node.type == 'type_item':
                return self.normalized(self.type_expr(sid, node.child_by_field_name('type'), None), seen | {head})
        return typ

    def dereferenced(self, typ):
        seen = set()
        while True:
            typ = self.normalized(typ)
            if typ[0] in seen:
                return
            seen.add(typ[0])
            yield typ
            if typ[0] not in self.deref:
                return
            sid, node, _ = self.deref[typ[0]]
            typ = self.type_expr(sid, node, typ[0])

    def type_evidence(self, typ, include_deref=False):
        evidence, seen = [], set()
        while typ[0] not in seen:
            head = typ[0]
            seen.add(head)
            declarations = self.symbols.get(head, ())
            if len(declarations) == 1 and declarations[0][1].type == 'type_item':
                sid, node = declarations[0]
                evidence.append(self.receipt(sid, node, kind='type_alias', symbol=head))
                typ = self.type_expr(sid, node.child_by_field_name('type'), None)
            elif include_deref and head in self.deref:
                sid, target, node = self.deref[head]
                evidence.append(self.receipt(sid, node, kind='std_deref_impl', symbol=head))
                typ = self.type_expr(sid, target, head)
            else:
                break
        return evidence

    def field(self, typ, name):
        for owner, args in self.dereferenced(typ):
            found = []
            for sid, node in self.symbols.get(owner, ()):
                if node.type != 'struct_item':
                    continue
                body = node.child_by_field_name('body')
                if body is None:
                    continue
                for field in body.named_children:
                    if field.type == 'field_declaration' and self.text(sid, field.child_by_field_name('name')) == name:
                        found.append((owner, sid, field, self.type_expr(sid, field.child_by_field_name('type'), owner)))
            if found:
                return found
        return []

    def method(self, typ, name):
        for owner, args in self.dereferenced(typ):
            choices = self.methods.get((owner, name), [])
            if choices:
                return choices
        return []

    def return_type(self, key):
        entry = self.functions[key]
        result = self.type_expr(entry['source'], entry['node'].child_by_field_name('return_type'), entry['owner'])
        return ('std.future.Future', (result,)) if self.definition(key)['entry_requirement'] == 'future_poll' else result

    def call_ports(self, sid, call, target, reference):
        """Actual/formal source bindings for an already resolved call edge."""
        if call.type != 'call_expression':
            return {'kind': 'associated_callback_reference', 'bindings': []}
        entry = self.functions[target]
        parameters = [part for part in entry['node'].child_by_field_name('parameters').named_children
                      if part.type not in {'line_comment', 'block_comment'}]
        arguments = [part for part in call.child_by_field_name('arguments').named_children
                     if part.type not in {'line_comment', 'block_comment'}]
        function = call.child_by_field_name('function')
        receiver = function.child_by_field_name('value') if function.type == 'field_expression' else None
        formal_slots, position = {}, 0
        for parameter in parameters:
            formal_slots[parameter.id] = 'receiver' if parameter.type == 'self_parameter' else position
            if parameter.type != 'self_parameter':
                position += 1
        explicit = [parameter for parameter in parameters
                    if receiver is None or parameter.type != 'self_parameter']
        bindings = [{'slot': formal_slots[parameter.id],
                     'argument_position': position, 'argument': self.receipt(sid, argument),
                     'argument_reference': reference(argument),
                     'parameter': self.receipt(entry['source'], parameter),
                     'macro_opaque_input': argument.type == 'macro_invocation'}
                    for position, (argument, parameter) in enumerate(zip(arguments, explicit))]
        self_parameter = next((parameter for parameter in parameters if parameter.type == 'self_parameter'), None)
        if receiver is not None and self_parameter is not None:
            bindings.append({'slot': 'receiver', 'argument': self.receipt(sid, receiver),
                             'argument_reference': reference(receiver),
                             'parameter': self.receipt(entry['source'], self_parameter),
                             'macro_opaque_input': False})
        return {'kind': 'syntactic_argument_slot_candidate', 'bindings': bindings,
                'argument_count': len(arguments), 'parameter_count': len(explicit),
                'same_arity': len(arguments) == len(explicit)}

    def function_effects(self, key):
        if key in self.memo:
            return self.memo[key]
        entry = self.functions[key]
        sid, node, owner = entry['source'], entry['node'], entry['owner']
        body = node.child_by_field_name('body')
        control = extract_effect_control(body, lambda part: self.text(sid, part)) if body is not None else None
        definition = self.definition(key)
        result = {'definition': definition, 'events': [], 'bindings': {}, 'reads': {}, 'writes': {},
                  'edges': [], 'unresolved': [],
                  'control': None if control is None else {name: value for name, value in control.items()
                                                         if name != 'contexts'}}
        if definition['entry_requirement'] == 'future_poll':
            result['unresolved'].append(self.receipt(sid, node, reason='async_body_requires_poll'))
        if control is not None:
            result['control']['syntax_sha256'] = self.original[sid]['sha256']
            # The generic control extractor owns parsed-coordinate ranges.
            # Source receipts additionally survive macro-origin projection.
            for records in (result['control']['dag'], result['control']['frames'], result['control']['unsupported']):
                for record in records:
                    if 'range' in record:
                        start, end = record['range']
                        record['source_receipt'] = {'source': sid, 'path': self.original[sid]['path'],
                                                   'sha256': self.original[sid]['sha256'],
                                                   'start': start, 'end': end}
        self.memo[key] = result
        env = {'self': (owner, ())} if owner else {}
        bindings, event_results = {}, {}

        def declare(binding_node, **description):
            identity = hashlib.sha256((definition['id'] + '\0binding:' + str(binding_node.start_byte)
                                       + ':' + str(binding_node.end_byte)).encode()).hexdigest()
            result['bindings'][identity] = {'declaration': self.receipt(sid, binding_node), **description}
            return identity

        params = node.child_by_field_name('parameters')
        position = 0
        for param in params.named_children:
            if param.type == 'self_parameter':
                bindings['self'] = declare(param, kind='formal', slot='receiver')
            if param.type == 'parameter':
                binding = param.child_by_field_name('pattern')
                if binding is not None and binding.type == 'identifier':
                    env[self.text(sid, binding)] = self.type_expr(sid, param.child_by_field_name('type'), owner)
                    bindings[self.text(sid, binding)] = declare(param, kind='formal', slot=position)
                position += 1

        def reference(expr):
            """Source/binding references, without asserting runtime aliasing."""
            uses = []
            pending = [expr]
            while pending:
                part = pending.pop()
                if part.type in {'function_item', 'closure_expression'}:
                    continue
                if part.type in {'identifier', 'self'} and self.text(sid, part) in bindings:
                    uses.append({'source': self.receipt(sid, part), 'binding': bindings[self.text(sid, part)]})
                declaration = (part.child_by_field_name('pattern')
                               if part.type in {'let_condition', 'let_declaration', 'match_arm', 'for_expression'}
                               else None)
                pending.extend(child for child in reversed(part.named_children) if child != declaration)
            return {'expression': self.receipt(sid, expr), 'bindings': uses,
                    'result_event': event_results.get(expr.id)}

        def activation(expr):
            return {'definition': definition['id'], **control['contexts'][expr.id]}

        def issue(call, reason, **other):
            result['unresolved'].append(self.receipt(sid, call, reason=reason, **other))

        def add_edge(call, choices, basis, receiver=None):
            if len(choices) == 1:
                target = choices[0]
                if call.type == 'call_expression':
                    for argument in call.child_by_field_name('arguments').named_children:
                        infer(argument)
                else:
                    issue(call, 'callback_invocation_not_established', definition=self.definition(target))
                result['edges'].append({'call': self.receipt(sid, call),
                                        'definition': self.definition(target), 'target': target,
                                        'basis': basis, 'receiver_type': receiver,
                                        'caller': definition['id'], 'activation': activation(call),
                                        'kind': ('callback_candidate' if call.type != 'call_expression' else
                                                 'async_future_creation' if self.definition(target)['entry_requirement'] == 'future_poll'
                                                 else 'direct_call'),
                                        'ports': self.call_ports(sid, call, target, reference),
                                        'receiver_type_evidence': (self.type_evidence(receiver, True)
                                                                   if receiver is not None else [])})
                return target
            if choices:
                issue(call, 'ambiguous_definition', candidates=[self.definition(k) for k in choices])
            return None

        def field_value(expr):
            base = expr.child_by_field_name('value')
            field_node = expr.child_by_field_name('field')
            receiver = infer(base)
            name = self.text(sid, field_node)
            found = self.field(receiver, name)
            if len(found) != 1:
                return None
            field_owner, fsid, fnode, typ = found[0]
            field_key = field_owner + '.' + name
            return field_key, typ, self.receipt(fsid, fnode, field_owner=field_owner, field=name,
                                               declared_type=self.text(fsid, fnode.child_by_field_name('type')),
                                               receiver_type=receiver,
                                               receiver_type_evidence=self.type_evidence(receiver, True),
                                               field_type_evidence=self.type_evidence(typ))

        def infer(expr):
            if expr is None:
                return ('?', ())
            if expr.type in {'identifier', 'self'}:
                return env.get(self.text(sid, expr), ('?', ()))
            if expr.type in {'reference_expression', 'try_expression', 'parenthesized_expression', 'unary_expression'}:
                child = expr.child_by_field_name('value') or expr.named_children[-1]
                return infer(child)
            if expr.type == 'field_expression':
                found = field_value(expr)
                return found[1] if found else ('?', ())
            if expr.type == 'struct_expression':
                return self.type_expr(sid, expr.child_by_field_name('name'), owner)
            if expr.type == 'call_expression':
                return call(expr)
            return ('?', ())

        seen_calls = set()

        def call(expr):
            if expr.id in seen_calls:
                return call_returns.get(expr.id, ('?', ()))
            seen_calls.add(expr.id)
            callee = expr.child_by_field_name('function')
            args_node = expr.child_by_field_name('arguments')
            args = ([] if args_node is None else [part for part in args_node.named_children
                                                  if part.type not in {'line_comment', 'block_comment'}])
            target = None
            answer = ('?', ())
            if callee.type == 'field_expression':
                recv = callee.child_by_field_name('value')
                name = self.text(sid, callee.child_by_field_name('field'))
                typ = self.normalized(infer(recv))
                primitive = typ[0] in {'std.cell.Cell', 'core.cell.Cell'}
                if primitive and name in {'get', 'set', 'take', 'replace'}:
                    found = field_value(recv) if recv.type == 'field_expression' else None
                    if found is not None:
                        field_key, _, provenance = found
                        for argument in args:
                            infer(argument)
                        identity = hashlib.sha256((definition['id']
                                                   + '\0effect:' + str(expr.start_byte)
                                                   + ':' + str(expr.end_byte)).encode()).hexdigest()
                        modes = [mode for mode, methods in [('read', {'get', 'take', 'replace'}),
                                                           ('write', {'set', 'take', 'replace'})] if name in methods]
                        update = (None if name == 'get' else
                                  {'kind': 'default_value', 'declared_type': typ[1][0]} if name == 'take' else
                                  {'kind': 'argument', 'source': reference(args[0])})
                        returned = (None if name == 'set' else
                                    {'kind': 'old_value' if name in {'take', 'replace'} else 'read_value',
                                     'event': identity})
                        event = {'id': identity, 'definition': definition['id'], 'field': field_key,
                                 'modes': modes, 'access': self.receipt(sid, expr),
                                 'field_definition': provenance, 'primitive_type': typ[0],
                                 'primitive_method': name,
                                 'receiver': reference(recv.child_by_field_name('value')),
                                 'cell': reference(recv), 'update': update, 'returned': returned,
                                 'activation': activation(expr), 'certainty': 'typed_std_cell_primitive'}
                        result['events'].append(event)
                        event_results[expr.id] = identity
                        for mode in modes:
                            result[mode + 's'].setdefault(field_key, []).append(identity)
                    elif name != 'get':
                        issue(expr, 'typed_cell_without_bound_field', primitive_method=name)
                    answer = typ[1][0] if name != 'set' and typ[1] else ('?', ())
                else:
                    choices = self.method(typ, name)
                    target = add_edge(expr, choices, 'explicit_receiver_type_and_deref', typ)
                    if target is not None:
                        answer = self.return_type(target)
                    elif name == 'clone':
                        answer = typ
                    elif typ[0] == 'std.option.Option' and typ[1] and name.startswith('unwrap'):
                        answer = typ[1][0]
                    elif name == 'next' and typ[1] and typ[0].split('.')[-1].endswith('Iterator'):
                        answer = ('std.option.Option', (typ[1][0],))
                    else:
                        issue(expr, 'member_definition_not_bound', receiver_type=typ, method=name)
            elif callee.type == 'identifier':
                name = self.text(sid, callee)
                choices = self.free_function(sid, name, expr, env)
                basis = ('explicit_imported_function' if choices and any(
                    self.files[key[0]]['module'] != self.files[sid]['module'] for key in choices)
                    else 'same_module_free_function')
                target = add_edge(expr, choices, basis)
                if target is not None:
                    answer = self.return_type(target)
                elif name == 'Some' and args:
                    answer = ('std.option.Option', (infer(args[0]),))
                else:
                    issue(expr, 'free_definition_not_bound', name=name)
            elif callee.type == 'scoped_identifier':
                path = self.text(sid, callee).split('::')
                name = path[-1]
                typ = (owner, ()) if path[:-1] == ['Self'] else (self.canonical(sid, '::'.join(path[:-1])), ())
                choices = self.method(typ, name)
                target = add_edge(expr, choices, 'explicit_associated_type')
                if target is not None:
                    answer = self.return_type(target)
                else:
                    issue(expr, 'associated_definition_not_bound', receiver_type=typ, method=name)
            else:
                issue(expr, 'unsupported_callee_form', callee_kind=callee.type)
            # Function-valued associated references in arguments are candidates,
            # qualified by their actual nominal type, never global method names.
            for arg in args:
                if arg.type == 'scoped_identifier':
                    parts = self.text(sid, arg).split('::')
                    typ = (owner, ()) if parts[:-1] == ['Self'] else (self.canonical(sid, '::'.join(parts[:-1])), ())
                    choices = self.method(typ, parts[-1])
                    if choices:
                        add_edge(arg, choices, 'typed_associated_callback_candidate')
                infer(arg)
            call_returns[expr.id] = answer
            return answer

        def bind(pattern, typ, value=None, binding_kind='pattern', source_pattern=None, source_value=None):
            if pattern is None:
                return
            if source_pattern is None:
                source_pattern = pattern
                source_value = None if value is None else reference(value)
            if pattern.type in {'identifier', 'shorthand_field_identifier'}:
                env[self.text(sid, pattern)] = typ
                bindings[self.text(sid, pattern)] = declare(
                    pattern, kind=binding_kind, pattern=self.receipt(sid, source_pattern),
                    value=source_value)
                return
            if pattern.type == 'tuple_struct_pattern':
                constructor = pattern.child_by_field_name('type')
                normalized = self.normalized(typ)
                typ = (normalized[1][0]
                       if normalized[0] in {'std.option.Option', 'core.option.Option'} and normalized[1]
                       and self.text(sid, constructor) in {
                           'Some', 'Option::Some', 'std::option::Option::Some', 'core::option::Option::Some'}
                       else ('?', ()))
            elif pattern.type not in {'match_pattern', 'ref_pattern', 'reference_pattern', 'captured_pattern'}:
                # Unsupported destructuring still binds/shadows its local
                # names. A field access must not inherit an outer namesake's
                # type merely because this pattern's element type is unknown.
                typ = ('?', ())
            for child in pattern.named_children:
                if child not in {pattern.child_by_field_name('type'), pattern.child_by_field_name('condition')}:
                    bind(child, typ, value, binding_kind, source_pattern, source_value)

        call_returns = {}
        # Source order within lexical scopes; a block-local declaration never
        # replaces the receiver type of an outer binding after the block.
        if body is None:
            return result

        def restore(previous):
            env.clear()
            env.update(previous[0])
            bindings.clear()
            bindings.update(previous[1])

        def visit(item):
            if item.type == 'function_item':
                return
            for predicate in predicates.get((item.start_byte, item.end_byte), ()):
                predicate['source_reference'] = reference(item)
            scoped = item.type in {'block', 'if_expression', 'while_expression', 'for_expression',
                                   'match_arm', 'closure_expression'}
            previous = (dict(env), dict(bindings)) if scoped else None
            if item.type == 'let_declaration':
                value = item.child_by_field_name('value')
                for child in item.named_children:
                    visit(child)
                typ = self.type_expr(sid, item.child_by_field_name('type'), owner) if item.child_by_field_name('type') else infer(value)
                bind(item.child_by_field_name('pattern'), typ, value, 'local')
                return
            elif item.type == 'let_condition':
                visit(item.child_by_field_name('value'))
                bind(item.child_by_field_name('pattern'), infer(item.child_by_field_name('value')),
                     item.child_by_field_name('value'))
                return
            elif item.type == 'if_expression':
                visit(item.child_by_field_name('condition'))
                visit(item.child_by_field_name('consequence'))
                restore(previous)
                alternative = item.child_by_field_name('alternative')
                if alternative is not None:
                    visit(alternative)
                restore(previous)
                return
            elif item.type == 'for_expression':
                value = item.child_by_field_name('value')
                visit(value)
                typ = self.normalized(infer(value))
                bind(item.child_by_field_name('pattern'), typ[1][0] if typ[1] else ('?', ()), value, 'iteration')
                visit(item.child_by_field_name('body'))
                restore(previous)
                return
            elif item.type == 'closure_expression':
                for parameter in item.child_by_field_name('parameters').named_children:
                    pattern = parameter.child_by_field_name('pattern') if parameter.type == 'parameter' else parameter
                    kind = self.type_expr(sid, parameter.child_by_field_name('type'), owner) if parameter.type == 'parameter' else ('?', ())
                    bind(pattern, kind, binding_kind='closure_parameter')
            elif item.type == 'match_arm':
                scrutinee = item.parent.parent.child_by_field_name('value')
                bind(item.child_by_field_name('pattern'), infer(scrutinee), scrutinee)
            elif item.type == 'call_expression':
                # Arguments can contain nested calls under composite syntax.
                # Visit them before recording this operation; infer() alone
                # only handles the supported nominal-type expression forms.
                for child in item.named_children:
                    visit(child)
                call(item)
                return
            elif item.type in {'assignment_expression', 'compound_assignment_expr'}:
                left = item.child_by_field_name('left')
                if left is not None and left.type == 'identifier' and self.text(sid, left) in bindings:
                    binding = result['bindings'][bindings[self.text(sid, left)]]
                    binding.setdefault('reassignments', []).append(self.receipt(sid, item))
                    issue(item, 'mutable_binding_flow_unresolved', binding=bindings[self.text(sid, left)])
            for child in item.named_children:
                visit(child)
            if scoped:
                restore(previous)

        predicates = defaultdict(list)
        for predicate in result['control']['dag']:
            if predicate['kind'] == 'predicate':
                predicates[tuple(predicate['range'])].append(predicate)
        visit(body)
        return result

    def definition(self, key):
        entry = self.functions[key]
        asynchronous = any(part.type == 'async' for modifiers in entry['node'].named_children
                           if modifiers.type == 'function_modifiers' for part in modifiers.children)
        identity = hashlib.sha256((self.resolution_context + '\0' + entry['source']
                                   + '\0' + str(entry['node'].start_byte)
                                   + ':' + str(entry['node'].end_byte)).encode()).hexdigest()
        return self.receipt(entry['source'], entry['node'], owner=entry['owner'],
                            name=entry['name'], trait=entry['trait'], id=identity,
                            resolution_context_sha256=self.resolution_context,
                            entry_requirement='future_poll' if asynchronous else 'call')

    def closure(self, seeds):
        seeds = sorted(seeds)
        pending, visited, reads, writes, edges, unresolved = list(seeds), set(), {}, {}, [], []
        events, summaries = [], []
        while pending:
            key = pending.pop()
            if key in visited:
                continue
            visited.add(key)
            local = self.function_effects(key)
            for field, identities in local['reads'].items():
                reads.setdefault(field, []).extend(identities)
            for field, identities in local['writes'].items():
                writes.setdefault(field, []).extend(identities)
            events.extend(local['events'])
            summaries.append({'definition': local['definition'], 'control': local['control'],
                              'bindings': local['bindings'],
                              'events': [event['id'] for event in local['events']],
                              'edges': [{name: value for name, value in edge.items() if name != 'target'}
                                        for edge in local['edges']], 'unresolved': local['unresolved']})
            unresolved.extend(local['unresolved'])
            for edge in local['edges']:
                edges.append({k: v for k, v in edge.items() if k != 'target'})
                pending.append(edge['target'])
        return {'definitions': [self.definition(k) for k in sorted(visited)],
                'roots': [self.definition(key)['id'] for key in seeds], 'events': events,
                'summaries': summaries, 'reads': reads, 'writes': writes,
                'edges': edges, 'unresolved': unresolved}

    def public_roots(self):
        roots = []
        for public in self.patch:
            sid = public.get('bound_source')
            if sid is None:
                self.issues.append({'kind': 'patch_postimage_not_bound', 'path': public['path']})
                continue
            for key, entry in self.functions.items():
                if key[0] != sid:
                    continue
                node = entry['node']
                first, last = node.start_point.row + 1, node.end_point.row + 1
                if any(first <= line <= last for line in public['added_lines']):
                    roots.append(key)
        return roots

    def config_bindings(self):
        """Join real field declarations, serde keys and field-receiver calls.

        Local declarative macros supply syntax to the same parser as handwritten
        declarations. A trait implementation contributes only methods reached
        from an observed call, including calls in its trait's default methods.
        """
        projected, self._configuration_maps = {}, {}
        for sid, file in self.files.items():
            raw, segments, expansions, unresolved = _macro_projection(file['raw'], file['root'])
            projected[sid] = {**self.original[sid], 'text': raw.decode(),
                              'sha256': hashlib.sha256(raw).hexdigest()}
            self._configuration_maps[sid] = segments, expansions
            self.issues.extend(self.receipt(sid, node, kind=reason) for node, reason in unresolved)
        view = RustFootprints(projected, '', module_context={path: self.module(path) for path in self.selected},
                              include_tests=self.include_tests, syntax_cache=self.syntax_cache)
        self._configuration_index = view
        self.issues.extend(self.configuration_receipts(issue) for issue in view.issues
                           if issue['kind'] != 'source_parse_error' or view.files[issue['source']]['raw'] != self.files[issue['source']]['raw'])
        fields = {}

        def serde_options(sid, arguments):
            tokens = [part for part in arguments.children[1:-1]
                      if part.type not in {'line_comment', 'block_comment'}]
            options = {}
            for at, part in enumerate(tokens):
                if part.type != 'identifier' or at and tokens[at - 1].type != ',':
                    continue
                name = view.text(sid, part)
                following = tokens[at + 1] if at + 1 < len(tokens) else None
                if following is not None and following.type == '=':
                    literal = tokens[at + 2]
                    decoded, _, _, reason = _decode_literal(view.files[sid]['raw'], literal, '.rs')
                    if reason is not None:
                        self.issues.append(self.configuration_receipts(view.receipt(
                            sid, literal, kind='serde_attribute_literal_unresolved', reason=reason)))
                    options[name] = None if decoded is None else decoded.decode()
                elif following is not None and following.type == 'token_tree':
                    options[name] = serde_options(sid, following)
                else:
                    options[name] = True
            return options

        def attributes(sid, node):
            items, previous = {'serde': {}, 'derive': []}, node.prev_named_sibling
            while previous is not None and previous.type in {'attribute_item', 'line_comment', 'block_comment'}:
                if previous.type == 'attribute_item':
                    for part in walk(previous):
                        if part.type != 'identifier' or view.text(sid, part) not in items:
                            continue
                        arguments = part.next_named_sibling
                        if arguments is not None and arguments.type == 'token_tree':
                            if view.text(sid, part) == 'serde':
                                items['serde'].update(serde_options(sid, arguments))
                            else:
                                items['derive'].append(view.text(sid, arguments)[1:-1])
                previous = previous.prev_named_sibling
            return items

        def serde_value(options, key):
            value = options.get(key)
            return value.get('deserialize') if isinstance(value, dict) else value

        def renamed(name, convention):
            if convention is None or convention in {'lowercase', 'snake_case'}:
                return name
            if convention in {'UPPERCASE', 'SCREAMING_SNAKE_CASE'}:
                return name.upper()
            if convention in {'kebab-case', 'SCREAMING-KEBAB-CASE'}:
                return name.replace('_', '-').upper() if convention.startswith('SCREAMING') else name.replace('_', '-')
            first, *rest = name.split('_')
            if convention in {'camelCase', 'PascalCase'}:
                return (first if convention == 'camelCase' else first[:1].upper() + first[1:]) + ''.join(part[:1].upper() + part[1:] for part in rest)
            return None

        for owner, declarations in view.symbols.items():
            if len(declarations) != 1 or declarations[0][1].type != 'struct_item':
                continue
            sid, declaration = declarations[0]
            body = declaration.child_by_field_name('body')
            if body is None:
                continue
            record_attributes = attributes(sid, declaration)
            # Ordinary internal state fields do not establish a serialized
            # configuration key. Require an explicit serde/Deserialize contract.
            if not (record_attributes['serde']
                    or any(re.search(r'\bDeserialize\b', clause) for clause in record_attributes['derive'])
                    or any(trait == 'serde.Deserialize' or trait == 'serde.de.Deserialize'
                           for trait in view.impl_traits[owner])):
                continue
            convention = serde_value(record_attributes['serde'], 'rename_all')
            for field in body.named_children:
                if field.type != 'field_declaration':
                    continue
                name_node, type_node = field.child_by_field_name('name'), field.child_by_field_name('type')
                name = view.text(sid, name_node)
                field_attributes = attributes(sid, field)
                if {'skip', 'skip_deserializing'} & field_attributes['serde'].keys():
                    continue
                if 'flatten' in field_attributes['serde']:
                    self.issues.append(self.configuration_receipts(view.receipt(sid, field, kind='configuration_flatten_unresolved')))
                    continue
                explicit_name = serde_value(field_attributes['serde'], 'rename')
                key = renamed(name, convention) if explicit_name is None else explicit_name
                if key is None:
                    self.issues.append(self.configuration_receipts(view.receipt(sid, field, kind='serde_field_key_unresolved')))
                    continue
                typ = view.normalized(view.type_expr(sid, type_node, owner))
                inner = typ[1][0] if typ[0] in {'std.option.Option', 'core.option.Option'} and typ[1] else typ
                if typ[0] in {'std.option.Option', 'core.option.Option'} and type_node.type == 'generic_type':
                    arguments = type_node.child_by_field_name('type_arguments')
                    type_node = next(child for child in arguments.named_children if child.type != 'lifetime')
                source_type = self.configuration_receipts(view.receipt(sid, type_node))
                binding = self.configuration_receipts(view.receipt(sid, name_node))
                fields[owner, name] = {'configuration_key': key, 'record': view.text(sid, declaration.child_by_field_name('name')),
                    'field': name, 'type': view.normalized(inner)[0],
                    'schema': self.configuration_receipts(view.receipt(sid, declaration)),
                    'binding': {**binding, 'type_name': view.text(sid, type_node),
                                'type_receipt': source_type},
                    'declared_type': typ, 'dispatch_methods': set(), 'dispatch_calls': [], 'seeds': set(),
                    'entry_seeds': set(), 'dispatch_overrides': {}}

        def dispatch(typ, method, call):
            """Bind inherited calls in a concrete receiver context, not by name alone."""
            pending, visited, roots, entries, overrides = [(method, call, None, None)], set(), set(), set(), {}
            while pending:
                name, source_call, caller, call_node = pending.pop()
                choices = view.method(typ, name)
                if not choices:
                    choices = [key for trait in view.impl_traits[typ[0]] for key in view.methods.get((trait, name), ())]
                if len(choices) != 1:
                    self.issues.append({**source_call, 'kind': 'configuration_dispatch_unresolved',
                                        'receiver_type': typ, 'method': name,
                                        'candidates': [self.configuration_receipts(view.definition(key)) for key in choices]})
                    continue
                key = choices[0]
                roots.add(key)
                if caller is None:
                    entries.add(key)
                else:
                    local = view.function_effects(caller)
                    edge = next((edge for edge in local['edges']
                                 if edge['call']['start'] == call_node.start_byte
                                 and edge['call']['end'] == call_node.end_byte), None)
                    if edge is None:
                        self.issues.append({**source_call, 'kind': 'configuration_call_summary_unresolved',
                                            'caller': local['definition']['id'],
                                            'definition': self.configuration_receipts(view.definition(key))})
                    elif edge['target'] != key:
                        references = {(binding['argument']['start'], binding['argument']['end']):
                                      binding['argument_reference'] for binding in edge['ports']['bindings']}
                        # Replace only the callee selected by this concrete self
                        # context. Caller activation and lexical actuals remain
                        # those in the shared local summary.
                        overrides[local['definition']['id'], call_node.start_byte] = {
                            **{name: value for name, value in edge.items() if name != 'target'},
                            'definition': view.definition(key),
                            'kind': ('async_future_creation' if view.definition(key)['entry_requirement'] == 'future_poll'
                                     else 'direct_call'),
                            'basis': 'concrete_configuration_self_dispatch',
                            'receiver_type': typ,
                            'ports': view.call_ports(view.functions[caller]['source'], call_node, key,
                                                     lambda part: references[part.start_byte, part.end_byte])}
                if key in visited:
                    continue
                visited.add(key)
                entry = view.functions[key]
                body = entry['node'].child_by_field_name('body')
                if body is None:
                    continue
                nodes = [body]
                while nodes:
                    node = nodes.pop()
                    if node.type in {'function_item', 'impl_item', 'trait_item'}:
                        continue
                    nodes.extend(node.named_children)
                    if node.type != 'call_expression':
                        continue
                    callee = node.child_by_field_name('function')
                    if callee.type == 'field_expression' and callee.child_by_field_name('value').type == 'self':
                        pending.append((view.text(entry['source'], callee.child_by_field_name('field')),
                                        self.configuration_receipts(view.receipt(entry['source'], node)), key, node))
            return roots, entries, overrides

        for entry in view.functions.values():
            owner, sid = entry['owner'], entry['source']
            if owner is None or not any(key[0] == owner for key in fields):
                continue
            env, scopes = {}, []

            def origin(node):
                if node is None:
                    return None
                if node.type == 'identifier':
                    return env.get(view.text(sid, node))
                if node.type in {'reference_expression', 'parenthesized_expression', 'try_expression'}:
                    return origin(node.child_by_field_name('value') or node.named_children[-1])
                if node.type == 'field_expression' and node.child_by_field_name('value').type == 'self':
                    key = owner, view.text(sid, node.child_by_field_name('field'))
                    if key in fields:
                        return key, fields[key]['declared_type']
                if node.type == 'call_expression':
                    callee = node.child_by_field_name('function')
                    if callee.type == 'field_expression':
                        source = origin(callee.child_by_field_name('value'))
                        method = view.text(sid, callee.child_by_field_name('field'))
                        if source is not None and source[1][0] in {'std.option.Option', 'core.option.Option'}:
                            key, typ = source
                            if method in {'as_ref', 'as_mut'}:
                                return source
                            if method in {'unwrap', 'expect'} and typ[1]:
                                return key, view.normalized(typ[1][0])
                return None

            def bind(pattern, source, *, declaration=True):
                if pattern is None:
                    return
                if pattern.type == 'identifier':
                    name = view.text(sid, pattern)
                    env[name] = source
                    if declaration:
                        scopes[-1].add(name)
                elif pattern.type == 'tuple_struct_pattern':
                    name = pattern.child_by_field_name('type')
                    if (source is not None and source[1][0] in {'std.option.Option', 'core.option.Option'} and source[1][1]
                            and view.text(sid, name) in {'Some', 'Option::Some', 'std::option::Option::Some', 'core::option::Option::Some'}):
                        source = source[0], view.normalized(source[1][1][0])
                    else:
                        source = None
                    for child in pattern.named_children:
                        if child != name:
                            bind(child, source, declaration=declaration)
                else:
                    for child in pattern.named_children:
                        bind(child, None, declaration=declaration)

            def restore(previous):
                declared = scopes.pop()
                for name in previous:
                    if name not in declared:
                        previous[name] = env.get(name)
                env.clear()
                env.update(previous)

            def visit(node):
                if node.type in {'function_item', 'impl_item'}:
                    return
                scoped = node.type in {'block', 'if_expression', 'while_expression', 'match_arm', 'for_expression', 'closure_expression'}
                previous = dict(env) if scoped else None
                if scoped:
                    scopes.append(set())
                if node.type in {'let_declaration', 'let_condition'}:
                    value = node.child_by_field_name('value')
                    if value is not None:
                        visit(value)
                    bind(node.child_by_field_name('pattern'), origin(value))
                    return
                if node.type in {'assignment_expression', 'compound_assignment_expr'}:
                    left = node.child_by_field_name('left')
                    right = node.child_by_field_name('right')
                    if right is not None:
                        visit(right)
                    bind(left, origin(right) if node.type == 'assignment_expression' else None, declaration=False)
                    return
                if node.type == 'if_expression':
                    visit(node.child_by_field_name('condition'))
                    visit(node.child_by_field_name('consequence'))
                    consequence = dict(env)
                    env.clear()
                    env.update(previous)
                    alternative = node.child_by_field_name('alternative')
                    if alternative is not None:
                        visit(alternative)
                    alternate = dict(env)
                    declared = scopes.pop()
                    for name in previous:
                        if name not in declared:
                            previous[name] = consequence.get(name) if consequence.get(name) == alternate.get(name) else None
                    env.clear()
                    env.update(previous)
                    return
                if node.type == 'closure_expression':
                    for parameter in node.child_by_field_name('parameters').named_children:
                        bind(parameter.child_by_field_name('pattern') or parameter, None)
                if node.type == 'for_expression':
                    bind(node.child_by_field_name('pattern'), None)
                if node.type == 'match_arm':
                    bind(node.child_by_field_name('pattern'), None)
                if node.type == 'call_expression':
                    callee = node.child_by_field_name('function')
                    if callee.type == 'field_expression':
                        source = origin(callee.child_by_field_name('value'))
                        if source is not None and source[1][0] not in {'std.option.Option', 'core.option.Option'}:
                            key, typ = source
                            method = view.text(sid, callee.child_by_field_name('field'))
                            receipt = self.configuration_receipts(view.receipt(sid, node))
                            fields[key]['dispatch_methods'].add(method)
                            fields[key]['dispatch_calls'].append(receipt)
                            roots, entries, overrides = dispatch(typ, method, receipt)
                            fields[key]['seeds'].update(roots)
                            fields[key]['entry_seeds'].update(entries)
                            fields[key]['dispatch_overrides'].update(overrides)
                for child in node.named_children:
                    visit(child)
                if scoped:
                    restore(previous)

            body = entry['node'].child_by_field_name('body')
            if body is not None:
                visit(body)
        return [{key: (sorted(value) if key in {'dispatch_methods', 'seeds', 'entry_seeds'} else
                       [self.configuration_receipts(edge) for _, edge in sorted(value.items())]
                       if key == 'dispatch_overrides' else value)
                 for key, value in row.items() if key != 'declared_type'}
                for row in fields.values() if row['dispatch_calls']]

    def configuration_receipts(self, value):
        """Map parsed macro projection receipts back to captured source bytes."""
        if isinstance(value, list):
            return [self.configuration_receipts(item) for item in value]
        if not isinstance(value, dict):
            return value
        result = {key: self.configuration_receipts(item) for key, item in value.items()}
        if {'source', 'start', 'end'} <= result.keys():
            sid, start, end = result['source'], result['start'], result['end']
            segments, expansions = self._configuration_maps[sid]
            result['sha256'] = self.original[sid]['sha256']
            direct = next((row for row in segments if row[0] <= start < end <= row[1]), None)
            expansion = next((row for row in expansions if row[0] <= start < end <= row[1]), None)
            if expansion is not None:
                result['expansion_call'] = self.receipt(sid, expansion[2])
            if direct is not None:
                result.update(start=direct[2] + start - direct[0], end=direct[2] + end - direct[0])
            else:
                if expansion is not None:
                    _, _, invocation, schema = expansion
                    result.update(start=schema.start_byte, end=schema.end_byte,
                                  projection_range=[start, end],
                                  expansion_call=self.receipt(sid, invocation),
                                  origin_ranges=[[max(start, a) - a + c, min(end, b) - a + c]
                                                 for a, b, c, _ in segments if a < end and start < b])
                else:
                    result.update(start=0, end=len(self.files[sid]['raw']), projection_range=[start, end],
                                  origin_ranges=[[max(start, a) - a + c, min(end, b) - a + c]
                                                 for a, b, c, _ in segments if a < end and start < b])
        return result

def source_footprints(sources, public_patch):
    """Return shared source effects; program literals own their JSON parsing."""
    index = RustFootprints(sources, public_patch)
    roots = index.public_roots()
    target = index.closure(roots)
    summaries, events = {}, {}

    def intern(footprint, *, projected=False):
        # Shared source summaries are serialized once across configurations.
        # Consumers keep reachability/index references, never expanded paths.
        for summary in footprint['summaries']:
            identity = summary['definition']['id']
            if identity not in summaries:
                summaries[identity] = index.configuration_receipts(summary) if projected else summary
        for event in footprint['events']:
            if event['id'] not in events:
                events[event['id']] = index.configuration_receipts(event) if projected else event
        return {'roots': footprint['roots'],
                'definitions': [summary['definition']['id'] for summary in footprint['summaries']],
                'events': [event['id'] for event in footprint['events']],
                'reads': footprint['reads'], 'writes': footprint['writes']}

    target = intern(target)
    consumers = []
    for binding in index.config_bindings():
        local = intern(index._configuration_index.closure(binding['seeds']), projected=True)
        local['roots'] = [index._configuration_index.definition(key)['id'] for key in binding['entry_seeds']]
        consumers.append({
            **{key: value for key, value in binding.items() if key not in {'seeds', 'entry_seeds'}},
            'entry_definitions': [index.configuration_receipts(index._configuration_index.definition(key))
                                  for key in binding['entry_seeds']],
            'footprint': local,
            'target_read_consumer_write_overlap': sorted(set(target['reads']) & set(local['writes'])),
        })
    return {
        'scope': 'Static source candidates; no execution or oracle claim.',
        'patch_sources': index.patch,
        'target_entry_definitions': [index.definition(key) for key in roots],
        'target_footprint': target,
        'definition_summaries': summaries,
        'events': events,
        'resolution_contexts': {view.resolution_context: view.resolution_context_evidence
                                for view in (index, index._configuration_index)},
        'consumers': sorted(consumers, key=lambda row: row['configuration_key']),
        'source_binding_issues': index.issues,
        'primitive_effects': 'Bound std/core Cell: get reads; set writes; take/replace read and write.',
    }
