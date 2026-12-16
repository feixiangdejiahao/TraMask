"""A live option can reach a complete result without a result-field access."""

from tests.path_fixtures import proposals


def moves(a, *others):
    return [
        r
        for r in proposals(a, *others, issue="render tint style")
        if r["path"]["slot"] == "tint"
    ]


HOST = 'const out = render("long", {tint:"ink"}); show("result: " + out);'
OTHER = 'render("short", {tint:"snow"});'


def test_option_uses_another_input_and_one_complete_measurement():
    (r,) = moves(HOST, OTHER)
    assert 'render("long", {tint:"snow"})' in r["variant"]
    assert "complete return value" in r["read"]
    assert r["path"]["at"]["read"] and r["path"]["from_use"]["api"] == "render"
    assert not moves(HOST, OTHER, 'show(render("long", {tint:"snow"}));')
    assert moves(HOST, OTHER, 'render("long", {tint:"snow"});')
    assert not moves(HOST, OTHER.replace("short", "long"))
    assert not moves(HOST, OTHER.replace('tint:"snow"', 'meta:{tint:"snow"}'))


def test_a_log_after_replacement_does_not_observe_the_initial_value():
    assert not moves(
        HOST.replace("const", "let").replace("show(", "out=unknown(); show("), OTHER
    )
    assert not moves(HOST.replace('"result: " + out', '"out"'), OTHER)
    assert not moves(HOST, OTHER.replace('tint:"snow"', 'tint:"snow", ...more'))


def test_forward_the_same_live_field_through_both_local_adapters():
    left = "const render=(data,opt={}) => draw(data, {...opt, scale:2});"
    right = "const render=(data,prefs) => draw(data, {scale:3, ...prefs});"
    assert moves(left + HOST, right + OTHER)
    assert not moves(left + HOST, right.replace("draw", "different") + OTHER)
    assert not moves(left.replace("scale:2", 'tint:"black"') + HOST, right + OTHER)
    assert not moves(left.replace("scale:2", "...dynamic") + HOST, right + OTHER)
    assert moves(left + HOST, right.replace("scale:3", 'tint:"black"') + OTHER)


def test_hoisted_function_must_forward_the_same_actual_field_and_context():
    declaration = "function render(data, settings) { return draw(data, settings); }"
    donor = "const render = (x, prefs) => draw(x, prefs);"
    (row,) = moves(HOST + declaration, donor + OTHER)
    assert 'render("long", {tint:"snow"})' in row["variant"]
    assert not moves(
        HOST + declaration, donor.replace("draw(x, prefs)", "draw(prefs, x)") + OTHER
    )
    for body in [
        'return draw(data, {tint:"fixed"});',
        'return draw(data, {...settings, tint:"fixed"});',
        r'return draw(data, {...settings, "t\u0069nt":"fixed"});',
        'return draw("fixed", settings);',
        'settings.tint = "fixed"; return draw(data, settings);',
        "if (data) return draw(data, settings); return null;",
    ]:
        adapter = f"function render(data, settings) {{ {body} }}"
        assert not moves(adapter + HOST, adapter + OTHER)


def test_parameter_names_do_not_create_a_fresh_input_or_hide_an_observation():
    first = "const render = (data, opt) => draw(data, opt);"
    renamed = "const render = (payload, prefs) => draw(payload, prefs);"
    named = "function render(item, settings) { return draw(item, settings); }"
    observed = HOST.replace("ink", "snow")
    for adapter in (renamed, named):
        assert moves(first + HOST, adapter + OTHER)
        assert not moves(first + HOST, adapter + observed)
        assert not moves(first + HOST, first + OTHER, adapter + observed)


def test_named_function_lookup_respects_lexical_shadowing():
    top = "function render(data, opt) { return draw(data, opt); }"
    hidden = "function render(x, y) { return draw(x, {}); }"
    assert moves(top + HOST + " { " + hidden + " }", top + OTHER)
    assert not moves(top + " { " + hidden + HOST + " }", top + OTHER)
