from eviweave.state_transition_pairs import state_transition_pairs


def program(name, writes, use):
    body = (
        f"func {name}(t *testing.T) {{\n"
        "store := newStore()\n"
        "batch := store.Entry()\n"
        + "\n".join(f'batch.Insert("{v}")' for v in writes)
        + "\nstore.Save(batch)\n"
        "id := batch.Position()\n"
        + use
        + "\n}"
    )
    header = "package queue\n"
    text = header + body
    return {
        "id": name,
        "path": "queue/store_test.go",
        "kind": "formal_test",
        "text": text,
        "ranges": [[0, len(text)]],
        "body_range": [len(header), len(text)],
        "parts": [],
    }


def test_offset_and_subscribed_position_ignore_update_counts_and_keep_channel_identity():
    offset = program("TestOffset", ["one"], "store.Wait(id+1)")
    subscribe = program("TestRead", ["one", "two"], "ch := store.Subscribe(id)\n<-ch")
    offers, issues = state_transition_pairs([offset, subscribe])
    assert not issues
    assert [(r["kind"], r["A"], r["B"]) for r in offers] == [
        ("offset_subscription", "TestOffset", "TestRead")]
    assert len(offers[0]["left"]["changes"]) == 1
    assert len(offers[0]["right"]["changes"]) == 2

    other_channel = program("TestRead", ["one", "two"], "ch := store.Subscribe(id)\n<-other")
    assert state_transition_pairs([offset, other_channel]) == ([], [])
