"""Atomic probe wrapping, public-API admission guards, observation parsing, and setup-error detection."""

from __future__ import annotations

import ast
import io
import json
import posixpath
import re
import textwrap
import tokenize
from collections.abc import Callable, Iterable, Iterator
from pathlib import PurePosixPath
from typing import Any

from .anchors import _parser

# ---------------------------------------------------------------------------
# 1. Patch Path & Public-API Admission Guards
# ---------------------------------------------------------------------------

_ANY_IMPORT_SPEC_RE = re.compile(r"""(?:from\s+|import\s+|require\s*\(\s*)(['"])([^'"]+)\1""")
_JS_EXT_RE = re.compile(r"\.(?:[cm]?[jt]sx?)$")
JS_EMITTED = {".ts": ".js", ".tsx": ".js", ".mts": ".mjs", ".cts": ".cjs"}
_PROBE_MODULE_EXT_RE = re.compile(r"\.(?:py|[cm]?[jt]sx?)$")
_PATCH_NEW_FILE_RE = re.compile(r"(?m)^--- /dev/null\n\+\+\+ b/(.+)$")


def is_non_prod_source_path(rel_path: str) -> bool:
    """True iff a repo-relative path belongs to tests, fixtures, snapshots, or docs (Python & JS/TS)."""
    pl = "/" + (rel_path or "").strip().lower().lstrip("/")
    base = pl.rsplit("/", 1)[-1]
    directories = {seg.strip("_") for seg in pl.split("/")[:-1]}
    if directories & {"tests", "test", "fixtures", "fixture", "docs"}:
        return True
    if any(marker in pl for marker in (".test.", ".spec.", ".snap")):
        return True
    return base.startswith("test_") or base.endswith(("_test.py", "_test.go", ".md", ".rst")) or base == "conftest.py"


def patch_added_import_paths(paths: Iterable[str]) -> set[str]:
    """Represent added Git paths as probe import paths, including extensionless module names."""
    added: set[str] = set()
    for path in paths:
        full = "/app/" + path.lstrip("/")
        added.add(full)
        added.add(_PROBE_MODULE_EXT_RE.sub("", full))
    return added


def extract_patch_added_files(submitted_patch: str) -> set[str]:
    """Return normalized `/app/...` paths and extensionless stems of files newly created by `submitted_patch`."""
    return patch_added_import_paths(path.strip() for path in _PATCH_NEW_FILE_RE.findall(submitted_patch or ""))


def _py_module_suffixes(stem: str) -> set[str]:
    """Derive candidate dotted Python module paths from a normalized `/app/...` file stem."""
    rel = stem.removeprefix("/app/").lstrip("/")
    rel = rel.removesuffix("/__init__")
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return set()
    mods = {".".join(parts)}
    for i in range(1, min(len(parts), 3)):
        if parts[i - 1] in ("src", "lib", "libs", "packages", "python") or i >= 2 and parts[i - 2] in ("libs", "packages"):
            mods.add(".".join(parts[i:]))
    return {m for m in mods if m}


def _issue_names_module(
    paths: set[str], issue_names: set[str], added_module_stems: set[str],
    python_names: Iterable[str] = (),
) -> bool:
    """Accept an exact qualified path or a filename with a single added module owner."""
    if any("." in mod and mod in issue_names for mod in python_names):
        return True
    for path in paths:
        rel = path.removeprefix("/app/")
        if rel in issue_names and "/" in rel:
            return True
        name = posixpath.basename(rel)
        if name in issue_names and _PROBE_MODULE_EXT_RE.search(name):
            stem_name = _PROBE_MODULE_EXT_RE.sub("", name)
            if sum(posixpath.basename(stem) == stem_name for stem in added_module_stems) == 1:
                return True
    return False


def _module_index(patch_added_files: Iterable[str], issue_text: str) -> tuple[set[str], dict[str, set[str]]]:
    issue_names = {
        token.rstrip(".").removeprefix("/app/").removeprefix("./")
        for token in re.findall(r"[\w/@.$-]+", issue_text or "")
    }
    paths_by_stem: dict[str, set[str]] = {}
    for path in patch_added_files:
        stem = _PROBE_MODULE_EXT_RE.sub("", path)
        paths_by_stem.setdefault(stem, set()).add(path)
    return issue_names, paths_by_stem


def _issue_names_js_module(
    stem: str, paths: set[str], issue_names: set[str], added_module_stems: set[str],
) -> bool:
    """Match the source's public spellings independently of the probe's import spelling."""
    names = {stem}
    for path in paths:
        if not (ext := _JS_EXT_RE.search(path)):
            continue
        names.add(path)
        if ext[0] in JS_EMITTED:
            names.add(stem + JS_EMITTED[ext[0]])
        if ext[0] == ".tsx":
            names.add(stem + ".jsx")
    if stem.endswith("/index") and posixpath.dirname(stem) not in added_module_stems:
        names.add(posixpath.dirname(stem))
    return _issue_names_module(names, issue_names, added_module_stems)


def private_module_paths(patch_added_files: Iterable[str], issue_text: str) -> list[str]:
    """Report patch-only production modules that should not be imported by generated probes."""
    issue_names, paths_by_stem = _module_index(patch_added_files, issue_text)
    stems = set(paths_by_stem)
    private = []
    for stem, paths in paths_by_stem.items():
        for path in paths:
            if not _PROBE_MODULE_EXT_RE.search(path) or is_non_prod_source_path(path):
                continue
            if path.endswith(".py"):
                named = _issue_names_module({path}, issue_names, stems, _py_module_suffixes(stem))
            else:
                named = _issue_names_js_module(stem, paths, issue_names, stems)
            if not named:
                private.append(path)
    return sorted(private)


