"""Contrasts recovered from repeated uses, including samples embedded in code."""

from eviweave.usage_variants import proposals


def program(text, kind="formal_test"):
    return {"kind": kind, "text": text}


def test_argument_binding_can_change_in_either_direction():
    direct = program("listen(callback)\nlisten(callback, priority)")
    nested = program("listen(callback(a))\nlisten(callback(b))", "repository_test")
    programs = [direct, nested, program("poll()")]
    for a, b in [(0, 1), (1, 0)]:
        result = proposals(
            programs, [(a, 2)], "listen(callback)", "+listen(callback(a))"
        )
        assert result == [(1, a, b, ["callback", "listen"])]


def test_prefix_in_embedded_sample_can_follow_an_expression():
    programs = [
        program(r'parse("@route north\n@route north")', "direct_script"),
        program("parse(empty)"),
        program(r'parse("draw() @route north\n")'),
    ]
    result = proposals(programs, [(0, 1)], "@route north", "+draw() @route north")
    assert result == [(1, 0, 2, ["north", "route"])]


def test_method_reference_and_member_access_do_not_supply_a_bare_argument():
    programs = [
        program("send(queue[item]); send(queue[index]); queue.push(a); queue.push(b)"),
        program("flush()"),
        program("send(queue.head); typeof queue.push"),
    ]
    patch = "+send(queue[item]); send(queue.head); queue.push(a); typeof queue.push"
    assert proposals(programs, [(0, 1)], "", patch) == []


def test_requires_a_repeated_use_and_an_uncovered_test_in_the_postimage():
    nested = program("read(field(a))")
    repeated = program("read(field(a))\nread(field(b))")
    direct = program("read(field)")
    other = program("poll()")
    declaration = program("read(field)", "source_declaration")
    patch = "+read(field(a))\n+read(field)"
    for programs in [
        [nested, other, direct],
        [repeated, direct, direct],
        [repeated, other, declaration],
    ]:
        assert proposals(programs, [(0, 1)], "", patch) == []
    removed = "+read(field(a))\n-read(field)"
    assert proposals([repeated, other, direct], [(0, 1)], "", removed) == []


def test_repeating_a_supported_binding_does_not_raise_its_priority():
    host = program("listen(callback(a));" * 6)
    other = program("poll()")
    donor = program("listen(callback)")
    result = proposals([host, other, donor], [(0, 1)], "listen(callback)", "+listen(callback(a))")
    assert result == [(1, 0, 2, ["callback", "listen"])]
