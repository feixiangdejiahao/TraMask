"""Exercise the submitted snapshot, selection budget and final prompt together."""

import subprocess
from hashlib import sha256

import pytest

from eviweave.blobs import BlobStore
from eviweave.condition_sources import PROJECTION_BYTES
from eviweave.grounded_uses import uses
from eviweave.recover_materials import _usage_context
from eviweave.usage_closure import complete
from eviweave.validation_programs import repository_test_programs
from eviweave.validation_sessions import fragment

GUIDE = "https://docs.example.org/render/glyphs"
NEW_GUIDE = "https://docs.example.org/glyphs/render"
TESTS = "/app/tests/test_render.py"
SAMPLE = "/app/tests/palette.txt"
OUTLINE = "/app/tests/outline.py"


@pytest.fixture(scope="module")
def versions(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("usage")
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    store = BlobStore(tmp_path / "blobs")
    store.create()

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    def capture():
        git("add", "-A")
        return {
            "/app/" + path: store.put(git("show", ":" + path))
            for path in git("ls-files", "-z").decode().split("\0")[:-1]
        }

    git("init", "-q")
    modules = [root / "reader.py", root / "writer.py"]
    for module in modules:
        module.write_text(f"# {GUIDE}\nmode = 'old'\n")
    (root / "untouched.py").write_text("mode = 'other'\n")
    (root / "tests/test_render.py").write_text(
        "".join(f"def test_color_{i}():\n    assert render({i})\n\n" for i in range(10))
    )
    # Character and byte offsets are more than a full excerpt apart.
    padding = "# 0123456789 abcdefghijklmnopqrstuvwxyz\n" * 150
    (root / "tests/palette.txt").write_text(
        "前言\n" * 2500 + padding + "outline(青色)\n" + padding
    )
    (root / "tests/broken.txt").write_bytes(b"\xff")
    (root / "tests/fill.py").write_text('def test_fill():\n    assert render("fill")')
    outline = root / "tests/outline.py"
    outline.write_text('def test_outline():\n    assert render("old")')
    before = capture()
    tree = git("write-tree").decode().strip()

    for module in modules:
        module.write_text(f"# {NEW_GUIDE}\nmode = 'submitted'\n")
    outline.write_text('def test_outline():\n    assert render("new")')
    (root / "tests/fields.txt").write_text("[fill, outline]\n")
    submitted = capture()
    patch = git("diff", "--cached", tree).decode()
    modules[0].write_text("mode = 'unrecorded'\n")
    initial = {
        "files": [
            {"kind": "file", "path": p, "sha256": digest}
            for p, digest in before.items()
        ]
    }
    return submitted, initial, patch, store


@pytest.fixture
def snapshot(versions):
    submitted, initial, patch, store = versions
    previous = next(row for row in initial["files"] if row["path"] == OUTLINE)
    source = {**previous, "text": store.read(previous["sha256"]).decode()}
    result = {"sources": {"before": source}, "unparsed_sources": []}
    context = _usage_context(submitted, initial, patch, store, result)
    return context, patch, result


def test_only_recorded_versions_supply_examples_and_prior_references(snapshot):
    context, _, result = snapshot
    assert set(context.initial) == {"/app/reader.py", "/app/writer.py", OUTLINE}
    assert context.initial["/app/reader.py"] == f"# {GUIDE}\nmode = 'old'\n"
    assert context.files["/app/reader.py"] == f"# {NEW_GUIDE}\nmode = 'submitted'\n"
    assert "/app/untouched.py" not in context.files
    assert SAMPLE in context.files and "/app/tests/broken.txt" not in context.files
    (unparsed,) = result["unparsed_sources"]
    assert unparsed["path"] == "/app/tests/broken.txt"
    assert unparsed["reason"] == "source_not_utf8"


def driver_program(code):
    driver = {
        "path": "/tmp/driver.py",
        "sha256": sha256(code.encode()).hexdigest(),
        "text": code,
    }
    return fragment(
        "driver", driver, "driver", "direct_script", [[0, len(code.encode())]]
    )


def selection(context, code):
    stock = {"tests": {"path": TESTS, "raw": context.files[TESTS].encode()}}
    programs = [driver_program(code), *repository_test_programs(stock)["programs"]]
    return programs, [(0, i) for i in range(1, len(programs))]


def render(programs, pairs):
    return uses(
        [
            {"rank": rank, "A": programs[a], "B": programs[b]}
            for rank, (a, b) in enumerate(pairs, 1)
        ],
        {},
    )


def test_equal_byte_ranges_in_an_earlier_revision_do_not_hide_the_submitted_test(
    snapshot,
):
    context, patch, result = snapshot
    old = context.initial[OUTLINE].encode()
    new = context.files[OUTLINE].encode()
    assert old != new and len(old) == len(new)
    stock = {"before": {"path": OUTLINE, "raw": old}}
    programs = [
        driver_program('verify("fill")'),
        *repository_test_programs(stock)["programs"],
    ]
    pairs = [(0, 1)]
    args = programs, pairs, result["sources"], "Render outlines", patch, context
    assert complete(*args, budget=1)
    selected = programs[pairs[0][1]]
    assert selected["path"] == OUTLINE and selected["ranges"] == programs[1]["ranges"]
    assert selected["sha256"] == sha256(new).hexdigest()
    assert result["sources"]["before"]["text"] == old.decode()
    assert new.decode() in render(programs, pairs)
    assert not complete(*args)


def test_new_fixture_and_original_document_share_the_same_ten_slots(snapshot):
    context, patch, result = snapshot
    intro = "# 前言\n\n说明\n\n"
    example = '# Render glyphs\n\n    render_glyphs("色彩")'
    context.papers = {
        GUIDE: intro + example + "\n\n# 附录\n\n旧说明",
        NEW_GUIDE: "# Render glyphs\n\n    render_glyphs('postimage-only')",
    }
    programs, pairs = selection(context, 'render_glyphs("fill(红色)")')
    assert len(pairs) == 10
    sources = result["sources"]
    links = complete(programs, pairs, sources, "Render glyphs", patch, context)
    assert len(pairs) == len({b for _, b in pairs}) == 10
    assert set(links) <= set(pairs)
    added = {link["basis"]: programs[b] for (_, b), link in links.items()}
    local, cited = added["co-usage"], added["citation"]
    assert local["path"] == SAMPLE
    ((start, end),) = local["ranges"]
    raw = context.files[SAMPLE].encode()
    assert 0 < start < end < len(raw) and end - start <= PROJECTION_BYTES
    assert raw[start:end].decode() == local["text"]
    assert "outline(青色)" in local["text"] and len(local["text"]) > 6000
    assert cited["cited_by"] == ["/app/reader.py", "/app/writer.py"]
    assert cited["path"] == GUIDE and cited["text"] == example
    assert tuple(cited["ranges"][0]) == (
        len(intro.encode()),
        len((intro + example).encode()),
    )
    text = render(programs, pairs)
    for item in (local, cited):
        source = sources[item["source"]]
        assert sha256(source["text"].encode()).hexdigest() == item["sha256"]
        assert item["text"] in text
    assert NEW_GUIDE not in text and "postimage-only" not in text
    assert text.count("def test_color_") == 8


def test_unrelated_citation_does_not_enter_the_catalog_or_prompt(snapshot):
    context, patch, result = snapshot
    context.papers = {GUIDE: "# Render glyphs\n\n    render_glyphs('unused')"}
    programs, pairs = selection(context, "print(len(items))")
    original = list(pairs)
    prior_programs = list(programs)
    prior_sources = dict(result["sources"])
    assert not complete(
        programs, pairs, result["sources"], "Render glyphs", patch, context
    )
    assert pairs == original
    assert "unused" not in render(programs, pairs)
    assert programs == prior_programs
    assert result["sources"] == prior_sources


def test_competing_evidence_cannot_leave_an_extra_source_after_the_last_slot(snapshot):
    context, patch, result = snapshot
    context.papers = {GUIDE: "# Render glyphs\n\n    render_glyphs('paper')"}
    programs, pairs = selection(context, 'render_glyphs("fill(红色)")')
    pairs = pairs[:1]
    sources = result["sources"]
    existing = set(sources)
    count = len(programs)
    links = complete(
        programs, pairs, sources, "Render glyphs", patch, context, budget=1
    )
    assert len(pairs) == len(links) == 1
    assert set(pairs) == set(links)
    assert len(programs) == count + 1
    assert set(sources) == existing | {programs[pairs[0][1]]["source"]}