def _patch_private_imports(
    code: str,
    *,
    file_path: str,
    patch_added_files: set[str],
    issue_text: str,
) -> Iterator[str]:
    """Yield the original module specifiers regardless of any local import alias."""
    if not patch_added_files or not code:
        return
    base_dir = posixpath.dirname(file_path) if file_path.startswith("/app/") else "/app"
    issue_names, paths_by_stem = _module_index(patch_added_files, issue_text)
    added_module_stems = set(paths_by_stem)

    if file_path.endswith(".py") or "<inline>.py" in file_path:
        try:
            tree = ast.parse(code)
        except SyntaxError:
            return
        added_py_mods: dict[str, str] = {}
        for p in patch_added_files:
            if p.endswith(".py") or not _JS_EXT_RE.search(p):
                stem = p.removesuffix(".py")
                for mod in _py_module_suffixes(stem):
                    added_py_mods[mod] = stem
        if not added_py_mods:
            return

        def _is_exempt(mod: str, stem: str) -> bool:
            return _issue_names_module({stem + ".py"}, issue_names, added_module_stems, (mod,))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    nm = str(alias.name or "")
                    if nm in added_py_mods and not _is_exempt(nm, added_py_mods[nm]):
                        yield nm
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    rel_dir = base_dir
                    for _ in range(node.level - 1):
                        rel_dir = posixpath.dirname(rel_dir)
                    mod_sub = (node.module or "").replace(".", "/")
                    cand = posixpath.normpath(posixpath.join(rel_dir, mod_sub)) if mod_sub else rel_dir
                    if cand in patch_added_files and not _is_exempt(node.module or "", cand):
                        yield "." * node.level + (node.module or "")
                    for alias in node.names:
                        sub_c = posixpath.normpath(posixpath.join(cand, str(alias.name or "")))
                        if sub_c in patch_added_files and not _is_exempt(str(alias.name or ""), sub_c):
                            yield "." * node.level + (node.module + "." if node.module else "") + alias.name
                else:
                    mod = str(node.module or "")
                    if mod in added_py_mods and not _is_exempt(mod, added_py_mods[mod]):
                        yield mod
                    for alias in node.names:
                        full_m = f"{mod}.{alias.name}" if mod else str(alias.name or "")
                        if full_m in added_py_mods and not _is_exempt(full_m, added_py_mods[full_m]):
                            yield full_m
        return

    for m in _ANY_IMPORT_SPEC_RE.finditer(code):
        spec = m.group(2).strip()
        if not spec.startswith((".", "/app/")):
            continue
        resolved = posixpath.normpath(spec if spec.startswith("/app/") else posixpath.join(base_dir, spec))
        stem = _JS_EXT_RE.sub("", resolved)
        if stem not in paths_by_stem:
            stem += "/index"
        if stem in paths_by_stem and not _issue_names_js_module(
            stem, paths_by_stem[stem], issue_names, added_module_stems,
        ):
            yield spec


def has_patch_private_imports(
    code: str,
    *,
    file_path: str,
    patch_added_files: set[str],
    issue_text: str = "",
) -> bool:
    """Whether the code imports a patch-added internal module."""
    return any(_patch_private_imports(
        code, file_path=file_path, patch_added_files=patch_added_files, issue_text=issue_text,
    ))


def extract_patch_added_symbols(prod_diff: str) -> set[str]:
    """Extract top-level / exported symbol names defined on `+` lines of `prod_diff`."""
    syms: set[str] = set()
    py_pat = re.compile(r"^\+(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)\b")
    js_pat = re.compile(
        r"^\+\s*export\s+(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
        r"(?:function|class|const|let|var|enum|type|interface)\s+([A-Za-z_$][A-Za-z0-9_$]*)\b"
    )
    js_reexport_pat = re.compile(r"^\s*export\s*(?:type\s+)?\{")
    reexport_open = False
    for ln in (prod_diff or "").splitlines():
        if ln.startswith(("@@", "diff --git ")):
            reexport_open = False
        if not ln.startswith(("+", " ")) or ln.startswith("+++"):
            continue
        added = ln[0] == "+"
        if added:
            declaration = py_pat.match(ln) or js_pat.match(ln)
            if declaration:
                syms.add(declaration.group(1))
        code = ln[1:]
        opener = js_reexport_pat.match(code)
        if opener or reexport_open:
            entries, close, _ = (code[opener.end():] if opener else code).partition("}")
            reexport_open = not close
            if added:
                for entry in entries.partition("//")[0].split(","):
                    names = entry.split()
                    if names and re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", names[-1]):
                        syms.add(names[-1])
    return syms


def extract_imported_symbols(code: str) -> list[str]:
    """Extract explicitly imported symbol names from Python (including multiline) or JS/TS import statements."""
    found: list[str] = []
    text = code or ""
    py_parsed = False
    try:
        tree = ast.parse(text)
        py_parsed = True
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    name = str(alias.name or "").strip()
                    if name and name != "*" and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                        found.append(name)
    except SyntaxError:
        pass
    if not py_parsed:
        for m in re.finditer(r"^\s*from\s+\S+\s+import\s+\(([^)]+)\)", text, re.MULTILINE):
            for raw_ln in m.group(1).splitlines():
                clean_ln = raw_ln.split("#", 1)[0]
                for item in clean_ln.split(","):
                    name = item.strip().split(" as ")[0].strip()
                    if name and name != "*" and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                        found.append(name)
        for m in re.finditer(r"^\s*from\s+\S+\s+import\s+([^\n(#]+)", text, re.MULTILINE):
            for item in m.group(1).split(","):
                name = item.strip().split(" as ")[0].strip()
                if name and name != "*" and re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
                    found.append(name)
    js_named_import = r"\b(?:import\s*(?:type\s+)?(?:[A-Za-z_$][\w$]*\s*,\s*)?|(?:const|let|var)\s*)\{([^}]+)\}"
    for m in re.finditer(js_named_import, text):
        for item in m.group(1).split(","):
            tok = re.sub(r"^type\s+", "", item.strip())
            name = tok.split(" as ")[0].split(":")[0].strip()
            if name and re.match(r"^[A-Za-z_$][A-Za-z0-9_$]*$", name):
                found.append(name)
    return found


