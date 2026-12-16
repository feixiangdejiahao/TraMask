"""Step 0 (P0) deterministic 0-LLM base-regression detection and rebuilt-base receipt persistence."""

from __future__ import annotations

import copy
import posixpath
import re
import shlex
import subprocess
import threading
from pathlib import Path
from typing import Any

from eviweave.artifacts import write_json
from eviweave.execution import BaseRepoReader, CheckpointContainerPool
from eviweave.probe import is_non_prod_source_path

_PATCH_TOUCHED_FILE_RE = re.compile(r"(?m)^\+\+\+ b/(.+)$")
_MISSING_BUILD_RE = re.compile(
    r"ERR_MODULE_NOT_FOUND[\s\S]{0,300}(?:/dist/|/build/)"
    r"|Cannot find module\s+['\"][^'\"]*/(?:dist|build)(?:/|['\"])"
    r"|Failed to resolve entry for package\s+['\"][^'\"]+['\"]"
    r"|Cannot find package\s+['\"][^'\"]+['\"]",
)
_INPLACE_TEST_FILE_RE = re.compile(
    r"(?:/|^)(?:test_[^/]+\.py|[^/]+_test\.py|[^/]+\.(?:test|spec)\.[cm]?[jt]sx?)$",
    re.IGNORECASE,
)
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def extract_patch_touched_source_files(submitted_patch: str) -> list[str]:
    """Return unique repo-relative non-test source files modified in `submitted_patch`."""
    files: list[str] = []
    seen: set[str] = set()
    for m in _PATCH_TOUCHED_FILE_RE.finditer(submitted_patch or ""):
        rel = m.group(1).strip()
        if not rel or rel == "/dev/null" or is_non_prod_source_path(rel):
            continue
        if rel not in seen:
            seen.add(rel)
            files.append(rel)
    return files


def extract_patch_touched_packages(submitted_patch: str) -> list[str]:
    """Return unique workspace package dirs (`packages/<name>`) whose non-test source files were modified."""
    pkgs: list[str] = []
    seen: set[str] = set()
    for rel in extract_patch_touched_source_files(submitted_patch):
        mp = re.match(r"^(packages/[^/]+)/", rel)
        if mp and mp.group(1) not in seen:
            seen.add(mp.group(1))
            pkgs.append(mp.group(1))
    return pkgs


def has_missing_build_error(output: str) -> bool:
    """True iff container output indicates a missing compiled `dist/` or `build/` artifact."""
    return bool(_MISSING_BUILD_RE.search(_ANSI_RE.sub("", output)))


_NO_TESTS_OR_COLLECTION_ERR_RE = re.compile(
    r"\bno tests ran\b|\bno test files found\b|\bno tests found\b|\bcollected 0 items\b|\bERROR collecting\b"
    r"|\bFailed Suites\s+[1-9]|\bTests\s+no tests\b|\bTest suite failed to run\b",
    re.IGNORECASE,
)


def _matches_target(path: str, target: str, project: str = "") -> bool:
    """A runner may print a path relative to its working directory."""
    path = posixpath.normpath(path)
    target = posixpath.normpath(target)
    if project and "/packages/" in "/" + target:
        # Vitest workspace paths omit the package root, e.g. |@effect/platform| test/HttpApp.test.ts.
        package = project.strip("|").split("/")[-1]
        if ("/" + target).endswith(f"/packages/{package}/{path}"):
            return True
    return (
        path == target
        or (path.startswith("/") and path.endswith("/" + target))
        or (target.startswith("/") and target.endswith("/" + path))
    )


