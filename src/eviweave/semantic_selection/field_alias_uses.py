"""Source links from Python field metadata to observed dictionary round trips."""

import ast
from collections import defaultdict

from eviweave.material_behavior import original_coordinates
from eviweave.python_source_links import (
    _bound_names,
    _called_imports,
    _dotted,
    _import_bindings,
)

from .receiver_summaries import arguments


def _scalar(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool, type(None))):
        return type(node.value).__name__, node.value
    return None


def _dictionary(node):
    if not isinstance(node, ast.Dict):
        return None
    literal = {}
    for key, value in zip(node.keys, node.values, strict=True):
        name, atom = _scalar(key), _scalar(value)
        if name is None or name[0] != 'str' or atom is None or name[1] in literal:
            return None
        literal[name[1]] = atom, key, value
    return literal


def _equality(statement):
    if isinstance(statement, ast.Assert) and isinstance(statement.test, ast.Compare):
        expression = statement.test
        if len(expression.ops) == 1 and isinstance(expression.ops[0], ast.Eq):
            return expression.left, expression.comparators[0]
    return ()


class _Material:
    max_default_fields = 0

    def __init__(self, program, tree, host):
        self.program = program
        local = []
        self.imported = dict(_called_imports(tree, _import_bindings, local_calls=local))
        self.local = dict(local)
        self.imports = {}
        self.classes = {}
        self.class_at_assert = {}
        self.local_bases = {}
        self.nominal_bases = {}
        self.dataclasses = set()
        for body in (tree.body, host):
            for node in body:
                if isinstance(node, ast.ClassDef):
                    self.local_bases[node] = tuple(self.classes[base.id] for base in node.bases
                                                   if isinstance(base, ast.Name) and base.id in self.classes)
                    for part in (node, *(n for n in node.body if isinstance(n, ast.ClassDef))):
                        self.nominal_bases[part] = tuple(name for base in part.bases
                                                         if (name := self.imported_name(base)))
                    if any(self.imported_name(d) == ('dataclasses', 'dataclass') for d in node.decorator_list):
                        self.dataclasses.add(node)
                    self.classes[node.name] = node
                    self.imports.pop(node.name, None)
                elif isinstance(node, (ast.Import, ast.ImportFrom)):
                    bindings = _import_bindings(node)
                    for name in bindings:
                        self.classes.pop(name, None)
                    self.imports.update(bindings)
                elif isinstance(node, ast.Assert):
                    self.class_at_assert[node] = dict(self.classes)
                else:
                    for name in _bound_names(node):
                        self.classes.pop(name, None)
                        self.imports.pop(name, None)
        self.offsets = [0]
        for line in program['text'].splitlines(keepends=True):
            self.offsets.append(self.offsets[-1] + len(line.encode()))

    def site(self, node):
        span = (self.offsets[node.lineno - 1] + node.col_offset,
                self.offsets[node.end_lineno - 1] + node.end_col_offset)
        coordinates = original_coordinates(self.program['ranges'], span)
        return {'range': span, 'original': coordinates}

    def imported_name(self, node):
        parts = _dotted(node)
        if not parts or parts[0] not in self.imports:
            return ()
        return (*self.imports[parts[0]], *parts[1:])

    def ancestry(self, cls):
        """One source-bound local base at a time; reject ambiguous field order."""
        chain = []
        while cls is not None:
            if cls in chain:
                return ()
            chain.append(cls)
            bases = self.local_bases[cls]
            if len(bases) > 1:
                return ()
            cls = bases[0] if bases else None
        return tuple(reversed(chain))

    def owner(self, cls, operations):
        lineage = self.ancestry(cls)
        if any(set(operations) & _bound_names(item) for member in lineage for item in member.body):
            return ()
        return tuple(sorted({name for base in lineage for name in self.nominal_bases[base]}))

    def resolve(self, node, env):
        """Follow local aliases and a straight-line helper's single returned value."""
        helpers = []
        seen = set()
        while True:
            if isinstance(node, ast.Name) and node.id in env:
                node, env = env[node.id]
                continue
            fn = self.local.get(node)
            if not (isinstance(fn, ast.FunctionDef) and not fn.decorator_list and len(fn.body) == 1
                    and isinstance((ret := fn.body[0]), ast.Return) and fn not in seen):
                return node, env, tuple(helpers)
            supplied = arguments(fn.args, node)
            if supplied is None:
                return node, env, tuple(helpers)
            seen.add(fn)
            helpers.append((node, ret))
            node, env = ret.value, {name: (value, env) for name, value in supplied.items()}

    def instance(self, node, env):
        call, values, helpers = self.resolve(node, env)
        cls = self.local.get(call)
        if not isinstance(cls, ast.ClassDef):
            return None
        lineage = self.ancestry(cls)
        if not self.dataclasses.intersection(lineage) or any(
            '__init__' in _bound_names(item) for ancestor in lineage for item in ancestor.body
        ):
            return None
        fields = {item.target.id: item for ancestor in lineage for item in ancestor.body
                  if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)}
        if (len(call.args) > len(fields) or any(isinstance(a, ast.Starred) for a in call.args)
                or any(kw.arg not in fields for kw in call.keywords)):
            return None
        items = [*zip(fields, call.args), *((kw.arg, kw.value) for kw in call.keywords)]
        supplied = dict(items)
        if len(items) != len(supplied):
            return None
        omitted = fields.keys() - supplied.keys()
        if len(omitted) > self.max_default_fields or any(_scalar(fields[name].value) is None for name in omitted):
            return None
        return cls, call, values, {name: (field, supplied.get(name, field.value))
                                   for name, field in fields.items()}, helpers

    def value_key(self, expression, env):
        node, values, _ = self.resolve(expression, env)
        scalar = _scalar(node)
        if scalar is not None:
            return scalar
        instance = self.instance(node, values)
        if instance is None:
            return None
        cls, _, names, fields, _ = instance
        values = {name: self.value_key(value, names) for name, (_, value) in fields.items()}
        return None if None in values.values() else (cls, tuple(sorted(values.items())))

    def options(self, field_node):
        node = field_node.value
        if self.imported.get(node) != ('dataclasses', 'field'):
            return ()
        meta = next((kw.value for kw in node.keywords if kw.arg == 'metadata'), None)
        supplier, env, route = self.resolve(meta, {})
        provider = self.imported.get(supplier)
        if provider is None:
            return ()
        return tuple((provider, kw.arg, self.resolve(kw.value, env)[0], route, supplier)
                     for kw in supplier.keywords if kw.arg is not None)

    def flags(self, owner, provider):
        for cls in reversed(self.ancestry(owner)):
            for part in cls.body:
                if not isinstance(part, ast.ClassDef):
                    continue
                if any(base[:1] == provider[:1] for base in self.nominal_bases[part]):
                    return [self.site(node) for node in part.body if isinstance(node, ast.Assign)
                            and isinstance(node.value, ast.Constant) and node.value.value is True]
        return []

    def field_links(self, instance, observed):
        _, _, outer_env, fields, constructor_route = instance
        for ordinal, (node, value) in enumerate(fields.values()):
            child = self.instance(value, outer_env)
            if child is None:
                continue
            child_cls, child_call, child_env, child_fields, helper = child
            parent_options = self.options(node)
            if not parent_options:
                continue
            for slot, (name, (leaf, payload)) in enumerate(child_fields.items()):
                value_node = self.resolve(payload, child_env)[0]
                scalar = _scalar(value_node)
                if scalar is None:
                    continue
                # Identical observed values would make this projection ambiguous.
                if sum(atom == scalar for atom, _, _ in observed.values()) != 1:
                    continue
                for provider, switch, remap, route, supplier in parent_options:
                    mapping = _dictionary(remap) or {}
                    if not mapping and _scalar(remap) != ('bool', True):
                        continue
                    for alias_provider, alias_option, alias, alias_route, alias_supplier in self.options(leaf):
                        if provider != alias_provider or not isinstance(alias, ast.Constant) or not isinstance(alias.value, str):
                            continue
                        token = alias.value
                        mapped = mapping.get(token)
                        if mapped is not None and mapped[0][0] != 'str':
                            continue
                        mapped_key = mapped[0][1] if mapped is not None else token
                        if mapped_key in observed and observed[mapped_key][0] == scalar and token != name:
                            yield self.fact('alias_mapping' if mapped is not None else 'alias', ordinal, slot,
                                            node, child_call, leaf, value_node, alias, mapped_key, observed,
                                            provider, switch, (*constructor_route, *helper, *route, *alias_route),
                                            setting_call=self.site(alias_supplier),
                                            parent_metadata_call=self.site(supplier),
                                            alias_option=alias_option, flags=self.flags(child_cls, provider),
                                            remap=self.site(remap) if mapped is not None else None)
                    mapped = mapping.get(name)
                    if mapped is None or mapped[0][0] != 'str':
                        continue
                    key = mapped[0][1]
                    if key in observed and observed[key][0] == scalar and key != name:
                        yield self.fact('declared_mapping', ordinal, slot, node, child_call, leaf,
                                        value_node, remap, key, observed, provider, switch,
                                        (*constructor_route, *helper, *route),
                                        setting_call=self.site(supplier))

    def fact(self, kind, ordinal, slot, field, child, leaf, payload, setting, key, observed,
             provider, option, helpers, **settings):
        return {'kind': kind, 'slot': (ordinal, slot, _dotted(leaf.annotation)),
                'provider': provider, 'option': option, 'observed_key': key,
                'parent_field': self.site(field), 'child_argument': self.site(child),
                'child_field': self.site(leaf), 'field_value': self.site(payload),
                'setting': self.site(setting), 'key': self.site(observed[key][1]),
                'helpers': [(self.site(call), self.site(ret)) for call, ret in helpers], **settings}


