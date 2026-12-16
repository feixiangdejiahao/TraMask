from eviweave.grounded_uses import uses


def part(text, kind="direct_script"):
    return {"kind": kind, "name": "example", "path": "fragment.py", "text": text}


def test_shared_calls_keep_their_inputs_and_distant_reads():
    filler = "# an unrelated operation in this trace\n" * 200
    script = (
        filler
        + "value = 42\n"
        + filler
        + "result = process(value)\n"
        + filler
        + "print(result.done)\n"
        + filler
        + "reset()\n"
        + filler
    )
    pairs = [
        {"rank": 1, "A": part(script), "B": part("process()")},
        {"rank": 3, "A": part("restart()"), "B": part(script)},
    ]
    body = uses(
        pairs,
        {
            "1": "Host P1.A L402 process(value) may feed print(result.done) <- donor P1.B L1 process()",
            "3": "P3.B L804 reset()",
        },
    )
    assert "P1.A = P3.B" in body
    assert "value = 42" in body and body.count("result = process(value)") == 1
    assert "print(result.done)" in body and "reset()" in body
    assert (
        body.index("process(value)")
        < body.index("print(result.done)")
        < body.index("reset()")
    )
    assert "[excerpt from L" in body and len(body) < len(script)


def test_long_declaration_uses_the_other_side_to_locate_the_invoked_member():
    other = "    # long documentation\n" * 200
    source = (
        "class System:\n"
        + other
        + "    def submit(self, x=42):\n        return x\n"
        + other
    )
    call = "print(system.submit())"
    body = uses(
        [{"rank": 2, "A": part(call), "B": part(source, "source_declaration")}], {}
    )
    assert "def submit(self, x=42):\n        return x" in body
    assert call in body and len(body) < len(source)


def test_short_scripts_preserve_exact_source_even_without_locations():
    text = "value = [3, 1, 3]\n" * 220 + "show(value)"
    body = uses([{"rank": 1, "A": part(text), "B": part("apply()")}], {})
    assert text in body


def test_additional_distant_consumers_follow_their_own_call():
    filler = "# setup for an independent check\n" * 500
    script = (
        "r = run_request()\nlog(r.status)\n"
        + filler
        + "parse(r.stdout)\n"
        + filler
        + "save(r.errors)\n"
        + filler
    )
    result = uses(
        [{"rank": 1, "A": part(script), "B": part("other()")}],
        {
            "1": "Host P1.A L1 run_request() may feed log(r.status) | also reads parse(r.stdout) | also reads save(r.errors) <- donor P1.B L1 other()"
        },
    )
    assert "log(r.status)" in result
    assert "parse(r.stdout)" in result and "save(r.errors)" in result
    assert len(result) < len(script)