def _valid_native_result(res: dict[str, Any] | None, command: str, *, passed: bool) -> bool:
    """Require evidence from test cases, not a file, build or collection exit status."""
    if not res or res["status"] != "completed" or res["native_ok"] is not passed:
        return False
    rc = res["returncode"]
    if rc is None or (passed and rc != 0) or (not passed and rc < 1):
        return False
    # Long Vitest traces can push the named failures outside the persisted 4k tail.
    text = Path(res["output"]).read_text(errors="replace") if res.get("output") else res["output_tail"]
    text = _ANSI_RE.sub("", text)
    if _MISSING_BUILD_RE.search(text) or _NO_TESTS_OR_COLLECTION_ERR_RE.search(text):
        return False
    args = shlex.split(command)
    runners = {posixpath.basename(arg) for arg in args}
    mocha = bool(runners.intersection({"mocha", "mocha.js"}))
    if not passed and rc != 1 and not mocha:
        return False
    selectors = [
        arg for arg in args
        if not arg.startswith("-") and re.search(r"(?:\.py|\.(?:test|spec)\.[cm]?[jt]sx?)$", arg.split("::")[0])
    ]
    if len(selectors) > 1:
        return False
    target, _, node = selectors[0].partition("::") if selectors else ("", "", "")

    if "pytest" in runners or target.endswith(".py") or not command:
        outcome = "PASSED" if passed else "FAILED"
        named = False
        for match in re.finditer(rf"(?m)^(?:{outcome} )?(\S+\.py)::(\S+)(.*)$", text):
            if not match[0].startswith(outcome) and not match[3].lstrip().startswith(outcome):
                continue
            named = True
            if (not target or _matches_target(match[1], target)) and (not node or match[2] == node):
                return True
        if passed and not named and target:
            # The repository's pytest -q command emits only an aggregate for a passing file.
            return bool(re.search(r"(?m)^=*\s*[1-9]\d* passed\b", text))
        if command:
            return False

    outcome = "passed" if passed else "failed"
    if mocha:
        count = "passing" if passed else "failing"
        marker = r"[✔✓]" if passed else r"\d+\)"
        return bool(
            target and re.search(rf"(?m)^\s*[1-9]\d* {count}\b", text)
            and re.search(rf"(?m)^\s*{marker}\s+\S", text)
        )
    if "ava" in runners:
        marker = "[✔✓]" if passed else "[✘×]"
        return bool(
            target and re.search(rf"(?m)^\s*[1-9]\d* tests? {outcome}\b", text)
            and re.search(rf"(?m)^\s*{marker}\s+\S", text)
        )

    # Vitest 'Test Files' and Jest 'Test Suites' summaries are not case results.
    if not re.search(rf"(?m)^\s*Tests:?\s+.*?\b[1-9]\d* {outcome}\b", text):
        return False
    if passed:
        marker = r"(?:PASS|[✓✔])"
        suffix = r"(?=\s|$)"
    else:
        marker = "FAIL"
        # Vitest names the test after the file. Jest emits a separate bullet.
        suffix = r"(?=\s|$)" if re.search(r"(?m)^\s*●\s+\S", text) else r"(?::\d+(?::\d+)?)?\s+>\s+\S"
    pattern = rf"(?m)^\s*{marker}\s+(?:(\S+)\s+)?(\S+\.(?:test|spec)\.[cm]?[jt]sx?){suffix}"
    return any(not target or _matches_target(m[2], target, m[1]) for m in re.finditer(pattern, text))


def is_valid_native_test_failure(res: dict[str, Any] | None, *, command: str = "") -> bool:
    return _valid_native_result(res, command, passed=False)


def is_valid_native_test_pass(res: dict[str, Any] | None, *, command: str = "") -> bool:
    return _valid_native_result(res, command, passed=True)