def find_test_module_imports(code: str) -> list[str]:
    """Return any test-file/test-module imports (prohibited so probes never invoke patch test suites)."""
    hits: list[str] = []
    for m in re.finditer(r"^\s*(?:from\s+([A-Za-z0-9_.]+)\s+import|import\s+([A-Za-z0-9_.]+))", code or "", re.MULTILINE):
        mod = (m.group(1) or m.group(2) or "").strip()
        segs = [s.lower() for s in mod.split(".") if s]
        if any(
            seg in ("tests", "__tests__")
            or seg.startswith("test_")
            or seg.endswith("_test")
            for seg in segs
        ):
            hits.append(mod)
    for m in re.finditer(r"""(?:from\s+|require\s*\(\s*)['"]([^'"]+)['"]""", code or ""):
        spec = m.group(1).strip()
        low = spec.lower()
        base = low.rsplit("/", 1)[-1]
        if (
            "__tests__" in low
            or re.search(r"\.(?:test|spec)(?:\.[a-z0-9]+)?$", base)
            or base.startswith("test_")
        ):
            hits.append(spec)
    return sorted(set(hits))


def private_symbols(symbols, patch_added_syms, issue_text, symbol_exists_in_base):
    """New symbols disallowed as public imports, shared by planning and admission."""
    return [
        sym for sym in sorted(set(symbols) & patch_added_syms)
        if not re.search(rf"\b{re.escape(sym)}\b", issue_text or "")
        and not symbol_exists_in_base(sym)
    ]


def check_probe_import_guard(
    *,
    imports_code: str,
    body_code: str,
    patch_added_syms: set[str],
    issue_text: str,
    symbol_exists_in_base: Callable[[str], bool],
) -> str | None:
    """Enforce universal public-API portability before executing a probe.

    Returns an actionable error message if violated, else None.
    """
    combined = (imports_code or "") + "\n" + (body_code or "")
    test_mods = find_test_module_imports(combined)
    if test_mods:
        return (
            "PUBLIC_API_GUARD: importing test module(s) "
            + ", ".join(test_mods)
            + " is disallowed. Import only production public APIs from base or named in ISSUE SPECIFICATION."
        )
    bad_syms = private_symbols(
        extract_imported_symbols(combined), patch_added_syms, issue_text, symbol_exists_in_base
    )
    if bad_syms:
        return (
            "PUBLIC_API_GUARD: imported symbol(s) "
            + ", ".join(bad_syms)
            + " were introduced by SUBMITTED PATCH, do not exist in base commit, and are not named in ISSUE SPECIFICATION. "
            + "Invoke the public API from base or named in ISSUE SPECIFICATION instead."
        )
    return None


# ---------------------------------------------------------------------------
# 2. Runtime Observation Helpers & Atomic Probe Harness (Python & JS/TS)
# ---------------------------------------------------------------------------

_EW_HARNESS_MARKER = "EVIWEAVE_GRAFT_OBS "

_EW_HELPER_PY = """
import json as _ew_json
import os as _ew_os
import re as _ew_re
import traceback as _ew_tb

_EW_HEX_RE = _ew_re.compile(r' at 0x[0-9a-fA-F]+>')
_ew_orig_print = print

def _ew_ser(v, _seen=None, _depth=0):
    if _seen is None:
        _seen = set()
    if v is None or isinstance(v, (bool, str)):
        return v
    if isinstance(v, (int, float)):
        return v if v == v and abs(v) != float('inf') else str(v)
    if isinstance(v, (bytes, bytearray)):
        return {'__ew_bytes': list(v)}
    if _depth > 16:
        raise ValueError('observation exceeds maximum nesting depth')
    if isinstance(v, BaseException):
        oid = id(v)
        if oid in _seen:
            raise ValueError('circular observation')
        _seen.add(oid)
        try:
            out = {'__ew_error': True, 'name': type(v).__name__, 'message': str(v)}
            if hasattr(v, '__dict__'):
                for k, val in vars(v).items():
                    ks = str(k)
                    if not ks.startswith('_') and ks not in out:
                        out[ks] = _ew_ser(val, _seen, _depth + 1)
            return out
        finally:
            _seen.discard(oid)
    if callable(v) and (isinstance(v, type) or hasattr(v, '__code__') or not hasattr(v, '__dict__')):
        return '[Function:' + str(getattr(v, '__name__', 'anon')) + ']'
    oid = id(v)
    if oid in _seen:
        raise ValueError('circular observation')
    _seen.add(oid)
    try:
        if hasattr(v, 'tolist') and hasattr(v, 'shape') and not isinstance(v, (bytes, bytearray, str)):
            return _ew_ser(v.tolist(), _seen, _depth + 1)
        if isinstance(v, (list, tuple)):
            return [_ew_ser(x, _seen, _depth + 1) for x in v]
        if isinstance(v, (set, frozenset)):
            return [_ew_ser(x, _seen, _depth + 1) for x in sorted(v, key=repr)]
        if isinstance(v, dict):
            out = {str(k): _ew_ser(val, _seen, _depth + 1) for k, val in v.items()}
            if len(out) != len(v):
                raise ValueError('observation keys collide after JSON conversion')
            return out
        if hasattr(v, '__dict__'):
            pub = {str(k): _ew_ser(val, _seen, _depth + 1) for k, val in vars(v).items() if not str(k).startswith('_')}
            if pub:
                return pub
        if hasattr(v, '__slots__'):
            slots = v.__slots__
            if isinstance(slots, str):
                slots = (slots,)
            pub_s = {}
            for k in slots:
                ks = str(k)
                if not ks.startswith('_') and hasattr(v, ks):
                    pub_s[ks] = _ew_ser(getattr(v, ks), _seen, _depth + 1)
            if pub_s:
                return pub_s
        return _EW_HEX_RE.sub('>', repr(v))
    finally:
        _seen.discard(oid)

def _ew_emit(arm, kind, payload):
    try:
        _ew_orig_print('EVIWEAVE_GRAFT_OBS ' + _ew_json.dumps({'arm': arm, 'kind': kind, 'payload': _ew_ser(payload)}), flush=True)
    except (ValueError, TypeError, RecursionError) as _e:
        _ew_orig_print('EVIWEAVE_GRAFT_OBS ' + _ew_json.dumps({'arm': arm, 'kind': 'obs_error', 'payload': str(_e)}), flush=True)

def _ew_origin_in_test(err):
    sf = globals().get('__file__')
    if not sf:
        return False
    frames = _ew_tb.extract_tb(err.__traceback__)
    return bool(frames) and _ew_os.path.abspath(frames[-1].filename) == _ew_os.path.abspath(sf)

def _ew_wrap_expr(arm, fn):
    try:
        val = fn()
    except BaseException as err:
        _ew_emit(arm, 'value', {'outcome': 'threw', 'error': type(err).__name__ + ': ' + str(err), 'origin_in_test': _ew_origin_in_test(err)})
        raise
    _ew_emit(arm, 'value', {'outcome': 'returned', 'value': val})
    return val
""".strip()

