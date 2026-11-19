from pathlib import PurePosixPath

from eviweave.embedded_input_dependency import host_candidates, input_dependencies


def test_issue_field_and_bound_result_identify_the_embedded_dependency():
    def material(identifier, body):
        return {'id': identifier, 'name': 'TestPolicy', 'path': f'/src/{identifier}_test.go',
                'kind': 'formal_test', 'text': 'package engine\nfunc TestPolicy() {\n' + body + '\n}',
                'parts': []}

    host = material('host', '''rules := `alpha {
    true
}
beta {
    true
}`
    handle := Create(Attach(rules))
    result := handle.Run()
    a := result.Lookup("alpha")
    b := result.Lookup("beta")
    if a.Count != b.Count { panic("count") }''')
    supply = '''rules := `parent {
    not\tchild
}
child {
    false
}`
    handle := Create(Attach (rules))
    result := handle.Run()
    if result == nil { panic("missing") }'''
    anchors, problems = host_candidates([host], 'Report Count for each evaluated item.')
    assert anchors and not problems
    modules = {PurePosixPath('/src'): 'example.org/engine'}
    offers, problems = input_dependencies(anchors, [material('supplier', supply)], modules)
    assert not problems and [o['right']['edges'] for o in offers] == [[('parent', 'child')]]
    shadow = supply.replace('result :=', '{ handle := Other()\nresult :=') + '\n}'
    assert input_dependencies(anchors, [material('other', shadow)], modules)[0] == []
