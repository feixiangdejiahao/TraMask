import ast
import hashlib

from eviweave.material_connection_search import ConnectionIndex
from eviweave.material_interfaces import InterfaceNames
from eviweave.program_search import program_profile
from eviweave.uniform_material_selection import project_material_ports
from eviweave.validation_materials import _python_edit_guards


def port_rows(text, path='probe.py'):
    program = {'id': 'probe', 'path': path, 'text': text}
    guidance = {'api_names': [], 'operation_contract': {'operation_names': []}, 'issue': ''}
    projection = project_material_ports([program], [program_profile(program)], guidance)
    return program, projection['programs'][0]


def test_source_editor_helper_mutates_shared_lines_before_write():
    code = '''path = "src/layout.ts"
with open(path) as f:
    lines = f.readlines()
def replace_line(n, old, new):
    idx = n - 1
    assert old in lines[idx]
    lines[idx] = lines[idx].replace(old, new)
replace_line(2, "old", "new")
with open(path, "w") as f:
    f.writelines(lines)
print("done")
'''
    assert _python_edit_guards(ast.parse(code))
    checked = code + '\nassert "new" in open(path).read()\n'
    assert not _python_edit_guards(ast.parse(checked))


def test_source_editor_passes_mutable_text_to_helper():
    code = '''from pathlib import Path
p = Path("src/module.py")
lines = p.read_text().splitlines()
def change(items):
    assert "old" in items[0]
    items[0] = items[0].replace("old", "new")
change(lines)
p.write_text("\\n".join(lines))
'''
    assert _python_edit_guards(ast.parse(code))


def test_exported_bound_method_matches_instance_interface():
    text = '''class Converter:
    def parse(self, value):
        return value
global_converter = Converter()
parse = global_converter.parse
'''
    sha = hashlib.sha256(text.encode()).hexdigest()
    model = InterfaceNames({'s': {'path': '/app/pkg/__init__.py', 'sha256': sha, 'text': text}},
                           {'/app/pkg/__init__.py': sha})
    program, rows = port_rows('import pkg\npkg.parse(1)\nc = pkg.Converter()\nc.parse(2)\n')
    a = model.interface(program, rows['pkg.parse'][0])
    b = model.interface(program, rows['parse'][0])
    assert a == b == 'pkg.Converter.parse'


def test_reexport_with_same_submodule_name_resolves_without_suffix_growth():
    files = {
        '/app/pkg/__init__.py': 'from .parse import parse\n',
        '/app/pkg/parse.py': 'def parse(val):\n    return val\n',
    }
    versions = {path: hashlib.sha256(text.encode()).hexdigest() for path, text in files.items()}
    sources = {path: {'path': path, 'sha256': versions[path], 'text': text}
               for path, text in files.items()}
    names = InterfaceNames(sources, versions)
    assert names.canonical('pkg.parse') == 'pkg.parse.parse'
    assert names.canonical('pkg.parse.parse') == 'pkg.parse.parse'


def test_different_receiver_classes_have_different_interface_hints():
    program, rows = port_rows('''class Mailbox: pass
class Socket: pass
a = Mailbox()
b = Socket()
a.send(1)
b.send(2)
''')
    model = InterfaceNames({}, {})
    assert {model.interface(program, row) for row in rows['send']} == {
        'python:probe.py:Mailbox.send', 'python:probe.py:Socket.send'}
    unknown, calls = port_rows('def probe(value):\n    value.send(1)\n')
    assert model.interface(unknown, calls['send'][0]) is None


def test_go_helper_return_distinguishes_receiver_without_assuming_tuple_slot():
    program, rows = port_rows('''package p
type DB struct{}
type Other struct{}
func openDB() *DB { return &DB{} }
func openOther() *Other { return &Other{} }
func uncertain() (*DB, error) { return nil, nil }
func test() {
 a := openDB(); b := openOther(); c, _ := uncertain()
 a.Wait(1); b.Wait(1); c.Wait(1)
}
''', '/app/test.go')
    model = InterfaceNames({}, {})
    assert {model.interface(program, row) for row in rows['Wait']} == {
        'go:/app:DB.Wait', 'go:/app:Other.Wait', None}


def test_admission_rejects_proven_receiver_mismatch_but_preserves_unknown():
    programs = [{'id': str(i), 'path': 'probe.py', 'parts': [], 'text': text}
        for i, text in enumerate([
            'class Mailbox: pass\na = Mailbox()\na.send(1)\n',
            'class Socket: pass\nb = Socket()\nb.send("text")\n',
            'def check(obj):\n    obj.send("text")\n'])]
    guidance = {'api_names': ['send'], 'operation_contract': {'operation_names': []}, 'issue': ''}
    projection = project_material_ports(programs, [program_profile(p) for p in programs], guidance)
    index = ConnectionIndex(programs, projection, {}, {})
    pairs = [{'a': 0, 'b': b, 'common': ['send'], 'bytes': 100} for b in [1, 2]]
    agents, selected, _, _ = index.constrain([0], pairs, {}, interfaces=True, linked=True)
    assert agents == [0]
    assert [(row['a'], row['b']) for row in selected] == [(0, 2)]