def resolve_inplace_slot(host_path: str, base_slot: dict[str, Any]) -> dict[str, Any] | None:
    """Derive an in-place execution slot targeting a pre-patch repository test at `host_path`.

    Strips any synthetic `::...` pytest node selector attached to the template slot target.
    Returns `None` if `host_path` is not a supported repository test file or the command cannot be rewritten.
    """
    if not host_path or not host_path.startswith("/app/") or not _INPLACE_TEST_FILE_RE.search(host_path):
        return None
    slot = copy.deepcopy(base_slot)
    orig_dest = str((slot.get("files") or [{}])[0].get("destination") or "")
    orig_wd = str(slot.get("workdir") or "/app")
    cmd = str(slot.get("command") or "")
    new_wd = orig_wd
    m_orig = re.match(r"^(/app/(?:packages|test|tests|libs)/[^/]+)(?:/|$)", orig_wd)
    m_host = re.match(r"^(/app/(?:packages|test|tests|libs)/[^/]+)/", host_path)
    if m_orig and m_host:
        new_wd = m_host.group(1)
    elif not host_path.startswith(orig_wd.rstrip("/") + "/"):
        new_wd = "/app"
    orig_rel = posixpath.relpath(orig_dest, orig_wd) if orig_dest.startswith("/app/") else ""
    new_rel = posixpath.relpath(host_path, new_wd)
    # Replace a whole argument, including its synthetic node selector. Matching a
    # relative suffix inside an absolute path can silently run a different file.
    if not orig_rel:
        return None
    words = re.finditer(r"""(?:[^\s"']+|"[^"]*"|'[^']*')+""", cmd)
    matches = []
    prev = ""
    for word in words:
        path = shlex.split(word[0])[0].partition("::")[0]
        if path in (orig_dest, orig_rel, "./" + orig_rel) and prev not in {"--ignore", "--deselect", "-k", "-c"}:
            matches.append((word, host_path if path == orig_dest else new_rel))
        prev = word[0]
    if len(matches) != 1:
        return None
    arg, replacement = matches[0]
    new_cmd = cmd[:arg.start()] + shlex.quote(replacement) + cmd[arg.end():]
    slot["workdir"] = new_wd
    slot["command"] = new_cmd
    slot["files"] = [{"destination": host_path}]
    return slot