_EW_HELPER_JS = """
const __ewOrigLog = console.log.bind(console);
const __ewSelfFile = (() => {
  const m = String(new Error().stack || '').match(/([^\\s(\\n]+?\\.[cm]?[jt]sx?)(?:\\?[^\\s:]*)?:\\d+:\\d+/);
  return m ? m[1].replace(/^file:\\/\\//, '') : '';
})();
function __ewOriginInTest(err) {
  if (!__ewSelfFile || !(err instanceof Error) || typeof err.stack !== 'string') return false;
  for (const ln of err.stack.split('\\n').slice(1)) {
    if (ln.includes('__ewWrapExpr')) continue;
    const m = ln.match(/([^\\s(\\n]+?\\.[cm]?[jt]sx?)(?:\\?[^\\s:]*)?:\\d+:\\d+/);
    if (!m) continue;
    return m[1].replace(/^file:\\/\\//, '') === __ewSelfFile;
  }
  return false;
}
function __ewSer(v, seen, depth) {
  const d = depth || 0;
  if (v === undefined) return { __ew_undefined: true };
  if (v === null || typeof v === 'boolean' || typeof v === 'string') return v;
  if (typeof v === 'number') return Number.isFinite(v) ? v : String(v);
  if (typeof v === 'bigint') return String(v);
  if (typeof v === 'function') return '[Function:' + (v.name || 'anon') + ']';
  if (v instanceof Uint8Array) return { __ew_bytes: Array.from(v) };
  if (d > 16) throw new Error('observation exceeds maximum nesting depth');
  if (v instanceof Error || Object.prototype.toString.call(v) === '[object Error]') {
    if (seen.has(v)) throw new Error('circular observation');
    seen.add(v);
    try {
      const out = { __ew_error: true, name: v.name, message: v.message };
      for (const k of Object.keys(v)) {
        if (k.startsWith('_') || k in out) continue;
        const val = v[k];
        if (val === undefined) continue;
        out[k] = __ewSer(val, seen, d + 1);
      }
      if (v.cause !== undefined && !('cause' in out)) out.cause = __ewSer(v.cause, seen, d + 1);
      return out;
    } finally {
      seen.delete(v);
    }
  }
  if (typeof v === 'object') {
    if (seen.has(v)) throw new Error('circular observation');
    seen.add(v);
    try {
      if (v instanceof Date) return Number.isNaN(v.getTime()) ? 'Invalid Date' : v.toISOString();
      if (v instanceof RegExp) return String(v);
      if (v instanceof Set) {
        return Array.from(v).map((x) => __ewSer(x, seen, d + 1))
          .sort((a, b) => JSON.stringify(a).localeCompare(JSON.stringify(b)));
      }
      if (v instanceof Map) {
        return Array.from(v.entries()).map(([k, val]) => [__ewSer(k, seen, d + 1), __ewSer(val, seen, d + 1)]);
      }
      if (Array.isArray(v)) return Array.from(v, (x) => __ewSer(x, seen, d + 1));
      const out = Object.create(null);
      const proto = Object.getPrototypeOf(v);
      const isPlain = proto === Object.prototype || proto === null;
      for (const k of Object.keys(v)) {
        if (!(k.startsWith('__ew_') || isPlain || !k.startsWith('_'))) continue;
        const val = v[k];
        if (val === undefined) continue;
        out[k] = __ewSer(val, seen, d + 1);
      }
      return out;
    } finally {
      seen.delete(v);
    }
  }
  return String(v);
}
function __ewEmit(arm, kind, payload) {
  try {
    const ser = (kind === 'value' && payload && typeof payload === 'object' && 'value' in payload)
      ? { outcome: payload.outcome, value: __ewSer(payload.value, new Set()) }
      : __ewSer(payload, new Set());
    __ewOrigLog('EVIWEAVE_GRAFT_OBS ' + JSON.stringify({ arm, kind, payload: ser }));
  } catch (e) {
    __ewOrigLog('EVIWEAVE_GRAFT_OBS ' + JSON.stringify({ arm, kind: 'obs_error', payload: String(e) }));
  }
}
function __ewWrapExpr(arm, fn) {
  try {
    const val = fn();
    if (val && typeof val.then === 'function') {
      return val.then(
        (resolved) => { __ewEmit(arm, 'value', { outcome: 'returned', value: resolved }); return resolved; },
        (err) => { __ewEmit(arm, 'value', { outcome: 'threw', error: err instanceof Error ? (err.name + ': ' + err.message) : String(err), origin_in_test: __ewOriginInTest(err) }); throw err; }
      );
    }
    __ewEmit(arm, 'value', { outcome: 'returned', value: val });
    return val;
  } catch (err) {
    __ewEmit(arm, 'value', { outcome: 'threw', error: err instanceof Error ? (err.name + ': ' + err.message) : String(err), origin_in_test: __ewOriginInTest(err) });
    throw err;
  }
}
""".strip()


