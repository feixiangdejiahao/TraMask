"""Real Docker + Git behavior tests for persistent read-only container caching & pool eviction."""

from __future__ import annotations

import concurrent.futures
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eviweave.execution import BaseRepoReader, CheckpointContainerPool, run_in_checkpoint  # noqa: E402
from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs  # noqa: E402


def _docker_container_exists(name: str) -> bool:
    proc = subprocess.run(
        ["docker", "inspect", name],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode == 0


def test_base_repo_reader_empty_and_idempotent_close():
    br = BaseRepoReader()
    assert br.active_containers == {}
    assert "invalid or empty" in br.read_lines_at(image_id="unused", head="HEAD", rel_path="./../etc/passwd")
    br.close()
    br.close()  # idempotent


def test_base_repo_reader_persistent_container_caching_search_and_cleanup():
    tasks, _, delivered_slots, base_slots = load_blind_case_inputs(["S064"])
    assert "S064" in base_slots
    assert tasks["S064"]["submitted_patch"].strip()
    b_cp = base_slots["S064"]["__base_slot__"]["checkpoint"]
    b_img, b_head = str(b_cp["image_id"]), str(b_cp["head"])

    with BaseRepoReader() as br:
        tree = br._get_commit_tree(b_img, b_head)
        assert len(tree) > 10
        assert len(br.active_containers) == 1
        (ckey, cname) = next(iter(br.active_containers.items()))
        assert ckey == b_img  # Keyed strictly by image_id

        insp = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}} {{.HostConfig.ReadonlyRootfs}}", cname],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert insp.returncode == 0
        assert insp.stdout.strip() == "true true"

        # `./` path normalization + omitted end_line with start_line > 120 + caching
        pkg1 = br.read_lines_at(image_id=b_img, head=b_head, rel_path="./package.json", start_line=1)
        pkg2 = br.read_lines_at(image_id=b_img, head=b_head, rel_path="package.json", start_line=1)
        assert pkg1 == pkg2 and "FILE package.json" in pkg1
        assert (b_img, b_head, "package.json") in br._ckpt_file_cache

        assert br.file_exists_at(image_id=b_img, head=b_head, rel_path="./package.json") is True
        assert br.file_exists_at(image_id=b_img, head=b_head, rel_path="__missing_eviweave__.ts") is False
        assert "ERROR: file not found" in br.read_lines_at(
            image_id=b_img, head=b_head, rel_path="__missing_eviweave__.ts", start_line=1, end_line=10
        )

        # `search_at` handles `-`-prefixed patterns cleanly via `-e` and caches hits
        s1 = br.search_at(image_id=b_img, head=b_head, pattern="QueryClient")
        s2 = br.search_at(image_id=b_img, head=b_head, pattern="QueryClient")
        assert s1 == s2 and "QueryClient" in s1
        assert (b_img, b_head, "QueryClient", "") in br._search_cache
        dash_res = br.search_at(image_id=b_img, head=b_head, pattern="--version")
        assert "ERROR: git grep failed" not in dash_res

        assert br.symbol_exists_at(image_id=b_img, head=b_head, symbol="QueryClient") is True
        assert br.symbol_exists_at(image_id=b_img, head=b_head, symbol="--nonexistent-flag") is False
        assert br.active_containers == {b_img: cname}

    assert br.active_containers == {}
    assert not _docker_container_exists(cname)
    with pytest.raises(RuntimeError, match="already closed"):
        br._ensure_container(b_img)