def run_rebuilt_base_check(
    *,
    d_base_slot: dict[str, Any],
    base_commit: str,
    target_slot: dict[str, Any],
    host_code: str,
    touched_packages: list[str],
    patch_added_files: set[str],
    out_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify a failing pre-patch `repository_test` at `base_commit` when raw base image lacks compiled `dist/`."""
    d_img = d_base_slot["checkpoint"]["image_id"]
    target = target_slot["files"][0]["destination"]
    wd = target_slot["workdir"]
    rm_paths = sorted(p for p in patch_added_files if p.startswith("/app/") and "." in posixpath.basename(p))
    steps = [f"git -c safe.directory=/app -C /app checkout -f {shlex.quote(base_commit)} >/dev/null 2>&1"]
    if rm_paths:
        steps.append("rm -f " + " ".join(shlex.quote(p) for p in rm_paths))
    for pkg in touched_packages:
        steps.append(
            f"(cd {shlex.quote('/app/' + pkg)} && "
            f"(pnpm run build >/dev/null 2>&1 || npm run build >/dev/null 2>&1))"
        )
    steps.append(f"cat > {shlex.quote(target)}")
    steps.append(f"cd {shlex.quote(wd)} && {target_slot['command']}")
    cmd = ["docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "sh"]
    for ek, ev in (target_slot.get("env") or {}).items():
        cmd.extend(["-e", f"{ek}={ev}"])
    shell_script = " && ".join(steps)
    cmd.extend([d_img, "-c", shell_script])

    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        write_json(out_dir / "plan.json", {
            "image_id": d_img,
            "base_commit": base_commit,
            "target": target,
            "workdir": wd,
            "command": target_slot["command"],
            "touched_packages": list(touched_packages),
            "removed_patch_files": rm_paths,
        })

    try:
        proc = subprocess.run(
            cmd,
            input=host_code,
            capture_output=True,
            check=False,
            text=True,
            timeout=max(int(target_slot.get("timeout") or 120), 120),
        )
        full_output = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
        res: dict[str, Any] = {
            "status": "completed",
            "native_ok": proc.returncode == 0,
            "returncode": proc.returncode,
            "output_tail": full_output[-4000:],
        }
    except subprocess.TimeoutExpired as exc:
        full_output = f"{exc.stdout or ''}\n{exc.stderr or ''}\nrebuilt_base_check_timeout"
        res = {
            "status": "timeout",
            "native_ok": False,
            "returncode": -1,
            "output_tail": "rebuilt_base_check_timeout",
        }

    if out_dir is not None:
        output_file = out_dir / "output.txt"
        output_file.write_text(full_output)
        receipt_path = out_dir / "result.json"
        res["output"] = str(output_file)
        write_json(receipt_path, res)
        res["receipt_path"] = str(receipt_path)
    return res


def detect_p0_base_regression(
    *,
    sid: str,
    pairs: list[dict[str, Any]],
    submitted_patch: str,
    patch_added_files: set[str],
    d_slot: dict[str, Any],
    b_slot: dict[str, Any],
    br: BaseRepoReader,
    pool: CheckpointContainerPool | None,
    docker_sem: threading.Semaphore,
    cdir: Path,
    run_in_slot_fn: Any,
) -> dict[str, Any] | None:
    """Check pre-patch `repository_test` files referenced by upstream pairs.

    Confirmed iff the exact pre-patch test from `base_commit` FAILS natively on `delivered`
    and PASSES natively on `base_commit` (with receipt-recorded rebuilt-base check when raw
    base lacks compiled `dist/`).
    """
    b_img, b_head = str(b_slot["checkpoint"]["image_id"]), str(b_slot["checkpoint"]["head"])
    seen_paths: set[str] = set()
    repo_tests: list[tuple[str, str, str]] = []
    for p in pairs or []:
        uid = str(p.get("uid") or sid)
        for side in ("A", "B"):
            mat = p.get(side) or {}
            if mat.get("kind") != "repository_test":
                continue
            hpath = str(mat.get("path") or "")
            if not hpath.startswith("/app/") or hpath in seen_paths:
                continue
            seen_paths.add(hpath)
            rel = hpath.removeprefix("/app/").lstrip("/")
            if not br.file_exists_at(image_id=b_img, head=b_head, rel_path=rel):
                continue
            base_code = br.read_blob_at(image_id=b_img, head=b_head, rel_path=rel)
            if base_code and base_code.strip():
                repo_tests.append((f"{uid}_H{side}", hpath, base_code))

    touched_pkgs = extract_patch_touched_packages(submitted_patch)
    for tag, hpath, base_code in repo_tests:
        d_in = resolve_inplace_slot(hpath, d_slot)
        b_in = resolve_inplace_slot(hpath, b_slot)
        if d_in is None or b_in is None:
            continue
        d_res = run_in_slot_fn(d_in, "delivered", base_code, cdir / "p0_base_reg" / f"{tag}_deliv", pool, docker_sem=docker_sem)
        if not is_valid_native_test_failure(d_res, command=d_in["command"]):
            continue
        b_res = run_in_slot_fn(b_in, "base", base_code, cdir / "p0_base_reg" / f"{tag}_base", pool, docker_sem=docker_sem)
        base_ok = is_valid_native_test_pass(b_res, command=b_in["command"])
        rebuilt_used = False
        rebuilt_receipt: str | None = None
        if not base_ok and has_missing_build_error(str(b_res.get("output_tail") or "")):
            rebuilt_used = True
            with docker_sem:
                rb_res = run_rebuilt_base_check(
                    d_base_slot=d_slot,
                    base_commit=b_head,
                    target_slot=d_in,
                    host_code=base_code,
                    touched_packages=touched_pkgs,
                    patch_added_files=patch_added_files,
                    out_dir=cdir / "p0_base_reg" / f"{tag}_rebuilt_base",
                )
            base_ok = is_valid_native_test_pass(rb_res, command=d_in["command"])
            rebuilt_receipt = rb_res.get("receipt_path")
        if base_ok:
            return {
                "candidate_id": f"{tag}_base_regression",
                "case": sid,
                "operator": "base_regression",
                "is_stage3": False,
                "host_path": hpath,
                "base_code": base_code,
                "rebuilt_base_used": rebuilt_used,
                "rebuilt_base_receipt": rebuilt_receipt,
                "delivered_output_tail": str(d_res.get("output_tail") or "")[-1000:],
            }
    return None
