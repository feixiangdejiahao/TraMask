from tests.path_fixtures import proposals


def project(host, *donors, suffix="py"):
    return proposals(host, *donors, suffix=suffix)


def test_only_the_second_input_changes_on_the_same_live_receiver():
    host = 'store.refresh(key, "前");\nstore.refresh(key, "前");'
    donor = 'const r = store.refresh(key, "后");\nprint(r.count);'
    (row,) = project(host, donor, suffix="ts")
    assert 'store.refresh(key, "前")' in row["keep"]
    assert 'store.refresh(key, "前")' in row["control"]
    assert 'store.refresh(key, "后")' in row["variant"]
    assert "r.count" in row["read"]
    assert (row["host"], row["donor"]) == ("U1", "X1")


WRAPPER = """def checked(self, *inputs):
    r = self.refresh(*inputs, verify=True)
    x = parse(r.body)
    return x
def run(self):
    self.checked(key, "old")
    self.checked(key, "old")
"""
DONOR = """def run_once(self):
    r = self.refresh(key, "new")
    print(r.body)
"""


def test_forwarder_additions_are_only_used_for_shared_priming():
    (row,) = project(WRAPPER, DONOR)
    assert 'self.checked(key, "old")' in row["keep"]
    assert 'self.refresh(key, "old")' in row["control"]
    assert 'self.refresh(key, "new")' in row["variant"]
    assert "parse(r.body)" in row["read"]
    same_api = DONOR.replace("refresh", "checked")
    (direct,) = project(WRAPPER, DONOR, same_api)
    assert direct["donor"] == "X2"


def test_no_cross_scope_repeats_or_unproven_transfers():
    assert not project(WRAPPER.replace("self.checked", "r = self.checked"), DONOR)
    assert not project(WRAPPER.replace("refresh(*inputs", "refresh(*other"), DONOR)
    assert not project(
        WRAPPER.replace(
            '    self.checked(key, "old")\n',
            '    self.checked(key, "old")\ndef other(self):\n',
            1,
        ),
        DONOR,
    )
    assert not project(WRAPPER, DONOR.replace("key", "another"))
    assert not project(WRAPPER, DONOR.replace("r.body", "r"))
    assert not project(WRAPPER + '    self.refresh(key, "new")\n', DONOR)
