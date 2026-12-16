"""Isolated Docker container utilities with `sleep infinity`, resource caps, native PATH preservation, and sound gold F2P evaluation."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
import re
import shlex
import subprocess
import tarfile
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Iterator

from eval_harness.pytest_evidence import PYTEST_RUNNER, PytestRun, compute_fail_to_pass, parse_pytest_run
from eval_harness.schema import GoldEvalResult, TaskInstance

CONTAINER_LABEL = "eviweave_run=eval_harness"
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_SUMMARY_BANNER_RE = re.compile(r"^=+\s+.*\s+in\s+[0-9.]+s.*\s+=+$")
_QUIET_SUMMARY_RE = re.compile(
    r"^\d+\s+(?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected|warning|warnings)\b.*\bin\s+[0-9.]+s(?:\s*\(.*\))?$"
)
_PROBE_LOCK = threading.Lock()
_IMAGE_HEAD_CACHE: dict[str, str] = {}
_IMAGE_PY_CACHE: dict[str, tuple[int, int]] = {}


class DockerContainer:
    """Managed Docker container using `sleep infinity` + `bash -c` (preserves image native ENV PATH)."""

    def __init__(
        self,
        image: str,
        *,
        network: str = "none",
        mounts: list[tuple[Path, str, str]] | None = None,
        label: str = CONTAINER_LABEL,
        cpus: int = 4,
        memory: str = "8g",
        pids_limit: int = 1024,
        workdir: str = "/app",
    ) -> None:
        self.image = image
        self.network = network
        self.mounts = mounts or []
        self.label = label
        self.cpus = cpus
        self.memory = memory
        self.pids_limit = pids_limit
        self.workdir = workdir
        self.cid: str | None = None

    def __enter__(self) -> DockerContainer:
        cmd = [
            "docker", "run", "-d", "--rm", "--init",
            "--cpus", str(self.cpus),
            "--memory", self.memory,
            "--pids-limit", str(self.pids_limit),
            "--label", self.label,
            "--network", self.network,
            "-w", self.workdir,
        ]
        for src, dst, mode in self.mounts:
            cmd.extend(["-v", f"{src}:{dst}:{mode}"])
        cmd.extend([self.image, "sleep", "infinity"])
        self.cid = subprocess.run(cmd, check=True, text=True, capture_output=True, timeout=120).stdout.strip()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.cid:
            subprocess.run(
                ["docker", "rm", "-f", self.cid],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            self.cid = None

    def exec(
        self,
        cmd: str,
        *,
        env: dict[str, str] | None = None,
        timeout: int = 300,
    ) -> subprocess.CompletedProcess[str]:
        assert self.cid is not None
        full = ["docker", "exec", "-w", self.workdir]
        for k, v in (env or {}).items():
            full.extend(["-e", f"{k}={v}"])
        full.extend([self.cid, "bash", "-c", cmd])
        return subprocess.run(
            full,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )

    def cp_to(self, local_path: Path, dest_path: str, timeout: int = 60) -> None:
        assert self.cid is not None
        subprocess.run(["docker", "cp", str(local_path), f"{self.cid}:{dest_path}"], check=True, timeout=timeout)

    def cp_from(self, container_path: str, local_dest: Path, timeout: int = 60) -> None:
        assert self.cid is not None
        subprocess.run(["docker", "cp", f"{self.cid}:{container_path}", str(local_dest)], check=True, timeout=timeout)

    def cp_text(self, text: str, dest_path: str) -> None:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False) as tf:
            tf.write(text)
            tmp = Path(tf.name)
        try:
            self.cp_to(tmp, dest_path)
        finally:
            tmp.unlink(missing_ok=True)

    def apply_patch(self, patch_path: Path, label: str = "") -> None:
        """Apply unified diff atomically without leaving partial `--reject` corruption."""
        self.cp_to(patch_path, "/tmp/harness_target.patch")
        r = self.exec(
            "git config --global --add safe.directory /app && "
            "("
            "  git apply --whitespace=nowarn /tmp/harness_target.patch "
            "  || (git checkout -- . && git clean -fd >/dev/null 2>&1 && git apply --whitespace=nowarn --exclude='=*' /tmp/harness_target.patch) "
            "  || (git checkout -- . && git clean -fd >/dev/null 2>&1 && patch -p1 -N --batch --dry-run < /tmp/harness_target.patch >/dev/null && patch -p1 -N --batch < /tmp/harness_target.patch)"
            "); "
            "rc=$?; rm -f /tmp/harness_target.patch; exit $rc"
        )
        if r.returncode != 0:
            raise RuntimeError(f"Patch apply failed ({label}): rc={r.returncode}\n{r.stdout[:1000]}")

    def apply_workspace_tar(self, tar_path: Path, *, exclude_paths: tuple[str, ...] = ()) -> None:
        """Extract a generated repository workspace tarball into `self.workdir`, optionally preserving official paths."""
        self.cp_to(tar_path, "/tmp/harness_ws.tar")
        backup = ""
        restore = ""
        if exclude_paths:
            quoted = " ".join(shlex.quote(p) for p in exclude_paths)
            backup = (
                f"mkdir -p /tmp/harness_official_tests && "
                f"for p in {quoted}; do [ -e \"$p\" ] && cp -a --parents \"$p\" /tmp/harness_official_tests/; done && "
            )
            restore = " && " + " && ".join(
                f"( [ -e {shlex.quote('/tmp/harness_official_tests/' + p)} ] && "
                f"rm -rf {shlex.quote(self.workdir + '/' + p)} && "
                f"mkdir -p {shlex.quote(str(Path(self.workdir + '/' + p).parent))} && "
                f"cp -a {shlex.quote('/tmp/harness_official_tests/' + p)} {shlex.quote(self.workdir + '/' + p)} || true )"
                for p in exclude_paths
            )
        r = self.exec(
            f"{backup}tar -xf /tmp/harness_ws.tar -C {shlex.quote(self.workdir)} && (rm -f /tmp/harness_ws.tar || true){restore}",
            timeout=120,
        )
        if r.returncode != 0:
            raise RuntimeError(f"Workspace tar apply failed: rc={r.returncode}\n{r.stdout[:1000]}")

    def apply_instance(self, instance: TaskInstance, *, restore_official_tests: bool = False) -> None:
        """Apply either a generated workspace tarball (0-to-1 benchmarks) or a unified diff patch."""
        if instance.workspace_tar_path is not None:
            self.apply_workspace_tar(
                instance.workspace_tar_path,
                exclude_paths=instance.test_files if restore_official_tests else (),
            )
        else:
            self.apply_patch(instance.patch_path, label=instance.slug)

    def python_version(self) -> tuple[int, int] | None:
        with _PROBE_LOCK:
            if self.image in _IMAGE_PY_CACHE:
                return _IMAGE_PY_CACHE[self.image]
        r = self.exec("python3 -c 'import sys; print(sys.version_info[0], sys.version_info[1])'", timeout=30)
        if r.returncode != 0:
            return None
        parts = r.stdout.strip().split()
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            ver = (int(parts[0]), int(parts[1]))
            with _PROBE_LOCK:
                _IMAGE_PY_CACHE[self.image] = ver
            return ver
        return None


def infer_target_src_files(patch_text: str, max_files: int = 5) -> tuple[str, tuple[str, ...]]:
    """Extract top modified non-test .py files and primary package directory from unified diff."""
    file_sizes: list[tuple[int, str]] = []
    cur_file: str | None = None
    cur_lines = 0
    for line in patch_text.splitlines():
        m = re.match(r"^diff --git a/(.+?) b/(.+?)$", line)
        if m:
            if cur_file:
                file_sizes.append((cur_lines, cur_file))
            cur_file = m.group(2)
            cur_lines = 0
        elif cur_file is not None:
            cur_lines += 1
    if cur_file:
        file_sizes.append((cur_lines, cur_file))

    src_files: list[str] = []
    for _, fp in sorted(file_sizes, reverse=True):
        if not fp.endswith(".py"):
            continue
        parts = Path(fp).parts
        if any(p in ("tests", "test", "testing", "benchmarks", "examples", "docs") for p in parts):
            continue
        name = Path(fp).name
        if name.startswith("test_") or name.endswith("_test.py") or name in ("conftest.py", "setup.py"):
            continue
        if fp not in src_files:
            src_files.append(fp)
    if not src_files:
        for _, fp in sorted(file_sizes, reverse=True):
            if fp.endswith(".py") and fp not in src_files:
                src_files.append(fp)
    chosen = tuple(src_files[:max_files])
    if chosen:
        p0 = Path(chosen[0]).parts
        pkg_dir = p0[0] if len(p0) > 1 else "."
        if pkg_dir == "src" and len(p0) > 2:
            pkg_dir = f"src/{p0[1]}"
    else:
        pkg_dir = "."
    return pkg_dir, chosen


def discover_existing_tests(container: DockerContainer, target_src_files: tuple[str, ...], limit: int = 2) -> list[str]:
    stems = [Path(f).stem.lower() for f in target_src_files if Path(f).stem not in ("__init__", "utils", "common")]
    r = container.exec("find tests test -maxdepth 4 -type f -name 'test_*.py' 2>/dev/null | sort | head -n 200")
    all_tests = [l.strip() for l in r.stdout.splitlines() if l.strip()]
    scored = sorted(
        ((sum(3 for st in stems if st in tf.lower()), tf) for tf in all_tests),
        key=lambda x: (-x[0], x[1]),
    )
    return [tf for _, tf in scored[:limit]]


def parse_pytest_counts(output: str) -> dict[str, Any]:
    """Read totals from the official benchmark log. Generated tests use native phase reports."""
    clean = _ANSI_RE.sub("", output)
    passed = failed = errors = skipped = 0

    # Strict pytest summary banner match: "=== 1 failed, 9 passed in 0.12s ==="
    for raw_line in reversed(clean.splitlines()):
        line = raw_line.strip()
        if _SUMMARY_BANNER_RE.match(line) or _QUIET_SUMMARY_RE.match(line):
            mp = re.search(r"(\d+)\s+passed", line)
            mf = re.search(r"(\d+)\s+failed", line)
            me = re.search(r"(\d+)\s+error", line)
            ms = re.search(r"(\d+)\s+skipped", line)
            passed = int(mp.group(1)) if mp else 0
            failed = int(mf.group(1)) if mf else 0
            errors = int(me.group(1)) if me else 0
            skipped = int(ms.group(1)) if ms else 0
            break

    return {
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
    }


def resolve_image_head_commit(image: str, timeout_s: int = 30) -> str:
    """Resolve /app HEAD commit SHA inside a clean base image (cached per image)."""
    with _PROBE_LOCK:
        cached = _IMAGE_HEAD_CACHE.get(image)
    if cached is not None:
        return cached
    r = subprocess.run(
        [
            "docker", "run", "--rm", "--network", "none", "--entrypoint", "git",
            image, "-c", "safe.directory=/app", "-C", "/app", "rev-parse", "HEAD",
        ],
        check=True,
        text=True,
        capture_output=True,
        timeout=timeout_s,
    )
    sha = r.stdout.strip()
    if len(sha) != 40:
        raise RuntimeError(f"Unexpected HEAD commit SHA from {image}: {sha!r}")
    with _PROBE_LOCK:
        _IMAGE_HEAD_CACHE[image] = sha
    return sha


def run_generated_pytest(
    container: DockerContainer,
    paths: list[str],
    *,
    timeout_s: int,
    pythonpath: str,
) -> tuple[str, PytestRun]:
    if not paths:
        raise ValueError("A generated-test invocation must name its test files")
    args = ["python3", "-c", PYTEST_RUNNER, "-v", "--color=no", "--rootdir=/tmp", *paths]
    try:
        process = container.exec(
            shlex.join(args),
            env={"PYTHONPATH": pythonpath, "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        return f"[TIMEOUT after {timeout_s}s]\n", PytestRun(-1, issue="timeout")
    return parse_pytest_run(process.stdout, process.returncode)


def evaluate_pytest_files_on_gold(
    instance: TaskInstance,
    test_files: dict[str, Path],
    delivered: PytestRun,
    *,
    timeout_s: int = 120,
    extra_pythonpath: str = "",
) -> GoldEvalResult:
    """Stage each file at exactly its delivered-side container path, including subdirectories."""
    if not delivered.failed_tests or not instance.gold_patch_path or not instance.gold_patch_path.is_file():
        return compute_fail_to_pass(delivered, None)
    pythonpath = f"{extra_pythonpath}:{instance.workdir}" if extra_pythonpath else instance.workdir
    with DockerContainer(instance.image, workdir=instance.workdir) as cg:
        cg.apply_patch(instance.gold_patch_path, label=f"{instance.slug}:gold")
        for dest, local_path in test_files.items():
            if Path(dest).parent != Path("/tmp"):
                cg.exec(shlex.join(["mkdir", "-p", str(Path(dest).parent)])).check_returncode()
            cg.cp_to(local_path, dest)
        log, reference = run_generated_pytest(cg, list(test_files), timeout_s=timeout_s, pythonpath=pythonpath)
    if reference.issue:
        reference.diagnostics.append({"node": "<session>", "phase": "session", "detail": log})
    return compute_fail_to_pass(delivered, reference)


def evaluate_pytest_on_gold(
    instance: TaskInstance,
    test_file: Path,
    delivered: PytestRun,
    *,
    timeout_s: int = 120,
) -> GoldEvalResult:
    return evaluate_pytest_files_on_gold(instance, {f"/tmp/{test_file.name}": test_file}, delivered, timeout_s=timeout_s)


def evaluate_nl2repobench_instance(
    instance: TaskInstance,
    *,
    timeout_s: int = 600,
    install_network: str = "none",
    proxy: str | None = None,
) -> dict[str, Any]:
    """Evaluate a 0-to-1 NL2Repo-Bench workspace tarball inside its official container.

    When `install_network != "none"`, installation commands run in a networked container which is
    committed to a temporary image, and test commands then execute strictly offline (`network="none"`).
    """
    stdout_all: list[str] = []
    rc = -1
    install_cmds = [cmd for cmd in instance.test_commands if "pytest" not in cmd]
    test_cmds = [cmd for cmd in instance.test_commands if "pytest" in cmd]
    if not test_cmds:
        install_cmds, test_cmds = [], list(instance.test_commands)

    if install_network == "none":
        with DockerContainer(instance.image, workdir=instance.workdir, network="none", cpus=4) as c:
            c.apply_instance(instance, restore_official_tests=True)
            try:
                for cmd in instance.test_commands:
                    if "pip install" in cmd and "--no-build-isolation" not in cmd:
                        cmd = cmd.replace("pip install", "pip install --no-build-isolation --no-deps")
                    env = {"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"}
                    proc = c.exec(cmd, env=env, timeout=timeout_s)
                    stdout_all.append(f"$ {cmd}\n{proc.stdout}\nrc={proc.returncode}\n")
                    rc = proc.returncode
            except subprocess.TimeoutExpired:
                rc = -1
                stdout_all.append(f"TIMEOUT ({timeout_s}s)\n")
    else:
        tmp_tag = f"eviweave_nl2eval:{os.getpid()}_{uuid.uuid4().hex[:10]}"
        committed = False
        try:
            with DockerContainer(instance.image, workdir=instance.workdir, network=install_network, cpus=4) as ci:
                ci.apply_instance(instance, restore_official_tests=True)
                try:
                    for cmd in install_cmds:
                        env = {"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"}
                        if proxy:
                            env["http_proxy"] = proxy
                            env["https_proxy"] = proxy
                        proc = ci.exec(cmd, env=env, timeout=timeout_s)
                        stdout_all.append(f"$ {cmd}\n{proc.stdout}\nrc={proc.returncode}\n")
                        rc = proc.returncode
                except subprocess.TimeoutExpired:
                    rc = -1
                    stdout_all.append(f"TIMEOUT ({timeout_s}s)\n")
                    test_cmds = []
                if test_cmds:
                    subprocess.run(["docker", "commit", ci.cid, tmp_tag], check=True, stdout=subprocess.DEVNULL, timeout=120)
                    committed = True
            if committed and test_cmds:
                with DockerContainer(tmp_tag, workdir=instance.workdir, network="none", cpus=4) as ct:
                    try:
                        for cmd in test_cmds:
                            env = {"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"}
                            proc = ct.exec(cmd, env=env, timeout=timeout_s)
                            stdout_all.append(f"$ {cmd}\n{proc.stdout}\nrc={proc.returncode}\n")
                            rc = proc.returncode
                    except subprocess.TimeoutExpired:
                        rc = -1
                        stdout_all.append(f"TIMEOUT ({timeout_s}s)\n")
        finally:
            if committed:
                subprocess.run(["docker", "rmi", "-f", tmp_tag], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)

    full_out = "\n".join(stdout_all)
    counts = parse_pytest_counts(full_out)
    resolved = (
        rc == 0
        and (counts["passed"] + counts["skipped"]) >= instance.expected_cases
        and counts["failed"] == 0
        and counts["errors"] == 0
    )
    return {
        "task_id": instance.slug,
        "model": instance.model,
        "eval_returncode": rc,
        "expected_cases": instance.expected_cases,
        "counts": {k: counts[k] for k in ("passed", "failed", "errors", "skipped")},
        "resolved": resolved,
        "reward": 1.0 if resolved else 0.0,
        "stdout": full_out,
    }


class PreparedImageCache:
    """Thread-safe per-(image, patch_sha256, workdir) snapshot cache via `docker commit`."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}
        self._images: dict[str, str] = {}
        self._owner = f"{os.getpid()}_{uuid.uuid4().hex[:6]}"

    def _cache_key(self, instance: TaskInstance, *, restore_official_tests: bool = False) -> str:
        raw = f"{instance.image}|{instance.patch_sha256}|{instance.workdir}|{int(restore_official_tests)}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    def get_or_prepare(self, instance: TaskInstance, *, restore_official_tests: bool = False) -> str:
        key = self._cache_key(instance, restore_official_tests=restore_official_tests)
        with self._guard:
            if key in self._images:
                return self._images[key]
            klock = self._key_locks.setdefault(key, threading.Lock())
        with klock:
            with self._guard:
                if key in self._images:
                    return self._images[key]
            tag = f"eviweave_prep:{self._owner}_{key}"
            with DockerContainer(instance.image, workdir=instance.workdir) as c:
                c.apply_instance(instance, restore_official_tests=restore_official_tests)
                if instance.workspace_tar_path is not None:
                    for cmd in instance.test_commands:
                        if "pip install" in cmd and "pytest" not in cmd:
                            eff = cmd.replace("pip install", "pip install --no-build-isolation --no-deps") if "--no-build-isolation" not in cmd else cmd
                            c.exec(eff, env={"PYTHONPATH": instance.workdir, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=180)
                subprocess.run(["docker", "commit", c.cid, tag], check=True, stdout=subprocess.DEVNULL, timeout=120)
            with self._guard:
                self._images[key] = tag
            return tag

    def cleanup(self) -> None:
        with self._guard:
            tags = list(self._images.values())
            self._images.clear()
        if tags:
            subprocess.run(["docker", "rmi", "-f", *tags], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)


GLOBAL_PREPARED_CACHE = PreparedImageCache()


@contextmanager
def open_patched_container(
    instance: TaskInstance,
    *,
    restore_official_tests: bool = False,
    cache: PreparedImageCache | None = None,
    **container_kwargs: Any,
) -> Iterator[DockerContainer]:
    """Open a DockerContainer backed by a per-instance committed snapshot (applies patch/tar ONCE across methods)."""
    prepared_tag = (cache or GLOBAL_PREPARED_CACHE).get_or_prepare(
        instance,
        restore_official_tests=restore_official_tests,
    )
    container_kwargs.setdefault("workdir", instance.workdir)
    with DockerContainer(prepared_tag, **container_kwargs) as container:
        yield container


def read_instance_patch_or_summary(instance: TaskInstance, *, max_chars: int = 24000) -> str:
    """Return unified diff text for patch benchmarks, or synthesized pseudo-diff from workspace.tar for 0-to-1 benchmarks."""
    if instance.workspace_tar_path is None:
        return instance.patch_path.read_text(encoding="utf-8", errors="replace")
    chunks: list[str] = []
    used = 0
    with tarfile.open(instance.workspace_tar_path, "r:*") as tf:
        members = sorted(
            (m for m in tf.getmembers() if m.isfile() and m.name.endswith(".py") and m.size > 0),
            key=lambda m: (
                any(p in ("tests", "test", "testing", "docs", "examples") for p in Path(m.name).parts),
                -m.size,
                m.name,
            ),
        )
        for m in members:
            rel = m.name.lstrip("./")
            fobj = tf.extractfile(m)
            if fobj is None:
                continue
            text = fobj.read().decode("utf-8", errors="replace")
            header = f"diff --git a/{rel} b/{rel}\n+++ b/{rel}\n"
            body = "\n".join("+" + ln for ln in text.splitlines()[:250]) + "\n"
            block = header + body
            if used + len(block) > max_chars and chunks:
                break
            chunks.append(block[: max(0, max_chars - used)])
            used += len(chunks[-1])
            if used >= max_chars:
                break
    return "".join(chunks)


def evaluate_pytest_batch_on_gold(
    instance: TaskInstance,
    method_tests: dict[str, tuple[dict[str, Path], PytestRun]],
    *,
    timeout_s: int = 120,
    extra_pythonpath: str = "",
) -> dict[str, GoldEvalResult]:
    """Isolate methods so tests using the same paths cannot contaminate one another."""
    return {
        method: evaluate_pytest_files_on_gold(
            instance, files, delivered, timeout_s=timeout_s, extra_pythonpath=extra_pythonpath
        )
        for method, (files, delivered) in method_tests.items()
    }
