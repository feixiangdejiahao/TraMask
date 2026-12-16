"""Exact source-bound Go instantiations shared by H and F.

The declaration index owns binding. These descriptors only preserve syntax and
project its coordinates; type arguments are static conditions, never values.
"""


def describe_call(source, node, declaration, nominal):
    function = node.child_by_field_name('function') or node.child_by_field_name('type')
    types = node.child_by_field_name('type_arguments')
    if types is None and function.type not in {'generic_type', 'index_expression'}:
        return None
    base = function if types is not None else function.child_by_field_name('type') or function.child_by_field_name('operand')
    types = types or function.child_by_field_name('type_arguments')
    type_nodes = ([n for n in types.named_children if n.type != 'comment'] if types is not None else
                  [function.child_by_field_name('index')])
    args = node.child_by_field_name('arguments')
    values = ([n for n in args.named_children if n.type != 'comment'] if args is not None
              else [node.child_by_field_name('operand')])
    span = lambda n: [n.start_byte, n.end_byte]
    return {'source': source.sid, 'sha256': source.sha, 'range': span(node), 'ast_type': node.type,
            'declaration': declaration, 'nominal': nominal, 'name': declaration['name'],
            'callee_range': span(function), 'base_range': span(base),
            'type_argument_ranges': [span(n) for n in type_nodes],
            'argument_ranges': [span(n) for n in values],
            'certainty': 'source_bound_generic_callable_not_execution'}


def closed_call_sites(program, call_sites):
    """Only a complete call within one original interval can be authorized."""
    result, offset = {}, 0
    for a, b in program['ranges']:
        for site in call_sites:
            if site['source'] != program['source'] or site['sha256'] != program['sha256']:
                continue
            x, y = site['range']
            if a <= x < y <= b:
                shift = lambda span: [span[0] - a + offset, span[1] - a + offset]
                result[tuple(shift(site['range']))] = {
                    **site, 'source_range': site['range'], 'range': shift(site['range']),
                    'callee_range': shift(site['callee_range']), 'base_range': shift(site['base_range']),
                    'type_argument_ranges': [shift(r) for r in site['type_argument_ranges']],
                    'argument_ranges': [shift(r) for r in site['argument_ranges']]}
        offset += b - a + 1
    return result