def _split_leading_imports(code: str) -> tuple[str, str]:
    """Split top-of-file JS/TS import statements (and leading comments) from executable body."""
    lines = code.splitlines()
    imp_lines: list[str] = []
    body_lines: list[str] = []
    in_imports = True
    brace_depth = 0
    for ln in lines:
        s = ln.strip()
        if in_imports:
            if not s or s.startswith(("//", "/*", "*")):
                imp_lines.append(ln)
                continue
            if s.startswith("import ") or brace_depth > 0:
                imp_lines.append(ln)
                brace_depth = max(0, brace_depth + s.count("{") - s.count("}"))
                continue
            in_imports = False
        body_lines.append(ln)
    return "\n".join(imp_lines), "\n".join(body_lines)


def _split_py_future_header(code: str) -> tuple[str, str]:
    """Keep leading comments, module docstring, and `from __future__ import ...` above injected Python helpers."""
    lines = code.splitlines()
    head: list[str] = []
    idx = 0
    n = len(lines)
    while idx < n:
        s = lines[idx].strip()
        if not s or s.startswith(("#", "from __future__ import")):
            head.append(lines[idx])
            idx += 1
            continue
        if s.startswith(('"""', "'''")) and idx == len(head):
            q = s[:3]
            head.append(lines[idx])
            idx += 1
            if s.count(q) < 2:
                while idx < n:
                    head.append(lines[idx])
                    if q in lines[idx]:
                        idx += 1
                        break
                    idx += 1
            continue
        break
    return "\n".join(head), "\n".join(lines[idx:])


def _inject_helper_after_imports(code: str, *, is_python: bool = False) -> str:
    if is_python:
        header, body = _split_py_future_header(code)
        parts = [p for p in (header, _EW_HELPER_PY, body) if p]
        return "\n\n".join(parts)
    header, body = _split_leading_imports(code)
    prefix = "// @ts-nocheck" if not header.lstrip().startswith("// @ts-nocheck") else ""
    parts = [p for p in (prefix, header, _EW_HELPER_JS, body) if p]
    return "\n\n".join(parts)


def detect_slot_runner(slot_dest: str, slot_cmd: str) -> str:
    """Detect native test runner flavor from the isolated slot destination and command."""
    dest_low = (slot_dest or "").lower()
    cmd_low = (slot_cmd or "").lower()
    if dest_low.endswith(".py"):
        return "unittest" if "unittest" in cmd_low and "pytest" not in cmd_low else "pytest"
    for runner in ("ava", "vitest", "jest", "mocha"):
        if runner in cmd_low:
            return runner
    return "node"


def _indent_block(code: str, spaces: int, *, is_python: bool = True) -> str:
    """Indent logical code lines without corrupting continuation lines inside multiline string/template literals."""
    pad = " " * spaces
    lines = (code or "").splitlines()
    if not lines:
        return ""
    skip_lines: set[int] = set()
    if is_python:
        try:
            fstr_mid = getattr(tokenize, "FSTRING_MIDDLE", None)
            for tok in tokenize.generate_tokens(io.StringIO(code).readline):
                if (tok.type == tokenize.STRING or (fstr_mid is not None and tok.type == fstr_mid)) and tok.end[0] > tok.start[0]:
                    for ln_no in range(tok.start[0] + 1, tok.end[0] + 1):
                        skip_lines.add(ln_no)
        except (tokenize.TokenError, IndentationError):
            pass
    else:
        in_tmpl = False
        in_single = False
        in_double = False
        for ln_no, ln in enumerate(lines, 1):
            if in_tmpl:
                skip_lines.add(ln_no)
            i = 0
            while i < len(ln):
                ch = ln[i]
                if ch == "\\" and (in_tmpl or in_single or in_double):
                    i += 2
                    continue
                if not in_tmpl and not in_single and not in_double and ln[i : i + 2] == "//":
                    break
                if ch == "`" and not in_single and not in_double:
                    in_tmpl = not in_tmpl
                elif ch == "'" and not in_tmpl and not in_double:
                    in_single = not in_single
                elif ch == '"' and not in_tmpl and not in_single:
                    in_double = not in_double
                i += 1
            in_single = False
            in_double = False
    return "\n".join(
        ln if ln_no in skip_lines else ((pad + ln) if ln.strip() else "")
        for ln_no, ln in enumerate(lines, 1)
    )


