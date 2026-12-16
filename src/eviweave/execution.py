"""Run builds and a test command in a fresh or pooled submitted-checkpoint clone."""
from __future__ import annotations

import atexit
from collections import deque
import concurrent.futures
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import posixpath
import shlex
import shutil
import subprocess
import tempfile
import threading
from typing import Any, Callable, TypeVar
import uuid

from .artifacts import write_json
from .replay.container import open_container
from .replay.state import SCRIPT

_T = TypeVar("_T")


def _normalize_repo_rel(rel_path: str) -> str:
    raw = str(rel_path or "").strip().removeprefix("/app/").lstrip("/")
    if not raw:
        return ""
    norm = posixpath.normpath(raw)
    if norm in (".", "") or norm.startswith(".."):
        return ""
    return norm


class BaseRepoReader:
    """Thread-safe, cached read-only reader reusing ONE persistent Docker container per `image_id`.

    All git commands address explicit commits (`head`) so a single `--read-only` container per
    Docker image serves `base_commit`, `delivered`, or any commit inside that image without checkout,
    and every single-flight lookup propagates owner errors directly to waiters without retries.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closed = False
        self._containers: dict[str, str] = {}
        self._container_inflight: dict[str, threading.Event] = {}
        self._container_errors: dict[str, BaseException] = {}
        self._ckpt_tree_cache: dict[tuple[str, str], set[str]] = {}
        self._ckpt_tree_inflight: dict[tuple[str, str], threading.Event] = {}
        self._ckpt_tree_errors: dict[tuple[str, str], BaseException] = {}
        self._ckpt_file_cache: dict[tuple[str, str, str], str | None] = {}
        self._ckpt_file_inflight: dict[tuple[str, str, str], threading.Event] = {}
        self._ckpt_file_errors: dict[tuple[str, str, str], BaseException] = {}
        self._search_cache: dict[tuple[str, str, str, str], str] = {}
        self._search_inflight: dict[tuple[str, str, str, str], threading.Event] = {}
        self._search_errors: dict[tuple[str, str, str, str], BaseException] = {}
        self._sym_cache: dict[tuple[str, str, str], bool] = {}
        self._sym_inflight: dict[tuple[str, str, str], threading.Event] = {}
        self._sym_errors: dict[tuple[str, str, str], BaseException] = {}
        atexit.register(self.close)

    def __enter__(self) -> BaseRepoReader:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.close()
        return False

    @property
    def active_containers(self) -> dict[str, str]:
        with self._lock:
            return dict(self._containers)

    def close(self) -> None:
        atexit.unregister(self.close)
        with self._lock:
            self._closed = True
            names = list(self._containers.values())
            self._containers.clear()
        if not names:
            return
        subprocess.run(["docker", "rm", "-f", *names], capture_output=True, timeout=60)

    def _single_flight(
        self,
        cache: dict[Any, _T],
        inflight: dict[Any, threading.Event],
        errors: dict[Any, BaseException],
        key: Any,
        compute: Callable[[], _T],
    ) -> _T:
        while True:
            with self._lock:
                if key in cache:
                    return cache[key]
                err = errors.get(key)
                if err is not None:
                    raise err
                ev = inflight.get(key)
                if ev is None:
                    ev = threading.Event()
                    inflight[key] = ev
                    break
            ev.wait()
        try:
            val = compute()
            with self._lock:
                cache[key] = val
            return val
        except BaseException as exc:
            with self._lock:
                errors[key] = exc
            raise
        finally:
            with self._lock:
                inflight.pop(key, None)
            ev.set()

    def _ensure_container(self, image_id: str) -> str:
        img = str(image_id)
        while True:
            with self._lock:
                if self._closed:
                    raise RuntimeError("BaseRepoReader is already closed")
                cname = self._containers.get(img)
                if cname is not None:
                    return cname
                err = self._container_errors.get(img)
                if err is not None:
                    raise err
                ev = self._container_inflight.get(img)
                if ev is None:
                    ev = threading.Event()
                    self._container_inflight[img] = ev
                    break
            ev.wait()
        cname = f"eviweave-ro-{uuid.uuid4().hex[:16]}"
        registered = False
        try:
            proc = subprocess.run(
                [
                    "docker", "run", "--detach", "--init",
                    "--name", cname,
                    "--network", "none",
                    "--read-only",
                    "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges:true",
                    "--entrypoint", "sleep",
                    img, "infinity",
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"docker run failed for read-only container ({img}): {proc.stderr.strip()}")
            with self._lock:
                if not self._closed:
                    self._containers[img] = cname
                    registered = True
            if not registered:
                raise RuntimeError("BaseRepoReader is already closed")
            return cname
        except BaseException as exc:
            if not registered:
                subprocess.run(["docker", "rm", "-f", cname], capture_output=True, timeout=30)
            with self._lock:
                if not self._closed:
                    self._container_errors[img] = exc
            raise
        finally:
            with self._lock:
                self._container_inflight.pop(img, None)
            ev.set()

    def _exec_bytes(
        self,
        image_id: str,
        argv: list[str],
        *,
        input_bytes: bytes | None = None,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[bytes]:
        cname = self._ensure_container(image_id)
        cmd = ["docker", "exec"]
        if input_bytes is not None:
            cmd.append("-i")
        cmd.append(cname)
        cmd.extend(argv)
        proc = subprocess.run(cmd, input=input_bytes, capture_output=True, timeout=timeout)
        if proc.returncode == 125:
            raise RuntimeError(
                f"docker exec failed ({proc.returncode}) in {cname}: {proc.stderr.decode('utf-8', 'replace').strip()}"
            )
        return proc

    def _exec_text(
        self,
        image_id: str,
        argv: list[str],
        *,
        input_text: str | None = None,
        timeout: int = 60,
    ) -> subprocess.CompletedProcess[str]:
        in_b = input_text.encode("utf-8") if input_text is not None else None
        proc = self._exec_bytes(image_id, argv, input_bytes=in_b, timeout=timeout)
        return subprocess.CompletedProcess(
            args=proc.args,
            returncode=proc.returncode,
            stdout=proc.stdout.decode("utf-8", "replace"),
            stderr=proc.stderr.decode("utf-8", "replace"),
        )

    def _get_commit_tree(self, image_id: str, head: str) -> set[str]:
        """Return cached set of all repo-relative file paths committed at `(image_id, head)`."""
        key = (str(image_id), str(head))

        def _fetch() -> set[str]:
            proc = self._exec_text(
                key[0],
                ["git", "-c", "safe.directory=/app", "-C", "/app", "ls-tree", "-r", "--name-only", key[1]],
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git ls-tree failed for {key[0]}@{key[1]}: {proc.stderr.strip()}")
            return set(proc.stdout.splitlines())

        return self._single_flight(self._ckpt_tree_cache, self._ckpt_tree_inflight, self._ckpt_tree_errors, key, _fetch)

    def paths_at(self, *, image_id: str, head: str) -> list[str]:
        """List committed paths for retrieving related examples at a fixed revision."""
        return sorted(self._get_commit_tree(image_id, head))

    def _read_blob_at(self, image_id: str, head: str, clean_rel: str) -> str | None:
        """Read and cache exact committed file text at `(image_id, head, clean_rel)` via `git show` only."""
        key = (str(image_id), str(head), clean_rel)

        def _fetch() -> str | None:
            proc = self._exec_bytes(
                key[0],
                ["git", "-c", "safe.directory=/app", "-C", "/app", "show", f"{key[1]}:{clean_rel}"],
                timeout=30,
            )
            return proc.stdout.decode("utf-8", errors="replace") if proc.returncode == 0 else None

        return self._single_flight(self._ckpt_file_cache, self._ckpt_file_inflight, self._ckpt_file_errors, key, _fetch)

    def git_diff(self, cp: dict[str, Any], base_commit: str, *, workdir: str = "/app") -> str:
        """Run strictly blind `git diff --no-ext-diff <base_commit> <head>` inside a persistent read-only container."""
        img_id = str(cp["image_id"])
        head = str(cp.get("head") or "HEAD")
        wd = str(workdir or "/app")
        proc = self._exec_text(
            img_id,
            ["git", "-c", f"safe.directory={wd}", "-C", wd, "diff", "--no-ext-diff", str(base_commit), head],
            timeout=60,
        )
        proc.check_returncode()
        return proc.stdout

    def read_lines_at(
        self,
        *,
        image_id: str,
        head: str,
        rel_path: str,
        start_line: int = 1,
        end_line: int | None = None,
    ) -> str:
        """Read a numbered line slice strictly from committed `(image_id, head)` with full file caching."""
        clean = _normalize_repo_rel(rel_path)
        if not clean:
            return "ERROR: invalid or empty path"
        text = self._read_blob_at(image_id, head, clean)
        if text is None:
            return f"ERROR: file not found at commit {head[:12]}: {clean}"
        lines = text.splitlines()
        s = max(1, int(start_line or 1))
        e_req = int(end_line) if end_line else (s + 119)
        e = min(len(lines), max(s, e_req), s + 159)
        numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
        return f"FILE {clean} (lines {s}-{e} of {len(lines)}):\n" + "\n".join(numbered)

    def search_at(
        self,
        *,
        image_id: str,
        head: str,
        pattern: str,
        path_prefix: str = "",
    ) -> str:
        """Run `git grep -n -I -E -e <pattern>` strictly at `(image_id, head)` with single-flight caching."""
        if not pattern:
            return "ERROR: empty pattern"
        clean_p = _normalize_repo_rel(path_prefix) if path_prefix else ""
        key = (str(image_id), str(head), str(pattern), clean_p)

        def _run_grep() -> str:
            cmd = ["git", "-c", "safe.directory=/app", "-C", "/app", "grep", "-n", "-I", "-E", "-e", str(pattern), key[1]]
            if clean_p:
                cmd.extend(["--", clean_p])
            proc = self._exec_bytes(key[0], cmd, timeout=30)
            if proc.returncode not in (0, 1):
                return f"ERROR: git grep failed: {proc.stderr.decode('utf-8', 'replace')[:300]}"
            raw_lines = proc.stdout.decode("utf-8", errors="replace").splitlines()
            if not raw_lines:
                return "(0 matches)"
            prefix = f"{key[1]}:"
            cleaned = [ln[len(prefix):] if ln.startswith(prefix) else ln for ln in raw_lines[:35]]
            more = f"\n... ({len(raw_lines) - 35} more matches)" if len(raw_lines) > 35 else ""
            return "\n".join(cleaned) + more

        return self._single_flight(self._search_cache, self._search_inflight, self._search_errors, key, _run_grep)

    def symbol_exists_at(self, *, image_id: str, head: str, symbol: str) -> bool:
        key = (str(image_id), str(head), str(symbol))

        def _check() -> bool:
            proc = self._exec_bytes(
                key[0],
                ["git", "-c", "safe.directory=/app", "-C", "/app", "grep", "-q", "-F", "-w", "-e", key[2], key[1]],
                timeout=20,
            )
            return proc.returncode == 0

        return self._single_flight(self._sym_cache, self._sym_inflight, self._sym_errors, key, _check)

    def read_blob_at(self, *, image_id: str, head: str, rel_path: str) -> str | None:
        """Read and cache exact committed file text at `(image_id, head, rel_path)` via `git show` only."""
        clean = _normalize_repo_rel(rel_path)
        if not clean:
            return None
        return self._read_blob_at(image_id, head, clean)

    def file_exists_at(self, *, image_id: str, head: str, rel_path: str) -> bool:
        clean = _normalize_repo_rel(rel_path)
        if not clean:
            return False
        return clean in self._get_commit_tree(image_id, head)


class CheckpointContainerPool:
    """Thread-safe pool reusing up to `max_per_key` clean containers per `(image_id, head)` checkpoint.

    After each probe run, injected files are removed and `git status --porcelain` is verified;
    any dirty container (or any run with `build_commands` or error) is discarded immediately
    so every probe executes on an identical clean checkpoint state.
    """

    def __init__(self, max_per_key=3, max_total_idle=16):
        if isinstance(max_per_key, bool) or not isinstance(max_per_key, int) or max_per_key < 1:
            raise ValueError(f"max_per_key must be an integer >= 1, got {max_per_key!r}")
        if isinstance(max_total_idle, bool) or not isinstance(max_total_idle, int) or max_total_idle < 0:
            raise ValueError(f"max_total_idle must be an integer >= 0, got {max_total_idle!r}")
        self._max_per_key = max_per_key
        self._max_total_idle = max_total_idle
        self._meta_lock = threading.Lock()
        self._pools = {}  # key -> {"sem": Semaphore, "idle": deque[(ExitStack, Container)]}
        self._idle_lru = deque()  # global FIFO/LRU order of (key, stack) for global idle bounding
        self._tmp_root = Path(tempfile.mkdtemp(prefix="eviweave-pool-"))
        self._closed = False
        atexit.register(self.close)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _get_key_pool(self, key):
        with self._meta_lock:
            if self._closed:
                raise RuntimeError("CheckpointContainerPool is already closed")
            kp = self._pools.get(key)
            if kp is None:
                kp = {"sem": threading.Semaphore(self._max_per_key), "idle": deque()}
                self._pools[key] = kp
            return kp

    @contextmanager
    def acquire(self, checkpoint, *, injected_paths=(), invalidate_after=False):
        key = (checkpoint["image_id"], checkpoint["head"])
        kp = self._get_key_pool(key)
        kp["sem"].acquire()
        stack = None
        runtime = None
        try:
            with self._meta_lock:
                if self._closed:
                    raise RuntimeError("CheckpointContainerPool is already closed")
                if kp["idle"]:
                    stack, runtime = kp["idle"].popleft()
                    try:
                        self._idle_lru.remove((key, stack))
                    except ValueError:
                        pass
            reused = runtime is not None
            if runtime is None:
                stack = ExitStack()
                meta_dir = self._tmp_root / f"{uuid.uuid4().hex[:8]}_{checkpoint['head'][:12]}"
                runtime = stack.enter_context(open_container(checkpoint["image_id"], checkpoint["head"], meta_dir))
                closed_during_open = False
                with self._meta_lock:
                    if self._closed:
                        closed_during_open = True
                if closed_during_open:
                    stack.close()
                    stack = None
                    raise RuntimeError("CheckpointContainerPool is already closed")

            runtime.reused = reused
            dirty = bool(invalidate_after)
            try:
                yield runtime
            except BaseException:
                dirty = True
                raise
            finally:
                if not dirty:
                    try:
                        app_rels = [p.removeprefix("/app/") for p in injected_paths if p.startswith("/app/")]
                        other_paths = [p for p in injected_paths if not p.startswith("/app/")]
                        cleanup_parts = [f'rm -rf {shlex.quote(runtime.scratch)}/*']
                        if app_rels:
                            quoted_rels = " ".join(shlex.quote(r) for r in app_rels)
                            cleanup_parts.append(
                                f'for f in {quoted_rels}; do '
                                'if git -c safe.directory=/app -C /app ls-files --error-unmatch "$f" >/dev/null 2>&1; then '
                                'git -c safe.directory=/app -C /app checkout -- "$f"; '
                                'else rm -f "/app/$f"; fi; done'
                            )
                        if other_paths:
                            cleanup_parts.append("rm -f " + " ".join(shlex.quote(p) for p in other_paths))
                        cleanup_parts.append("git -c safe.directory=/app -C /app status --porcelain")
                        st = runtime.control(["sh", "-c", "; ".join(cleanup_parts)]).stdout.decode(errors="replace").strip()
                        if st:
                            dirty = True
                    except BaseException:
                        dirty = True
                if dirty:
                    stack.close()
                else:
                    to_evict = []
                    with self._meta_lock:
                        if self._closed or self._max_total_idle == 0:
                            to_evict.append(stack)
                        else:
                            kp["idle"].append((stack, runtime))
                            self._idle_lru.append((key, stack))
                            while len(self._idle_lru) > self._max_total_idle:
                                old_key, old_stack = self._idle_lru.popleft()
                                old_kp = self._pools.get(old_key)
                                if old_kp is not None:
                                    old_kp["idle"] = deque(
                                        (s, r) for (s, r) in old_kp["idle"] if s is not old_stack
                                    )
                                to_evict.append(old_stack)
                    for st_ev in to_evict:
                        st_ev.close()
        finally:
            kp["sem"].release()

    def close(self):
        atexit.unregister(self.close)
        with self._meta_lock:
            self._closed = True
            to_close = []
            for kp in self._pools.values():
                while kp["idle"]:
                    st, _ = kp["idle"].popleft()
                    to_close.append(st)
            self._pools.clear()
            self._idle_lru.clear()
        errors = []
        if to_close:
            def _close_one(st):
                try:
                    st.close()
                except BaseException as exc:
                    return exc
                return None

            if len(to_close) == 1:
                err = _close_one(to_close[0])
                if err is not None:
                    errors.append(err)
            else:
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(to_close), 12)) as cex:
                    for err in cex.map(_close_one, to_close):
                        if err is not None:
                            errors.append(err)
        shutil.rmtree(self._tmp_root, ignore_errors=True)
        if errors:
            raise errors[0]


def patch_paths(patch):
    paths = []
    for line in patch.splitlines():
        if line.startswith(('+++ ', '--- ')) and line[4:] != '/dev/null':
            path = shlex.split(line[4:])[0]
            paths.append('/app/' + path[2:])
    return sorted(set(paths))


def snapshot_paths(runtime, paths):
    request = {'operation': 'files', 'paths': paths}
    process = runtime.control(['python3', '-I', '-c', SCRIPT], input_bytes=json.dumps(request).encode())
    return json.loads(process.stdout)


def _execute_in_runtime(runtime, checkpoint, command, out, *, workdir='/app', env=None,
                        build_commands=(), timeout=120, source_paths=(), files=(), write_container_meta=False):
    result = {'status': 'completed', 'checkpoint': checkpoint, 'builds': [], 'execution': None}
    c_out = out / 'container'
    if write_container_meta:
        c_out.mkdir(parents=True, exist_ok=True)
        write_json(c_out / 'container.json', {
            'name': runtime.name,
            'image_id': runtime.image_id,
            'head': runtime.base_commit,
            'network': 'none',
            'host_mounts': [],
            'reused': runtime.reused,
        })
    for source, destination in files:
        runtime.copy_to(source, destination)
    before = snapshot_paths(runtime, list(source_paths)) if source_paths else {}
    for index, build in enumerate(build_commands):
        record = runtime.run(build, 'build_' + str(index), workdir=workdir, env=env, timeout=timeout, output_dir=c_out)
        result['builds'].append(record)
        if record['status'] != 'completed' or record['returncode'] != 0:
            result['status'] = 'build_failed'
            break
    if result['status'] == 'completed':
        result['execution'] = runtime.run(command, 'test', workdir=workdir, env=env, timeout=timeout,
                                          output_dir=c_out, separate_streams=bool(files))
        result['status'] = result['execution']['status']
    after = snapshot_paths(runtime, list(source_paths)) if source_paths else {}
    result['sources'] = {'before': before, 'after': after, 'unchanged': before == after if source_paths else None}
    return result


def run_in_checkpoint(checkpoint, command, out, *, workdir='/app', env=None,
                      build_commands=(), timeout=120, source_paths=(), files=(), container_pool=None):
    out = Path(out).resolve()
    out.mkdir(parents=True)
    plan = {'checkpoint': checkpoint, 'command': command, 'workdir': workdir,
            'env': env or {}, 'build_commands': list(build_commands),
            'timeout': timeout, 'source_paths': list(source_paths),
            'files': [{'source':str(source),'destination':destination} for source,destination in files]}
    write_json(out / 'plan.json', plan)
    if container_pool is not None:
        injected_dests = [destination for _, destination in files]
        with container_pool.acquire(
            checkpoint,
            injected_paths=injected_dests,
            invalidate_after=bool(build_commands),
        ) as runtime:
            result = _execute_in_runtime(
                runtime, checkpoint, command, out,
                workdir=workdir, env=env, build_commands=build_commands,
                timeout=timeout, source_paths=source_paths, files=files,
                write_container_meta=True,
            )
    else:
        with open_container(checkpoint['image_id'], checkpoint['head'], out / 'container') as runtime:
            result = _execute_in_runtime(
                runtime, checkpoint, command, out,
                workdir=workdir, env=env, build_commands=build_commands,
                timeout=timeout, source_paths=source_paths, files=files,
                write_container_meta=False,
            )
    write_json(out / 'result.json', result)
    return result
