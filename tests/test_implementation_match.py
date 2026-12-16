from eviweave.cited_examples import example, passages
from eviweave.usage_closure import _classes, _implementations


def test_python_bases_keep_qualifiers_and_skip_class_keywords():
    source = """class Cache(data.Store[K, V], metrics.Observed, strict=True, metaclass=Meta):
    def read(self): pass
"""
    assert [base for base, *_ in _classes(source, ".py")] == [
        "data.Store",
        "metrics.Observed",
    ]


def test_typescript_extends_excludes_type_arguments_and_implements():
    code = (
        "class Cache extends data.Store<K, V> implements Reader, Writer { read() {} }"
    )
    assert [base for base, *_ in _classes(code, ".ts")] == ["data.Store"]


def test_implementation_match_requires_same_base_and_counts_each_method_once():
    host = {
        "path": "/app/tests/fixture.py",
        "text": """class Original(client.Stream):
    def read(self): pass
    def close(self): pass
""",
    }
    tests = {
        "/app/tests/transport.py": """class Other(client.Transport):
    def read(self): pass
    def close(self): pass
""",
        "/app/tests/recording.py": """class Recorded(client.Stream):
    def read(self): record("read")
    def close(self): record("close")
    def flush(self): record("flush")
""",
    }
    (match,) = _implementations([], {0: host}, {0}, tests, {})
    score, _, (_, path, _), names = match
    assert path == "/app/tests/recording.py"
    assert names == ["client.Stream", "close", "flush", "read"]
    assert score == 3


def test_heading_and_example_share_one_bonus_and_ties_use_source_order():
    first = "https://docs.example/read/cache/a"
    second = "https://docs.example/read/cache/b"
    initial = {"one.py": first + " " + second, "two.py": second + " " + first}
    papers = {first: "# Cache\n\ncache xyz", second: "# Cache\n\n    cache"}
    rows = passages("read cache", papers, papers)
    assert [row["matches"] for row in rows] == [2, 2]
    url, _ = example("read cache", initial, papers)
    assert url == first
