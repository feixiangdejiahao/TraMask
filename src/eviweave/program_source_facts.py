"""Local configuration facts with program-text projection UTF-8 byte ranges.

The caller visits input expressions/providers. This helper never parses or scans
a program, and its facts describe source syntax, not executed behavior. Numeric
scalars and whitespace-separated scalar strings keep their spelling;
program-shaped/non-ASCII strings retain only a kind.
"""
from pathlib import PurePosixPath
import json
import re

from .anchors import FUNCTIONS, STRINGS
from .regions import _decode_literal


ATOM = rb'(?:[A-Za-z_$][A-Za-z_0-9$]*|[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[A-Za-z_][A-Za-z_0-9]*|%)?)'
SCALAR_TEXT = re.compile(ATOM + rb'(?:[ \t]+' + ATOM + rb')*\Z')
NUMBERS = {'integer', 'integer_literal', 'int_literal', 'number', 'float', 'float_literal'}
FUNCTION_BOUNDARIES = FUNCTIONS | {
    'arrow_function', 'lambda', 'function_expression', 'func_literal',
    'closure_expression', 'generator_function', 'class', 'class_declaration',
}
SWITCHES = {'switch_statement', 'expression_switch_statement', 'type_switch_statement'}


class SourceFacts:
    def __init__(self, raw, path):
        self.raw, self.suffix = raw, PurePosixPath(path).suffix
        self.scalars, self.facts = {}, {}
        self.issues = []

    def _json_fields(self, node):
        decoded, _, _, reason = _decode_literal(self.raw, node, self.suffix)
        if reason is not None or not decoded.lstrip().startswith((b'{"', b'{ "', b'{\n', b'[')):
            return []
        try:
            data = json.loads(decoded)
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            self.issues.append({'kind': 'literal_format_rejected', 'format': 'json',
                                'projection_range': [node.start_byte, node.end_byte],
                                'reason': str(error)})
            return []
        fields = []

        def visit(value, path):
            if isinstance(value, dict):
                fields.append((('configuration_choice', 'json', path,
                                ('object', 'nonempty' if value else 'empty')),
                               node.start_byte, node.end_byte))
                for name, child in value.items():
                    visit(child, (*path, name))
            elif isinstance(value, list):
                fields.append((('configuration_choice', 'json', path, ('array', len(value))),
                               node.start_byte, node.end_byte))
                for index, child in enumerate(value):
                    visit(child, (*path, index))
            else:
                if isinstance(value, str):
                    scalar = (('string', value) if SCALAR_TEXT.fullmatch(value.encode())
                              else ('opaque_string',))
                elif value is None:
                    scalar = ('null', None)
                elif isinstance(value, bool):
                    scalar = ('boolean', value)
                else:
                    scalar = ('number', str(value))
                fields.append((('configuration_choice', 'json', path, scalar),
                               node.start_byte, node.end_byte))

        visit(data, ())
        return fields

    @staticmethod
    def _unwrap(node):
        while (node is not None and node.type in {'literal_element', 'expression_list',
                                                  'parenthesized_expression', 'jsx_expression'}
               and len(node.named_children) == 1):
            node = node.named_children[0]
        return node

    def _scalar(self, node):
        node = self._unwrap(node)
        if node is None:
            return None
        if node.id in self.scalars:
            return self.scalars[node.id]
        spelling = self.raw[node.start_byte:node.end_byte]
        value = None
        if node.type in STRINGS - {'char_literal'}:
            decoded, _, _, reason = _decode_literal(self.raw, node, self.suffix)
            if reason is None:
                value = (('string', decoded.decode('ascii')) if SCALAR_TEXT.fullmatch(decoded)
                         else ('opaque_string',))
        elif node.type in NUMBERS:
            value = ('number', spelling.decode())
        elif node.type in {'true', 'false', 'boolean_literal'}:
            value = ('boolean', spelling in {b'true', b'True'})
        elif node.type in {'none', 'null', 'nil'}:
            value = ('null', None)
        elif node.type in {'unary_operator', 'unary_expression'}:
            operands = node.named_children
            if len(operands) == 1:
                operand = self._scalar(operands[0])
                operator = self.raw[node.start_byte:operands[0].start_byte].strip()
                if operand is not None and operand[0] == 'number' and operator in {b'+', b'-'}:
                    value = ('number', operator.decode() + operand[1])
        self.scalars[node.id] = value
        return value

    def _field(self, node):
        if node.type == 'jsx_attribute':
            key, *values = node.named_children
            if key.type != 'property_identifier':
                return None
            name = self.raw[key.start_byte:key.end_byte].decode()
            value = self._scalar(values[0]) if values else ('boolean', True)
            return None if value is None else ('field_choice', name, value)
        if node.type not in {'pair', 'keyword_argument', 'keyed_element', 'field_initializer'}:
            return None
        key = (node.child_by_field_name('key') or node.child_by_field_name('name')
               or node.child_by_field_name('field'))
        key = self._unwrap(key)
        if key is None:
            return None
        static_identifier = key.type in {'property_identifier', 'field_identifier'}
        if node.type == 'keyword_argument':
            static_identifier = key.type == 'identifier'
        elif node.type == 'keyed_element':
            # A named Go composite type can itself be a map; only an explicit
            # struct type proves that an identifier key names a static field.
            owner = node.parent.parent
            kind = owner.child_by_field_name('type')
            static_identifier = key.type == 'identifier' and kind is not None and kind.type == 'struct_type'
        if static_identifier:
            name = self.raw[key.start_byte:key.end_byte].decode()
        else:
            key_value = self._scalar(key)
            if key_value is None or key_value[0] != 'string':
                return None
            name = key_value[1]
        value = self._scalar(node.child_by_field_name('value'))
        return None if value is None else ('field_choice', name, value)

    def map_value(self, key, value, owner):
        """Locate a source-proven current literal-key/scalar-value map entry.

        The map state extractor owns currentness. ``owner`` is the original
        keyed element or explicit key assignment, not the later read site.
        """
        name, scalar = self._scalar(key), self._scalar(value)
        if name is None or name[0] != 'string' or scalar is None:
            return ()
        return ((('field_choice', name[1], scalar), owner.start_byte, owner.end_byte),)

    def at(self, node):
        """Return ``(fact, start, end)`` rows owned by this visited AST node."""
        if node.id in self.facts:
            return self.facts[node.id]
        answer = []
        field = self._field(node)
        if field is not None:
            answer.append((field, node.start_byte, node.end_byte))
        if node.type in STRINGS - {'char_literal'}:
            answer.extend(self._json_fields(node))
        if node.type in {'switch_case', 'expression_case'}:
            selector = node.child_by_field_name('value')
            choices = (selector.named_children if selector.type == 'expression_list' else [selector])
            choices = [self._scalar(choice) for choice in choices]
            pending = [child for child in reversed(node.named_children) if child != selector]
            while pending:
                child = pending.pop()
                if child.type in FUNCTION_BOUNDARIES | SWITCHES:
                    continue
                if child.type == 'return_statement':
                    operands = [c for c in child.named_children if c.type != 'comment']
                    value = self._scalar(operands[0]) if len(operands) == 1 else None
                    if value is not None:
                        answer.extend((('dispatch_choice', choice, value), node.start_byte, child.end_byte)
                                      for choice in choices if choice is not None)
                else:
                    pending.extend(reversed(child.named_children))
        self.facts[node.id] = tuple(answer)
        return self.facts[node.id]