def _py_outer_nodes(fn: ast.AsyncFunctionDef) -> Iterable[ast.AST]:
    """A helper's return or await does not belong to the probe itself."""
    todo = list(fn.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        yield node
        todo.extend(ast.iter_child_nodes(node))


def _py_empty_return(node: ast.stmt) -> bool:
    match node:
        case ast.Return(value=None | ast.Constant(value=None) | ast.Dict(keys=[]) | ast.List(elts=[])):
            return True
        case ast.Return(value=ast.Dict(keys=[ast.Constant(value="rows")], values=[ast.List(elts=[])])):
            return True
    return False


def _js_empty_return(node) -> bool:
    if node.type != "return_statement":
        return False
    # Restrict the check to the outer return expression. Helpers and conditional
    # alternatives may legitimately return empty arrays or raise on one input.
    expr = next((child for child in node.named_children if child.type != "comment"), None)
    while expr and expr.type in {"parenthesized_expression", "as_expression"}:
        expr = expr.named_children[0]
    if expr is None or expr.type in {"null", "undefined"}:
        return True
    if expr.type == "object":
        if not expr.named_child_count:
            return True
        pair = expr.named_children[0]
        if expr.named_child_count != 1 or pair.type != "pair":
            return False
        if pair.child_by_field_name("key").text.strip(b"'\"") != b"rows":
            return False
        expr = pair.child_by_field_name("value")
    return expr.type == "array" and not expr.named_child_count


_NEWLINE_HINT = (
    "Literal newline escape outside a string. Use actual line breaks in the decoded "
    "imports and body. Encode each line break only once in JSON."
)


def _python_syntax_error(exc: SyntaxError, section: str) -> str:
    # CPython points at the character following the line-continuation backslash.
    if exc.text and exc.offset and exc.text[exc.offset - 2:exc.offset] in (r"\n", r"\r"):
        return f"syntax_error in {section}: {_NEWLINE_HINT}"
    return f"syntax_error in {section}: {exc}"


def _js_probe_error(code: str, slot_dest: str, check_submission: bool) -> str | None:
    suffix = PurePosixPath(slot_dest).suffix
    if suffix in {".js", ".jsx", ".mjs", ".cjs"}:
        # JavaScript can contain JSX, but TypeScript annotations are not valid.
        import tree_sitter_javascript
        from tree_sitter import Language, Parser

        parser = Parser(Language(tree_sitter_javascript.language()))
    else:
        parser = _parser(suffix)
    root = parser.parse(code.encode()).root_node
    if root.has_error:
        # Recovery can mark the entire wrapper as ERROR. Descend through it
        # to the first failing subtree, including zero-width missing tokens.
        node = root
        while (child := next((c for c in node.children if c.has_error), None)) is not None:
            node = child
        # Escapes inside strings/templates belong to those nodes. Only the
        # bare escape token directly under ERROR is an invalid line break.
        escape = next((c for c in node.children
                       if c.type == "escape_sequence" and c.text in (b"\\n", b"\\r")), None)
        row, byte_col = (escape or node).start_point
        line = code.split("\n")[row]
        col = len(line.encode()[:byte_col].decode())
        excerpt = line[max(0, col - 80):col + 80]
        hint = _NEWLINE_HINT + " " if escape else ""
        return f"syntax_error at {row + 1}:{col + 1} in wrapped file: {hint}{excerpt}"

    # Every runner invokes the same graft callback in its final statement.
    todo = [root.named_children[-1]]
    while todo:
        node = todo.pop()
        if node.type == "call_expression" and node.child_by_field_name("function").text == b"__ewWrapExpr":
            callback = node.child_by_field_name("arguments").named_children[-1]
            break
        todo.extend(node.named_children)
    else:
        return "missing_outer_return"
    todo = callback.child_by_field_name("body").named_children
    reason = "missing_outer_return"
    while todo:
        node = todo.pop()
        if node.type == "yield_expression":
            return "syntax_error: yield outside a generator function"
        if node.type in {"return_statement", "throw_statement"}:
            if not check_submission or not _js_empty_return(node):
                reason = None
            elif reason:
                reason = "empty_rows"
        if node.type not in {
            "function_declaration", "function_expression", "arrow_function",
            "generator_function", "generator_function_declaration", "method_definition",
        }:
            todo.extend(node.named_children)
    return reason


def wrap_stage3_atomic_test(
    spec: dict[str, Any],
    *,
    slot_dest: str,
    slot_cmd: str,
    patch_added_files: set[str] | None = None,
    issue_text: str = "",
    check_submission: bool = False,
) -> dict[str, Any]:
    """Mechanically wrap a zero-assertion `(imports, body)` atomic test into an executable isolated slot file."""
    imports = textwrap.dedent(str(spec.get("imports") or "")).strip()
    body = textwrap.dedent(str(spec.get("body") or "")).strip()
    if not body:
        return {"ok": False, "reason": "empty_body"}

    is_py = str(slot_dest or "").endswith(".py")
    runner = detect_slot_runner(slot_dest, slot_cmd)

    raw_combined = f"{imports}\n\n{body}\n"
    private = sorted(set(_patch_private_imports(
        raw_combined,
        file_path=slot_dest,
        patch_added_files=patch_added_files or set(),
        issue_text=issue_text,
    )))
    if private:
        return {
            "ok": False, "reason": "patch_private_import",
            "detail": (
                "Patch-only module(s) " + ", ".join(private)
                + " cannot be imported, even under an alias. Exercise the behavior through a public "
                "entry point from the base commit or explicitly named in the issue."
            ),
        }

    if is_py:
        has_native_assert = False
        indented_py = _indent_block(body, 4, is_python=True)
        try:
            py_tree = ast.parse(f"async def _ew_chk():\n{indented_py}\n")
            outer = list(_py_outer_nodes(py_tree.body[0]))
            uses_await = any(isinstance(n, (ast.Await, ast.AsyncFor, ast.AsyncWith)) for n in outer)
            for n in ast.walk(py_tree):
                if isinstance(n, ast.Assert):
                    has_native_assert = True
                    break
                if (
                    isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "raises"
                    and isinstance(n.func.value, ast.Name) and n.func.value.id == "pytest"
                ):
                    has_native_assert = True
                    break
        except SyntaxError as exc:
            return {"ok": False, "reason": _python_syntax_error(exc, "body")}
        if has_native_assert:
            return {"ok": False, "reason": "contains_native_assert"}
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in outer):
            return {"ok": False, "reason": "outer yield prevents execution of the probe body"}
        exits = [n for n in outer if isinstance(n, (ast.Return, ast.Raise))]
        if not exits:
            return {"ok": False, "reason": "missing_outer_return"}
        if check_submission and all(map(_py_empty_return, exits)):
            return {"ok": False, "reason": "empty_rows"}
    else:
        if re.search(r"\bexpect\s*\(|\bassert(?:\.\w+)?\s*\(|\bt\.(?:is|deepEqual|true|false|throws|throwsAsync)\s*\(", body):
            return {"ok": False, "reason": "contains_native_assert"}

    if is_py:
        imp_lines = [ln for ln in imports.splitlines() if ln.strip()]
        if uses_await:
            imp_lines.append("import asyncio as _ew_asyncio")
        imp_block = "\n".join(imp_lines)
        fn_def = (
            f"async def _ew_s3():\n{indented_py}\n"
            if uses_await
            else f"def _ew_s3():\n{indented_py}\n"
        )
        invoke = "_ew_asyncio.run(_ew_s3())" if uses_await else "_ew_s3()"
        if runner == "unittest":
            test_shell = (
                "import unittest as _ew_unittest\n"
                "class TestEviWeaveStage3(_ew_unittest.TestCase):\n"
                "    def test_eviweave_oracle_pilot(self):\n"
                f"        _ew_wrap_expr('graft', lambda: {invoke})\n"
            )
        else:
            test_shell = (
                "def test_eviweave_oracle_pilot():\n"
                f"    _ew_wrap_expr('graft', lambda: {invoke})\n"
            )
        raw_code = f"{imp_block}\n\n{fn_def}\n{test_shell}\n"
        wrapped = _inject_helper_after_imports(raw_code, is_python=True)
        try:
            compile(wrapped, slot_dest, "exec", dont_inherit=True)
        except SyntaxError as exc:
            return {"ok": False, "reason": _python_syntax_error(exc, "wrapped file")}
        return {"ok": True, "code": wrapped, "display_code": raw_combined.strip(), "runner": runner}

    imp_lines = [ln for ln in imports.splitlines() if ln.strip()]
    indented_js = _indent_block(body, 4, is_python=False)
    if runner == "vitest":
        imp_lines.insert(0, "import { it as __ewIt } from 'vitest';")
        test_shell = (
            "__ewIt('eviweave stage3', async () => {\n"
            "  await __ewWrapExpr('graft', async () => {\n"
            f"{indented_js}\n"
            "  });\n"
            "});\n"
        )
    elif runner == "ava":
        imp_lines.insert(0, "import __ewTest from 'ava';")
        test_shell = (
            "__ewTest('eviweave stage3', async (t) => {\n"
            "  await __ewWrapExpr('graft', async () => {\n"
            f"{indented_js}\n"
            "  });\n"
            "  t.pass();\n"
            "});\n"
        )
    elif runner in ("jest", "mocha"):
        test_shell = (
            "it('eviweave stage3', async () => {\n"
            "  await __ewWrapExpr('graft', async () => {\n"
            f"{indented_js}\n"
            "  });\n"
            "});\n"
        )
    else:
        test_shell = (
            "(async () => {\n"
            "  await __ewWrapExpr('graft', async () => {\n"
            f"{indented_js}\n"
            "  });\n"
            "})();\n"
        )

    imp_block = "\n".join(imp_lines)
    raw_code = f"{imp_block}\n\n{test_shell}"
    wrapped = _inject_helper_after_imports(raw_code, is_python=False)
    if reason := _js_probe_error(wrapped, slot_dest, check_submission):
        return {"ok": False, "reason": reason}
    return {"ok": True, "code": wrapped, "display_code": raw_combined.strip(), "runner": runner}


