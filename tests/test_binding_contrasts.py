"""Only a live captured binding can be varied at the observed consumer."""

from tests.path_fixtures import call_sites, proposals, rank_paths


def contrasts(script, donor="import decimal as make"):
    return proposals(script, donor, suffix="py")


HOST = """from decimal import Decimal as make
def check():
    value = widget(make(3))
    assert eval(encode(value)) == value
"""


def test_separate_scope_for_the_consumer_only():
    (row,) = contrasts(HOST)
    assert (row["a"], row["b"]) == (0, 1)
    assert "make(3)" in row["keep"] and "encode(value)" in row["keep"]
    assert "decimal.Decimal" in row["control"]
    assert "import decimal as make" in row["variant"]
    assert "exception" in row["read"]
    assert "result == value" in row["read"]


def test_same_spelling_alone_is_insufficient():
    assert not contrasts(HOST, "import fractions as make")
    assert not contrasts(HOST, "import decimal as other")
    assert not contrasts(HOST, 'print("import decimal as make")')
    assert not contrasts(HOST.replace("encode(value)", "encode(other)"))
    assert not contrasts(
        HOST.replace("encode(value)", "encode(value), given_namespace")
    )
    assert not contrasts(HOST.replace("check()", "check(eval)"))
    assert not contrasts(HOST.replace("check()", "check(make)"))
    assert not contrasts(HOST + "def broken(:\n")


def test_reuse_the_same_source_when_executing_statements():
    (row,) = contrasts(
        """from fractions import Fraction as amount
value = amount(2, 3)
text = as_script(value)
exec(text)
""",
        donor="import fractions as amount",
    )
    assert "exec(text)" in row["keep"]
    assert "fractions.Fraction" in row["control"]
    assert "import fractions as amount" in row["variant"]


def test_read_does_not_repeat_the_original_consumer():
    (row,) = contrasts(HOST.replace("== value", "== eval(encode(value))"))
    assert "eval(" not in row["read"] and "encode(" not in row["read"]
    assert "exception" in row["read"]
    (row,) = contrasts(HOST.replace("value", "result"))
    assert "result == result" not in row["read"]


def test_original_binding_must_survive_until_consumption():
    before = "from decimal import Decimal as make\nvalue = make(3)\n"
    read = "assert eval(encode(value)) == value\n"
    assert not contrasts(before + "make = str\n" + read)
    assert not contrasts(before + "if flag:\n    del make\n" + read)
    assert not contrasts(before + "from math import sqrt as make\n" + read)
    assert contrasts(before + read + "make = str\n")


def test_recovered_call_in_invalid_python_has_a_traceable_failure():
    # Tree-sitter can recover this call even though Python rejects the argument order.
    text = HOST + "other(x=1, 2)\n"
    program = {
        "id": "caller",
        "path": "/p/client.py",
        "text": text,
        "ranges": [[0, len(text.encode())]],
        "parts": [],
    }
    issues = []
    rows = rank_paths([program], call_sites([program]), issues=issues)
    assert rows == []
    (failure,) = issues
    assert failure["kind"] == "binding_parse_error"
    assert failure["program"] == "caller"
    assert failure["line"] == 5