def test_base_repo_reader_concurrent_single_flight_and_error_propagation():
    _, _, _, base_slots = load_blind_case_inputs(["S064"])
    b_cp = base_slots["S064"]["__base_slot__"]["checkpoint"]
    b_img, b_head = str(b_cp["image_id"]), str(b_cp["head"])
    cname_seen: str | None = None

    with pytest.raises(ValueError, match="intentional_failure"):
        with BaseRepoReader() as br:
            def _worker(idx: int) -> tuple[int, str, bool]:
                tree = br._get_commit_tree(b_img, b_head)
                pkg = br.read_lines_at(image_id=b_img, head=b_head, rel_path="package.json", start_line=1, end_line=20)
                sym = br.symbol_exists_at(image_id=b_img, head=b_head, symbol="QueryClient")
                return len(tree), pkg, sym

            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                results = list(ex.map(_worker, range(8)))

            assert len({r[0] for r in results}) == 1 and results[0][0] > 10
            assert len({r[1] for r in results}) == 1 and "FILE package.json" in results[0][1]
            assert all(r[2] is True for r in results)
            assert len(br.active_containers) == 1
            cname_seen = next(iter(br.active_containers.values()))
            assert _docker_container_exists(cname_seen)

            # Single-flight error propagation: failing key propagates RuntimeError to all waiters without retrying
            with pytest.raises(RuntimeError, match="git ls-tree failed"):
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex2:
                    list(ex2.map(lambda _: br._get_commit_tree(b_img, "0000000000000000000000000000000000000000"), range(4)))
            assert (b_img, "0000000000000000000000000000000000000000") in br._ckpt_tree_errors

            raise ValueError("intentional_failure")

    assert cname_seen is not None
    assert not _docker_container_exists(cname_seen)


def test_load_blind_case_inputs_need_submitted_patch_flag_and_atexit():
    # need_submitted_patch=False skips S062 `delivered` git diff entirely!
    with BaseRepoReader() as br:
        tasks_no_patch, _, _, base_slots = load_blind_case_inputs(["S062"], repo_reader=br, need_submitted_patch=False)
        assert tasks_no_patch["S062"]["submitted_patch"] == ""
        assert br.active_containers == {}  # ZERO delivered containers spun up!

    script = (
        "import concurrent.futures, json, sys\n"
        "sys.path.insert(0, %r); sys.path.insert(0, %r)\n"
        "from eviweave.execution import BaseRepoReader\n"
        "from research.v6_host_graft_20261206.case_inputs import load_blind_case_inputs\n"
        "br = BaseRepoReader()\n"
        "_, _, dslots, bslots = load_blind_case_inputs(['S064'], repo_reader=br)\n"
        "b_cp = bslots['S064']['__base_slot__']['checkpoint']\n"
        "with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:\n"
        "    f1 = ex.submit(br._get_commit_tree, b_cp['image_id'], b_cp['head'])\n"
        "    f2 = ex.submit(br.read_lines_at, image_id=b_cp['image_id'], head=b_cp['head'], rel_path='package.json')\n"
        "    assert len(f1.result()) > 10\n"
        "    assert 'FILE package.json' in f2.result()\n"
        "names = sorted(br.active_containers.values())\n"
        "assert len(names) == 1, names\n"
        "print(json.dumps(names))\n"
    ) % (str(ROOT), str(ROOT / "src"))
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert "RuntimeError" not in proc.stderr
    atexit_cnames = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(atexit_cnames) == 1
    assert not _docker_container_exists(atexit_cnames[0])


def test_checkpoint_tmp_isolation_and_actual_pool_reuse(tmp_path: Path):
    _, _, _, base_slots = load_blind_case_inputs(["S064"], need_submitted_patch=False)
    checkpoint = base_slots["S064"]["__base_slot__"]["checkpoint"]

    def run(label, command, pool=None):
        out = tmp_path / label
        result = run_in_checkpoint(checkpoint, command, out, container_pool=pool)
        assert result["status"] == "completed" and result["execution"]["returncode"] == 0
        assert result["sources"]["unchanged"] is None
        return json.loads((out / "container" / "container.json").read_text())

    first = run("isolated_write", "touch /tmp/eviweave_probe_marker")
    second = run("isolated_check", "test ! -e /tmp/eviweave_probe_marker")
    assert first["name"] != second["name"]
    assert first["reused"] is False and second["reused"] is False

    with CheckpointContainerPool(max_per_key=1) as pool:
        cold = run("pool_start", "test -f package.json", pool)
        warm = run("pool_next", "test -f package.json", pool)
        assert cold["name"] == warm["name"]
        assert cold["reused"] is False and warm["reused"] is True
    assert not _docker_container_exists(cold["name"])
