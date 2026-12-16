from hashlib import sha256

from eviweave.grounded_neighbors import neighbors


def find(*bodies, restricted=False):
    programs, sources = [], {}
    for i, body in enumerate(bodies):
        data = ("# 入口\n" + body).encode()
        digest = sha256(data).hexdigest()
        sources[i] = {"text": data.decode(), "sha256": digest}
        programs.append(
            {
                "id": i,
                "kind": "repository_test",
                "source": i,
                "sha256": digest,
                "body_range": [len("# 入口\n".encode()), len(data)],
                "path": f"sample{i}.ts",
                "name": f"case {i}",
            }
        )
    doc = {"input_scope": "projection"} if restricted else {}
    return list(neighbors([(1, doc, {"A": 0, "B": 1}, [], [])], programs, sources))


def test_nearest_unique_shared_call_respects_real_operands_and_source_bounds():
    cases = (
        "out = transform()\nkey = 5",
        "unrelated()",
        "out = transform()\nkey = 1",
        "out = transform()\nkey = 5\nread(out)",
        "other = transform()\nkey = 5\nread(other)",
    )
    [match] = find(*cases)
    assert (match["side"], match["test"], match["anchor"]) == ("A", 3, "key = 5")
    assert not find(*cases, restricted=True)


def test_ties_and_names_alone_are_insufficient():
    assert not find("a = parse()", "skip()", "b = parse()")
    assert not find("a = parse()", "skip()", "a = parse()\nx", "a = parse()\ny")