def _material_body(program):
    try:
        tree = ast.parse(program['text'])
    except SyntaxError as error:
        return None, None, [{'reason': 'python_syntax', 'detail': str(error)}]
    named = [fn.body for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name == program['name']]
    if len(named) != 1:
        return None, None, [{'reason': 'one_material_body_required'}]
    body, = named
    return tree, body, []


def _observations(material, body):
    program = material.program
    env, serializes, restores = {}, [], []
    for statement in body:
        if (isinstance(statement, ast.Assign) and len(statement.targets) == 1
                and isinstance(statement.targets[0], ast.Name)):
            env[statement.targets[0].id] = statement.value, dict(env)
            continue
        comparison = _equality(statement)
        for left, right in (comparison, comparison[::-1]) if comparison else ():
            if not isinstance(left, ast.Call) or not isinstance(left.func, ast.Attribute):
                continue
            if (expected := _dictionary(right)) is not None and not left.args and not left.keywords:
                host = material.instance(left.func.value, env)
                key = material.value_key(left.func.value, env)
                if host is not None and key is not None:
                    serializes.append((host, key, expected, left, statement))
            elif len(left.args) == 1 and not left.keywords and isinstance(left.func.value, ast.Name):
                expected = _dictionary(left.args[0])
                key = material.value_key(right, env)
                if (expected is not None and key is not None
                        and material.class_at_assert[statement].get(left.func.value.id) is key[0]):
                    restores.append((key, expected, left, statement))
        for name in _bound_names(statement):
            env.pop(name, None)

    uses = []
    for instance, key, expected, operation, assertion in serializes:
        values = {name: entry[0] for name, entry in expected.items()}
        for other, supplied, restore, check in restores:
            owner = material.owner(instance[0], (operation.func.attr, restore.func.attr))
            if owner and other == key and values == {name: entry[0] for name, entry in supplied.items()}:
                for link in material.field_links(instance, expected):
                    uses.append({**link, 'owner': owner, 'operation': operation.func.attr,
                                 'inverse': restore.func.attr, 'source': program['source'],
                                 'construction': material.site(instance[1]),
                                 'operation_call': material.site(operation), 'assertion': material.site(assertion),
                                 'inverse_call': material.site(restore), 'inverse_assertion': material.site(check)})
    return uses