# ---------------------------------------------------------------------------
# 3. Observation Parsing, Single-Event Selection & Setup-Error Detection
# ---------------------------------------------------------------------------

# `SyntaxError` is excluded from setup-crash regexes because parser/compiler SUTs legitimately raise
# `SyntaxError` inside production code (`origin_in_test=False`). `_SETUP_CRASH_RE` still applies when
# `origin_in_test=False` because cross-implementation mock/arg mismatches often throw 1 frame inside `reference`.
_SETUP_CRASH_RE = re.compile(
    r"\b(?:ReferenceError|ImportError|ModuleNotFoundError|NameError|IndentationError|TabError)\b"
    r"|['\"](?:_?io\.)?(?:StringIO|BytesIO)['\"] object has no attribute"
    r"|AttributeError:\s+(?:module|type object)\s+['\"][^'\"]+['\"]\s+has no attribute"
    r"|TypeError:\s+[^\n]*(?:\bis not a function\b|\bobject is not callable\b|unexpected keyword argument|Cannot (?:read|set) properties of (?:null|undefined))"
    r"|Cannot find module|Cannot find package|does not provide an export|Failed to resolve import",
    re.IGNORECASE,
)
_SWALLOWED_SETUP_CRASH_RE = re.compile(
    r"\b(?:ReferenceError|ImportError|ModuleNotFoundError|NameError|IndentationError|TabError)\b"
    r"|['\"](?:_?io\.)?(?:StringIO|BytesIO)['\"] object has no attribute"
    r"|AttributeError:\s+(?:module|type object)\s+['\"][^'\"]+['\"]\s+has no attribute"
    r"|Cannot find module|Cannot find package|does not provide an export|Failed to resolve import",
    re.IGNORECASE,
)
_ERR_KEY_RE = re.compile(r"(?:^|_)(?:err|error|stderr|exception|traceback|thrown)$", re.IGNORECASE)
_STATUS_BOOL_KEY_RE = re.compile(r"(?:^|_)(?:completed|ok|success|succeeded)$", re.IGNORECASE)


def reported_row_phases(event: dict[str, Any] | None) -> list[str]:
    """Index the probe's own reports by row, without inferring reachability or correctness."""
    if event is None or event["outcome"] != "returned":
        return []
    value = event["value"]
    if not isinstance(value, dict) or not isinstance(value.get("rows"), list):
        return []

    def phase(row):
        if not isinstance(row, dict) or "input" not in row:
            return "unreported"
        label = row.get("phase")
        if label == "missing_return" and "value" not in row and "error" not in row:
            return label
        if label == "observed" and "value" in row and row.get("error") is None:
            return label
        if label in ("setup", "operation", "read") and row.get("error") is not None:
            return label
        return "unreported"

    return [phase(row) for row in value["rows"]]


