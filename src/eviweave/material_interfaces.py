"""Source-backed interface hints for material admission, not execution types.

Known receiver origins can distinguish same-named methods. Unknown origins
remain unknown. Python exported bound methods additionally connect a module
entry to its instance interface. Historical bodies are never replaced.
"""
import ast
from collections import defaultdict
from pathlib import PurePosixPath

from .anchors import _parser
from .uniform_material_selection import _freeze


def _dotted(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        parent = _dotted(node.value)
        return parent + '.' + node.attr if parent else None
    return None


class InterfaceNames:
    def __init__(self, sources, submitted):
        self.paths = {}
        for sid, source in sorted(sources.items()):
            if submitted.get(source['path']) == source['sha256']:
                self.paths.setdefault(source['path'], (sid, source['text']))
        self.python_modules = defaultdict(set)
        for path in self.paths:
            if not path.endswith('.py'):
                continue
            pieces = list(PurePosixPath(path).parts)[1:]
            pieces[-1] = pieces[-1][:-3]
            if pieces[-1] == '__init__':
                pieces.pop()
            for at in range(len(pieces)):
                self.python_modules['.'.join(pieces[at:])].add(path)
        self.module_cache, self.program_cache, self.go_cache = {}, {}, {}
        self.issues = []
        self.receipts = []

    def python_module(self, module):
        if module in self.module_cache:
            return self.module_cache[module]
        candidates = self.python_modules[module]
        if len(candidates) != 1:
            return None
        path, = candidates
        sid, text = self.paths[path]
        try:
            tree = ast.parse(text)
        except SyntaxError as error:
            self.issues.append({'source': sid, 'reason': 'python_parse_error', 'line': error.lineno})
            self.module_cache[module] = None
            return None
        aliases, objects, classes = {}, {}, {}
        package = module if path.endswith('/__init__.py') else module.rpartition('.')[0]
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                parent = package.split('.')[:len(package.split('.')) - node.level + 1] if node.level else []
                target = '.'.join([*parent, *([] if node.module is None else [node.module])])
                for item in node.names:
                    if item.name != '*':
                        aliases[item.asname or item.name] = target + '.' + item.name
            elif isinstance(node, ast.Import):
                for item in node.names:
                    aliases[item.asname or item.name.split('.')[0]] = item.name if item.asname else item.name.split('.')[0]
            elif isinstance(node, ast.ClassDef):
                classes[node.name] = {'methods': {x.name for x in node.body
                    if isinstance(x, (ast.FunctionDef, ast.AsyncFunctionDef))},
                    'bases': [_dotted(x) for x in node.bases if _dotted(x)]}
            elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for target in targets:
                    if not isinstance(target, ast.Name):
                        continue
                    if isinstance(node.value, ast.Call) and _dotted(node.value.func):
                        objects[target.id] = _dotted(node.value.func)
                    elif isinstance(node.value, ast.Attribute) and isinstance(node.value.value, ast.Name):
                        if node.value.value.id in objects:
                            owner = objects[node.value.value.id]
                            head, _, tail = owner.partition('.')
                            owner = aliases.get(head, module + '.' + head) + ('.' + tail if tail else '')
                            aliases[target.id] = owner + '.' + node.value.attr
                            self.receipts.append({'kind': 'exported_bound_method', 'source': sid,
                                'line': node.lineno, 'export': module + '.' + target.id,
                                'target': aliases[target.id]})
                    elif isinstance(node.value, ast.Name):
                        aliases[target.id] = aliases.get(node.value.id, module + '.' + node.value.id)
        value = {'aliases': aliases, 'classes': classes, 'source': sid}
        self.module_cache[module] = value
        return value

    def canonical(self, name):
        redirected = set()
        while True:
            parts = name.split('.')
            for at in range(len(parts) - 1, 0, -1):
                owner, member = '.'.join(parts[:at]), parts[at]
                module = self.python_module(owner)
                if module is None or member not in module['aliases']:
                    continue
                target = module['aliases'][member]
                # A self-named re-export expands the package member once.
                if target.startswith(f'{owner}.{member}.') and (name == target or name.startswith(target + '.')):
                    return name
                replacement = '.'.join([target, *parts[at + 1:]])
                if replacement == name:
                    return name
                edge = owner, member
                if edge in redirected:
                    self.issues.append({'reason': 'cyclic_python_export', 'name': name})
                    return name
                redirected.add(edge)
                name = replacement
                break
            else:
                return name

    def python_class(self, name):
        name = self.canonical(name)
        module, _, short = name.rpartition('.')
        model = self.python_module(module)
        return None if model is None else model['classes'].get(short)

    def method_owner(self, owner, method, visiting=frozenset()):
        owner = self.canonical(owner)
        if owner in visiting:
            return owner
        model = self.python_class(owner)
        if model is None or method in model['methods']:
            return owner
        module = owner.rpartition('.')[0]
        inherited = []
        for base in model['bases']:
            resolved = self.canonical(module + '.' + base)
            if self.python_class(resolved) is not None:
                inherited.append(self.method_owner(resolved, method, visiting | {owner}))
        return inherited[0] if len(set(inherited)) == 1 else owner

    def go_signatures(self, path, text):
        key = path, text
        if key in self.go_cache:
            return self.go_cache[key]
        raw = text.encode()
        root = _parser('.go').parse(raw).root_node
        functions, methods, concrete = {}, {}, set()
        def spelling(node):
            return '' if node is None else raw[node.start_byte:node.end_byte].decode()
        def result_type(node):
            result = node.child_by_field_name('result')
            if result is None:
                return None
            if result.type == 'parameter_list':
                if len(result.named_children) != 1:
                    return None
                result = result.named_children[0].child_by_field_name('type')
            value = spelling(result).lstrip('*')
            return value if value.isidentifier() and value not in {'error', 'string', 'bool', 'int', 'any'} else None
        for node in root.named_children:
            if node.has_error:
                continue
            if node.type == 'function_declaration':
                functions[spelling(node.child_by_field_name('name'))] = result_type(node)
            elif node.type == 'method_declaration':
                receiver = node.child_by_field_name('receiver').named_children[0].child_by_field_name('type')
                owner = spelling(receiver).lstrip('*')
                methods[owner, spelling(node.child_by_field_name('name'))] = result_type(node)
        todo = [root]
        while todo:
            node = todo.pop()
            if node.type == 'type_spec':
                type_node = node.child_by_field_name('type')
                if type_node is not None and type_node.type == 'struct_type':
                    concrete.add(spelling(node.child_by_field_name('name')))
            todo.extend(node.named_children)
        answer = functions, methods, concrete
        self.go_cache[key] = answer
        return answer

    def program_model(self, program):
        key = program['path'], program['text']
        if key in self.program_cache:
            return self.program_cache[key]
        if program['path'].endswith('.go'):
            answer = self.go_signatures(*key)
        elif program['path'].endswith('.py'):
            try:
                tree = ast.parse(program['text'])
            except SyntaxError as error:
                self.issues.append({'program': program['id'], 'reason': 'python_parse_error', 'line': error.lineno})
                answer = set()
            else:
                classes = [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
                rebound = {node.id for node in ast.walk(tree)
                           if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
                rebound.update(node.arg for node in ast.walk(tree) if isinstance(node, ast.arg))
                rebound.update(node.name for node in ast.walk(tree)
                               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))
                answer = {name for name in classes if classes.count(name) == 1 and name not in rebound}
        else:
            answer = None
        self.program_cache[key] = answer
        return answer

    def receiver_type(self, program, recipe):
        recipe = _freeze(recipe)
        if not isinstance(recipe, tuple) or not recipe:
            return None
        tag = recipe[0]
        if tag == 'definition':
            return self.receiver_type(program, recipe[2])
        if tag == 'expression_list':
            children = [child[1] for child in recipe[1] if child[0] is None]
            return self.receiver_type(program, children[0]) if len(children) == 1 else None
        if tag == 'call':
            name = recipe[1]
            if program['path'].endswith('.py'):
                resolved = self.canonical(name)
                if self.python_class(resolved) is not None:
                    return resolved
                if name in self.program_model(program):
                    return 'python:' + program['path'] + ':' + name
            elif program['path'].endswith('.go'):
                functions, methods, _ = self.program_model(program)
                owner = self.receiver_type(program, recipe[2])
                type_name = methods.get((owner.rsplit(':', 1)[-1], name)) if owner else functions.get(name)
                if type_name is not None:
                    return 'go:' + str(PurePosixPath(program['path']).parent) + ':' + type_name
            return None
        if tag == 'unary_expression':
            children = [value for role, value in recipe[1] if role == 'operand']
            return self.receiver_type(program, children[0]) if children else None
        if tag == 'composite_literal' and program['path'].endswith('.go'):
            node = next((value for role, value in recipe[1] if role == 'type'), None)
            if node and node[0] in {'type_identifier', 'unresolved_reference'}:
                return 'go:' + str(PurePosixPath(program['path']).parent) + ':' + node[1]
        return None

    def interface(self, program, row):
        api = row['api']
        if program['path'].endswith('.py'):
            resolved = self.canonical(api)
            owner, _, method = resolved.rpartition('.')
            if self.python_class(owner) is not None:
                return self.method_owner(owner, method) + '.' + method
        receiver = [atom[1] for port, atoms in row['ports'] if port == 'receiver'
                    for atom in atoms if atom[0] == 'value']
        if len(receiver) == 1:
            owner = self.receiver_type(program, receiver[0])
            if owner:
                method = api.rsplit('.', 1)[-1]
                if program['path'].endswith('.py') and not owner.startswith('python:'):
                    owner = self.method_owner(owner, method)
                return owner + '.' + method
        return None