def _metadata_links(programs, pairs, profiles):
    links = defaultdict(list)
    for index, pair in enumerate(pairs):
        a, b = pair['a'], pair['b']
        for left in profiles[a]:
            for right in profiles[b]:
                direct = left['kind'] == 'declared_mapping'
                remap, alias = (left, right) if direct else (right, left)
                if (remap['kind'] != 'declared_mapping' or alias['kind'] not in {'alias', 'alias_mapping'}
                        or not alias['flags'] or left['operation'] not in pair['common']):
                    continue
                shared = ('owner', 'operation', 'inverse', 'slot', 'provider')
                key = tuple(remap[field] for field in shared)
                if key != tuple(alias[field] for field in shared):
                    continue
                links[index].append({'A': programs[a]['id'], 'B': programs[b]['id'], 'relation': key,
                                     'mapped_index': a if direct else b, 'alias_index': b if direct else a,
                                     'mapped_field': remap, 'aliased_field': alias})
    return dict(links)


def ranking_relations(programs, pairs, projection, receipt_index, *, port="result"):
    """Score at the exact public metadata producer returned into each field."""
    def source_roots(index, field):
        operation = '.'.join(field['provider'])
        site = field['setting_call']
        if site['original']['status'] != 'one_original_interval':
            return ()
        expected, = site['original']['source_ranges']
        roots = []
        for row in projection['programs'][index].get(operation, ()):
            if operation not in row['targets'] or 'result' not in {port for port, _ in row['ports']}:
                continue
            for span in row['receipt']['operation_ranges']:
                coordinates = original_coordinates(programs[index]['ranges'], span)
                if (coordinates['status'] == 'one_original_interval'
                        and coordinates['source_ranges'][0] == expected):
                    roots.append(row['receipt'])
        return roots

    relations = defaultdict(dict)
    for index, links in receipt_index.items():
        for link in links:
            assert {link['mapped_index'], link['alias_index']} == {pairs[index]['a'], pairs[index]['b']}
            mapped, aliased = link['mapped_field'], link['aliased_field']
            left = source_roots(link['mapped_index'], mapped)
            right = source_roots(link['alias_index'], aliased)
            if not left or not right:
                continue
            target = '.'.join(mapped['provider'])
            atom = ('field_alias_roundtrip', link['relation'], mapped['option'],
                    aliased['alias_option'], aliased['kind'])
            key = target, atom
            if key not in relations[index]:
                relations[index][key] = {
                    'target': target, 'port': port, 'atom': atom,
                    'receipt': {'mapped_roots': left, 'aliased_roots': right, 'links': []},
                }
            relations[index][key]['receipt']['links'].append(link)
    return {index: list(rows.values()) for index, rows in relations.items()}