def named_rows(event):
    """Align observations by input name only when both names occur exactly once."""
    inputs = ("original", "transferred")
    if event is None:
        return "no_event", {}
    if event["outcome"] != "returned":
        return "threw", {}
    phases = reported_row_phases(event)
    if len(phases) != len(inputs):
        return "wrong_row_count", {}
    rows = event["value"]["rows"]
    labels = [r.get("input") if isinstance(r, dict) else None for r in rows]
    if not all(labels.count(name) == 1 for name in inputs):
        return "wrong_input_labels", {}
    if "unreported" in phases:
        return "unreported_phase_or_payload", {}
    return "ok", {r["input"]: r for r in rows}


def is_stage3_setup_error(ev: dict[str, Any] | None) -> bool:
    """Identify setup failures, keeping mixed tables and operation/read errors."""
    if not ev:
        return False
    outcome = ev.get("outcome")
    if outcome == "threw":
        if ev.get("origin_in_test") is True:
            return True
        return bool(_SETUP_CRASH_RE.search(str(ev.get("error") or "")))
    if outcome == "returned" and isinstance(ev.get("value"), dict):
        val_dict = ev["value"]
        # A table catches its own exceptions. Only a nonempty, fully reported
        # table of preparation errors has no observation beyond setup.
        if set(reported_row_phases(ev)) == {"setup"}:
            return True
        for k, v in val_dict.items():
            if isinstance(v, str) and _ERR_KEY_RE.search(str(k)) and _SWALLOWED_SETUP_CRASH_RE.search(v):
                return True
        if len(val_dict) >= 3:
            has_false_status = any(
                _STATUS_BOOL_KEY_RE.search(str(k)) and v is False
                for k, v in val_dict.items()
            )
            if has_false_status and all(v is None or v == "" or v is False for v in val_dict.values()):
                return True
    return False


def parse_graft_observations(stdout: str) -> dict[str, Any]:
    """Read marked JSON events. Concurrent logs may follow an event on the same line."""
    arms: dict[str, dict[str, Any]] = {}
    decoder = json.JSONDecoder()
    # JavaScript strings can contain unescaped Unicode line separators.
    for line in stdout.split("\n"):
        while (pos := line.find(_EW_HARNESS_MARKER)) >= 0:
            raw = line[pos + len(_EW_HARNESS_MARKER) :].lstrip()
            try:
                evt, end = decoder.raw_decode(raw)
            except json.JSONDecodeError as exc:
                # A truncated second event must not make the first look unique.
                match = re.match(r'\{\s*"arm"\s*:\s*"([^"]+)"', raw)
                if match:
                    slot = arms.setdefault(match[1], {"events": [], "obs_errors": []})
                    slot["obs_errors"].append(f"invalid observation JSON: {exc}")
                break
            # Skip the payload, which can itself contain the marker as data.
            line = raw[end:]
            if not isinstance(evt, dict):
                continue
            arm = evt.get("arm")
            kind = evt.get("kind")
            payload = evt.get("payload")
            slot = arms.setdefault(arm, {"events": [], "obs_errors": []})
            if kind == "obs_error":
                slot["obs_errors"].append(payload)
            elif kind == "value" and isinstance(payload, dict) and (
                (payload.get("outcome") == "returned" and "value" in payload)
                or (payload.get("outcome") == "threw" and "error" in payload)
            ):
                slot["events"].append(payload)
            else:
                slot["obs_errors"].append(f"invalid observation: {raw[:end]}")
    return arms


def select_single_event(
    obs: dict[str, Any] | None,
    *,
    fixed_index: int | None = None,
) -> tuple[dict[str, Any] | None, str, int | None]:
    """Select the single captured event from one probe arm observation."""
    if not obs:
        return None, "no_observation", None
    if obs.get("obs_errors"):
        return None, "obs_error", None
    events = obs["events"]
    if not events:
        return None, "no_events", None
    if fixed_index is not None:
        if 0 <= fixed_index < len(events):
            return events[fixed_index], f"ok_fixed_idx_{fixed_index}", fixed_index
        return None, f"fixed_idx_out_of_range_{fixed_index}", None
    if len(events) == 1:
        return events[0], "ok", 0
    return None, f"ambiguous_event_count_{len(events)}", None


def select_probe_event(
    result: dict[str, Any],
    *,
    fixed_index: int | None = None,
) -> tuple[dict[str, Any] | None, str, int | None]:
    """Apply the same admission rule on each implementation, preserving rejected evidence."""
    event, alignment, index = select_single_event(result["arms"].get("graft"), fixed_index=fixed_index)
    if result["status"] != "completed":
        return event, result["status"], index
    if event is None:
        return None, alignment, index
    if is_stage3_setup_error(event):
        return event, "setup_error", index
    if event["outcome"] == "returned" and result["returncode"] != 0:
        return event, "runner_failed_after_return", index
    return event, alignment, index


def annotate_sequential_logs(code: str, *, is_python: bool = False) -> tuple[str, int]:
    """Annotate sequential `console.log`/`print` lines with `[log #k]` when control flow is straight-line."""
    if not code:
        return code, 0
    log_re = re.compile(r"\bprint\s*\(") if is_python else re.compile(r"\bconsole\.log\s*\(")
    if not log_re.search(code):
        return code, 0
    branch_re = (
        re.compile(r"(?m)^\s*(?:for|while|if|elif|else|try|except|match)\b")
        if is_python
        else re.compile(r"\b(?:for|while|if|else|switch|try|catch)\b|\.forEach\s*\(|\.map\s*\(")
    )
    if branch_re.search(code):
        return code, 0
    prefix = "# " if is_python else "// "
    idx = 0
    out_lines: list[str] = []
    for ln in code.splitlines():
        if log_re.search(ln):
            out_lines.append(f"{ln}  {prefix}[log #{idx}]")
            idx += 1
        else:
            out_lines.append(ln)
    return "\n".join(out_lines), idx
