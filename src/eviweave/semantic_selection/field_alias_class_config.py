"""Link class-owned field aliases through the observed metadata round trip."""

import ast
from collections import defaultdict
from pathlib import PurePosixPath

from . import field_alias_uses as base


class _ClassConfiguredMaterial(base._Material):
    max_default_fields = 1

    def __init__(self, program, tree, host):
        super().__init__(program, tree, host)
        self.declared_names = {self.site(node)['range']: node.target.id for node in ast.walk(tree)
                               if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}

    def config_mappings(self, child, provider, fields):
        for owner in reversed(self.ancestry(child)):
            for config in owner.body:
                if not isinstance(config, ast.ClassDef) or not any(
                    inherited[:1] == provider[:1] for inherited in self.nominal_bases[config]
                ):
                    continue
                entries = {node.targets[0].id: node for node in config.body
                           if isinstance(node, ast.Assign) and len(node.targets) == 1
                           and isinstance(node.targets[0], ast.Name)}
                flags = [self.site(node) for node in entries.values()
                         if base._scalar(node.value) == ('bool', True)]
                for name, node in entries.items():
                    mapping = base._dictionary(node.value)
                    if flags and mapping and mapping.keys() <= fields.keys() and all(
                        item[0][0] == 'str' for item in mapping.values()
                    ):
                        yield name, node, mapping, flags, config

    def field_links(self, instance, observed):
        for fact in super().field_links(instance, observed):
            name = self.declared_names[fact['child_field']['range']]
            yield {**fact, 'declared_name': name}
        _, _, env, fields, outer_helpers = instance
        for ordinal, (node, value) in enumerate(fields.values()):
            child = self.instance(value, env)
            if child is None:
                continue
            child_cls, child_call, child_env, child_fields, child_helpers = child
            for provider, option, setting, route, supplier in self.options(node):
                if base._scalar(setting) != ('bool', True):
                    continue
                for alias_option, mapping_node, mapping, flags, config in self.config_mappings(child_cls, provider, child_fields):
                    for slot, (name, (leaf, payload)) in enumerate(child_fields.items()):
                        if name not in mapping:
                            continue
                        key = mapping[name][0][1]
                        value_node = self.resolve(payload, child_env)[0]
                        value_atom = base._scalar(value_node)
                        if (key == name or key not in observed or observed[key][0] != value_atom
                                or sum(atom == value_atom for atom, _, _ in observed.values()) != 1):
                            continue
                        yield self.fact('class_alias', ordinal, slot, node, child_call, leaf, value_node,
                                        mapping_node, key, observed, provider, option,
                                        (*outer_helpers, *child_helpers, *route), declared_name=name,
                                        alias_option=alias_option, flags=flags, configuration=self.site(config),
                                        setting_call=self.site(supplier), alias_entry=self.site(mapping[name][2]))


def class_config_links(programs, pairs):
    """Keep existing relations and add actual class-owned alias observations."""
    explicit, configured_profiles = [], []
    for program in programs:
        strict_uses, config_uses = [], []
        if PurePosixPath(program['path']).suffix == '.py':
            tree, body, unresolved = base._material_body(program)
            if not unresolved:
                strict_uses = base._observations(base._Material(program, tree, body), body)
                config_uses = base._observations(_ClassConfiguredMaterial(program, tree, body), body)
        explicit.append(strict_uses)
        configured_profiles.append(config_uses)
    existing = base._metadata_links(programs, pairs, explicit)

    roles = []
    for uses in configured_profiles:
        mapped, configured = defaultdict(list), defaultdict(list)
        for use in uses:
            if use['kind'] not in {'declared_mapping', 'class_alias'}:
                continue
            key = (use['owner'], use['operation'], use['inverse'],
                   (use['declared_name'], use['slot'][2]), use['provider'])
            (mapped if use['kind'] == 'declared_mapping' else configured)[key].append(use)
        roles.append((mapped, configured))

    links = defaultdict(list, existing)
    for index, pair in enumerate(pairs):
        for a, b in ((pair['a'], pair['b']), (pair['b'], pair['a'])):
            left, right = roles[a][0], roles[b][1]
            for key in sorted(left.keys() & right.keys(), key=repr):
                if key[1] not in pair['common'] or '.'.join(key[-1]) not in pair['common']:
                    continue
                for mapped in left[key]:
                    for aliased in right[key]:
                        links[index].append({'A': programs[pair['a']]['id'], 'B': programs[pair['b']]['id'],
                                             'relation': key, 'mapped_index': a, 'alias_index': b,
                                             'mapped_field': mapped, 'aliased_field': aliased})
    return dict(links)
