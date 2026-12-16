"""Pure-program Reverse Behavioral Fact Extractor v2 (0 LLM calls).

Extracts four general, language-agnostic structural fact sets anchored to the
submitted production diff and the developer's validation trajectory:

1. Patch-side decision, default-parameter & early-exit skeleton (plus compact
   diff trimming to avoid duplicating boilerplate hunks in the planner prompt).
2. Diff-added public entries/options coverage audit (round-robin reverse chain
   allocation + explicit listing of diff-added entries with zero trajectory runs).
3. Trajectory reverse consumption chains (diff-anchored, multi-consumer reads
   preserved, state/version transitions retained).
4. Split-observed conditions (JointConditions single-API gaps) AND Cross-feature
   co-occurrence gaps (diff-touched public features tested separately in
   different trajectory snippets, never jointly in any single snippet).
"""

from bisect import bisect_right
from collections import defaultdict
import re

from eviweave.agentic_construct import split_prod_patch_by_file
from eviweave.observation_gaps import HOSTS
from eviweave.observation_search import JointConditions, projection_name
from eviweave.path_selection import Uses, syntax_key

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")
_MEMBER_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]{1,})")
_CLI_FLAG_RE = re.compile(r"['\"](--[a-z][a-z0-9-]{2,})['\"]")
_OPTION_KEY_RE = re.compile(
    r"(?:['\"]([a-zA-Z][a-zA-Z0-9_-]{3,})['\"]\s*:|\b([a-z][a-zA-Z0-9_]{3,})\s*\?:)"
)
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@\s*(.*)$")
_DEF_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:def|function|func|fn|class|interface|type|struct|impl)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_METHOD_RE = re.compile(
    r"^\s*(?:public|private|protected|static|async|readonly|override|\s)*"
    r"([A-Za-z_][A-Za-z0-9_]*)\s*\(([^)]*)\)\s*(?::[^{=]+)?\{"
)
_EARLY_EXIT_RE = re.compile(
    r"\b(?:return|throw|raise|continue|break|panic!)\b|Err\("
)
_BRANCH_RE = re.compile(
    r"^\s*(?:if|elif|else\s+if|switch|case|match|when)\b|\?[^:?]+:"
)
_DEFAULT_PARAM_RE = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*\s*(?:\?:|\s*=\s*[^,)=]+)"
)
_CODE_EXTS = {
    ".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".go", ".rs", ".java", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".rb", ".php", ".cs", ".swift", ".kt",
}
_GENERIC_API_RE = re.compile(
    r"^(?:assert\w*|expect|super|setUp|tearDown|len|str|int|float|bool|list|dict|set|tuple|"
    r"print|repr|isinstance|getattr|setattr|hasattr|range|enumerate|zip|map|filter|"
    r"console\.\w+|JSON\.\w+|Object\.\w+|Array\.\w+|Math\.\w+|Promise\.\w+|Number\.\w+|String\.\w+|"
    r"fmt\.\w+|reflect\.\w+|strings\.\w+|bytes\.\w+|context\.\w+|testing\.\w+|t\.\w+|"
    r"std::\w+)$"
)
_BOILERPLATE_ERR_RE = re.compile(r"^if\s+err\s*!=\s*nil\b")
_BARE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_BOOL_OR_NULL = {"true", "false", "none", "null", "undefined", "nil"}
_TEST_PATH_RE = re.compile(
    r"(?:^|/)(?:__tests__|tests?|spec|specs|testdata|fixtures?)(?:/|$)"
    r"|(?:_test\.go|\.test\.[^/]+|\.spec\.[^/]+|test_[^/]+\.py)$",
    re.IGNORECASE,
)
_STOPWORDS = {
    "the", "and", "for", "with", "from", "this", "that", "true", "false",
    "none", "null", "undefined", "self", "cls", "return", "const", "let",
    "var", "function", "func", "def", "class", "import", "export", "async",
    "await", "if", "else", "elif", "switch", "case", "match", "break",
    "continue", "try", "catch", "except", "finally", "throw", "raise",
    "new", "type", "interface", "struct", "impl", "pub", "mut", "ref",
    "string", "number", "boolean", "object", "any", "void", "error", "err",
    "nil", "len", "cap", "make", "append", "int", "str", "dict", "list",
    "set", "tuple", "bool", "float", "bytes", "args", "kwargs", "value",
    "result", "data", "item", "index", "key", "val", "opts", "options",
    "config", "state", "context", "ctx", "node", "name", "path", "line",
    "text", "code", "msg", "message", "check", "test", "assert", "default",
    "help", "action", "store_true", "required", "dest", "metavar", "type",
    "description", "title", "version", "format", "output", "input", "file",
    "files", "info", "warn", "debug", "logger", "logging", "super", "init",
    "__init__", "new", "get", "set", "has", "add", "remove", "delete",
    "update", "create", "build", "parse", "run", "call", "apply", "start",
    "stop", "open", "close", "read", "write", "load", "save", "dump",
    "next", "prev", "first", "last", "push", "pop", "keys", "values", "items",
}


def _is_bare_var(expr: str) -> bool:
    return bool(_BARE_IDENT_RE.match(expr)) and expr.lower() not in _BOOL_OR_NULL


def _clean_line(text: str, limit: int = 120) -> str:
    s = " ".join(text.strip().split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _is_prod_code_path(path: str) -> bool:
    if _TEST_PATH_RE.search(path):
        return False
    dot = path.rfind(".")
    return dot != -1 and path[dot:].lower() in _CODE_EXTS


def _split_diff_files(patch_text: str) -> list[tuple[str, str]]:
    """Use split_prod_patch_by_file and keep only real production source files."""
    items = split_prod_patch_by_file(patch_text)
    if items:
        return [(p, d) for p, d in items if _is_prod_code_path(p)]
    out = []
    cur_path = None
    buf = []
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            if cur_path and _is_prod_code_path(cur_path):
                out.append((cur_path, "\n".join(buf)))
            parts = line.split()
            cur_path = parts[-1].removeprefix("b/") if len(parts) >= 4 else None
            buf = [line]
        elif cur_path is not None:
            buf.append(line)
    if cur_path and _is_prod_code_path(cur_path):
        out.append((cur_path, "\n".join(buf)))
    return out


def compact_diff_for_planner(submitted_patch: str, *, max_chars: int = 9000) -> str:
    """Trim pure-comment/import boilerplate from production diff when paired with decision skeleton."""
    prod_files = _split_diff_files(submitted_patch)
    if not prod_files:
        return submitted_patch[:max_chars]
    out_files = []
    for rel_path, diff_text in prod_files:
        kept = []
        for line in diff_text.splitlines():
            if line.startswith(("diff --git", "+++", "---", "@@")):
                kept.append(line)
                continue
            if line.startswith("index "):
                continue
            body = line[1:].strip() if line.startswith(("+", "-", " ")) else line.strip()
            if not body:
                continue
            if body.startswith(("//", "#", "/*", "*", '"""', "'''")):
                continue
            if line.startswith(" ") and body.startswith(("import ", "from ", "use ")):
                continue
            kept.append(line)
        if len(kept) > 2:
            out_files.append("\n".join(kept))
    joined = "\n\n".join(out_files)
    if len(joined) > max_chars:
        joined = joined[: max_chars - 24].rsplit("\n", 1)[0] + "\n[...diff compacted...]"
    return joined


def extract_patch_decisions(
    submitted_patch: str, *, issue_text: str = "", max_chars: int = 1900
) -> dict:
    """Extract compact decision/early-exit skeleton AND public diff-added entries/options."""
    prod_files = _split_diff_files(submitted_patch)
    touched_symbols: set[str] = set()
    public_features: list[str] = []  # CLI flags, option keys, exported/issue-named public entries
    seen_pub: set[str] = set()
    issue_tokens = {
        t.lower() for t in _IDENT_RE.findall(issue_text) if t.lower() not in _STOPWORDS
    } | {f.lower() for f in re.findall(r"--[a-z][a-z0-9-]{2,}", issue_text)}
    file_entries: list[str] = []

    def _record_public(token: str, *, force: bool = False):
        tok = token.strip()
        if not tok or tok.startswith("_"):
            return
        low = tok.lower()
        if low in _STOPWORDS or len(tok) < 4:
            return
        if tok.endswith(("Error", "Exception", "Warning")):
            return
        if not force and issue_tokens and low not in issue_tokens:
            return
        if low not in seen_pub:
            seen_pub.add(low)
            public_features.append(tok)

    for rel_path, diff_text in prod_files:
        cur_line = 0
        cur_fn = ""
        entries: list[tuple[int, str]] = []
        seen_lines: set[str] = set()
        raw_lines = diff_text.splitlines()
        for i, line in enumerate(raw_lines):
            m = _HUNK_RE.match(line)
            if m:
                cur_line = int(m.group(1))
                header_ctx = m.group(2).strip()
                if header_ctx:
                    cur_fn = _clean_line(header_ctx, 70)
                    for tok in _IDENT_RE.findall(header_ctx):
                        if tok.lower() not in _STOPWORDS:
                            touched_symbols.add(tok)
                continue
            if line.startswith(("+++", "---", "diff --git", "index ")):
                continue
            is_added = line.startswith("+")
            is_removed = line.startswith("-")
            body = line[1:] if (is_added or is_removed) else line
            stripped = body.strip()
            if not is_removed:
                line_no = cur_line
                cur_line += 1
            else:
                line_no = cur_line

            if not stripped or stripped.startswith(("//", "#", "/*", "*", '"""', "'''")):
                continue

            if is_added or is_removed:
                for tok in _IDENT_RE.findall(stripped):
                    if tok.lower() not in _STOPWORDS:
                        touched_symbols.add(tok)
                for mem in _MEMBER_RE.findall(stripped):
                    if mem.lower() not in _STOPWORDS:
                        touched_symbols.add(mem)

            if is_added:
                for flag in _CLI_FLAG_RE.findall(body):
                    _record_public(flag, force=True)
                for g1, g2 in _OPTION_KEY_RE.findall(body):
                    _record_public(g1 or g2, force=True)
                for tok in _IDENT_RE.findall(stripped):
                    if tok.lower() in issue_tokens:
                        _record_public(tok, force=True)

            dm = _DEF_RE.match(body) or _METHOD_RE.match(body)
            if dm:
                cur_fn = dm.group(1)
                if cur_fn.lower() not in _STOPWORDS:
                    touched_symbols.add(cur_fn)
                if is_added:
                    is_exported = bool(
                        re.match(r"^\s*(?:export\s+|pub(?:\([^)]*\))?\s+)", body)
                    )
                    _record_public(cur_fn, force=is_exported)
                if is_added or _DEFAULT_PARAM_RE.search(body):
                    tag = "sig+default" if _DEFAULT_PARAM_RE.search(body) else "sig"
                    cond_key = f"def|{cur_fn}"
                    item = f"  L{line_no} [{tag}] {_clean_line(body)}"
                    if cond_key not in seen_lines:
                        seen_lines.add(cond_key)
                        entries.append((0 if "default" in tag else 2, item))
                continue

            if not is_added:
                continue

            next_body = (
                raw_lines[i + 1][1:].strip()
                if i + 1 < len(raw_lines) and raw_lines[i + 1].startswith(("+", " "))
                else ""
            )
            is_branch = bool(_BRANCH_RE.search(body))
            has_exit = bool(_EARLY_EXIT_RE.search(body))
            next_exit = is_branch and bool(_EARLY_EXIT_RE.search(next_body))
            if is_branch and (has_exit or next_exit):
                suffix = f" => {_clean_line(next_body, 50)}" if (next_exit and not has_exit) else ""
                ctx_tag = f" in {cur_fn}" if cur_fn else ""
                cond_key = f"{cur_fn}|{_clean_line(body, 95)}"
                item = f"  L{line_no} [early-exit{ctx_tag}] {_clean_line(body, 95)}{suffix}"
                if cond_key not in seen_lines:
                    seen_lines.add(cond_key)
                    prio = 2 if _BOILERPLATE_ERR_RE.match(stripped) else 0
                    entries.append((prio, item))
            elif is_branch:
                ctx_tag = f" in {cur_fn}" if cur_fn else ""
                cond_key = f"{cur_fn}|{_clean_line(body, 105)}"
                item = f"  L{line_no} [branch{ctx_tag}] {_clean_line(body, 105)}"
                if cond_key not in seen_lines:
                    seen_lines.add(cond_key)
                    prio = 3 if _BOILERPLATE_ERR_RE.match(stripped) else 1
                    entries.append((prio, item))
            elif has_exit and ("return " in stripped or "throw " in stripped or "raise " in stripped):
                ctx_tag = f" in {cur_fn}" if cur_fn else ""
                cond_key = f"{cur_fn}|{_clean_line(body, 105)}"
                item = f"  L{line_no} [exit{ctx_tag}] {_clean_line(body, 105)}"
                if cond_key not in seen_lines:
                    seen_lines.add(cond_key)
                    entries.append((3, item))

        if entries:
            entries.sort(key=lambda pair: pair[0])
            top = [text for _, text in entries[:6]]
            file_entries.append(f"- {rel_path}\n" + "\n".join(top))

    rendered = "\n".join(file_entries)
    if len(rendered) > max_chars:
        rendered = rendered[: max_chars - 20].rsplit("\n", 1)[0] + "\n  [...]"
    return {
        "prod_files": [p for p, _ in prod_files],
        "touched_symbols": touched_symbols,
        "added_entries": public_features,
        "text": rendered,
    }


def _line_index(text: str) -> list[int]:
    raw = text.encode("utf-8")
    return [i for i, b in enumerate(raw) if b == 10]


def _line_no(newlines: list[int], byte_pos: int) -> int:
    return bisect_right(newlines, byte_pos) + 1


def _symbol_overlap(text: str, touched: set[str]) -> int:
    if not touched or not text:
        return 0
    tokens = set(_IDENT_RE.findall(text)) | set(_MEMBER_RE.findall(text))
    lower_touched = {t.lower() for t in touched}
    hits = {t.lower() for t in tokens if t.lower() not in _STOPWORDS} & lower_touched
    return len(hits)


def _pair_label_map(uses_dict: dict, pairs: list[dict]) -> dict[str, str]:
    by_text: dict[tuple[str, str], list[str]] = defaultdict(list)
    for pair in pairs or ():
        rank = pair.get("rank")
        for side in ("A", "B"):
            part = pair.get(side)
            if not isinstance(part, dict):
                continue
            path = part.get("path", "")
            text = part.get("text", "")
            if text:
                by_text[(path, text)].append(f"P{rank}.{side}")
    mapping = {}
    for label, use in uses_dict.items():
        aliases = by_text.get((use.get("path", ""), use.get("text", "")))
        if aliases:
            mapping[label] = "/".join(dict.fromkeys(aliases[:2]))
        else:
            path = use.get("path", "")
            short = path.rsplit("/", 1)[-1] if path else label
            mapping[label] = f"{label}({short})"
    return mapping


def _is_exec_use(label: str, use: dict) -> bool:
    return label.startswith("U") and use.get("kind") in HOSTS


def _token_in_text(token: str, text: str) -> bool:
    if token.startswith("--"):
        return token in text
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(token)}(?![A-Za-z0-9_])", text))


def _feature_stem(token: str) -> str:
    return token.lstrip("-").replace("-", "_").lower()


def extract_reverse_trajectory_facts(
    args: tuple,
    obs: dict,
    touched_symbols: set[str],
    added_entries: list[str],
    pairs: list[dict] | None = None,
    *,
    max_chains: int = 8,
    max_splits: int = 6,
    max_cooccur: int = 5,
) -> dict:
    """Extract diff-anchored reverse chains (round-robin), zero-run entries, splits & co-occurrence gaps."""
    index = Uses(*args[:5], obs, syntax_key=syntax_key)
    aliases = _pair_label_map(index.uses, pairs or [])
    newlines = {
        label: _line_index(use["text"]) for label, use in index.uses.items()
    }

    def anchor(at: tuple) -> str:
        label, _ = at
        pos = index.calls[at]["range"][0]
        return f"{aliases.get(label, label)} L{_line_no(newlines[label], pos)}"

    def in_pairs(label: str) -> bool:
        return aliases.get(label, "").startswith("P")

    exec_uses = {
        label: use for label, use in index.uses.items() if _is_exec_use(label, use)
    }

    # --- Improvement 2A: Check which diff-added public entries/flags appear in trajectory exec fragments ---
    entry_frags: dict[str, set[str]] = {}
    for entry in added_entries[:40]:
        matched = {
            label for label, use in exec_uses.items() if _token_in_text(entry, use.get("text", ""))
        }
        entry_frags[entry] = matched

    # Flag diff-added public entries/flags with ZERO or RARE (<=2) trajectory execution
    unexercised_entries = [
        f"{e} (0 runs)"
        for e in added_entries[:35]
        if not entry_frags.get(e)
        and (e.startswith("--") or "_" in e or any(c.isupper() for c in e[1:]))
    ][:5]
    rare_entries = [
        f"{e} ({len(entry_frags[e])} runs)"
        for e in added_entries[:35]
        if 1 <= len(entry_frags.get(e, ())) <= 2
        and (e.startswith("--") or "_" in e or any(c.isupper() for c in e[1:]))
    ][:5]
    sparse_entries = (unexercised_entries + rare_entries)[:8]

    # --- Improvement 2B: Reverse consumption chains with diff-entry round-robin + multi-consumer reads ---
    grouped_chains: dict[tuple, dict] = {}
    for path in index.routes:
        end = path.calls[-1]
        label = end[0]
        chain_apis = tuple(index.calls[c]["api"] for c in path.calls)
        if all(_GENERIC_API_RE.match(api) for api in chain_apis):
            continue
        read_owner = path.read_owner or label
        read_txt = _clean_line(index.text(read_owner, path.read), 70)
        has_state = "state" in path.kinds or bool(index.events[end]["versions"])
        key = (label, end, chain_apis)
        slot = grouped_chains.get(key)
        if slot is None:
            non_generic = sum(1 for api in chain_apis if not _GENERIC_API_RE.match(api))
            chain_str = " -> ".join(chain_apis)
            overlap = sum(
                _symbol_overlap(api, touched_symbols)
                for api in chain_apis
                if not _GENERIC_API_RE.match(api)
            )
            overlap += _symbol_overlap(read_txt, touched_symbols)
            matched_added = [
                e for e in added_entries[:30]
                if entry_frags.get(e) and (
                    _token_in_text(e, chain_str) or _token_in_text(e, read_txt)
                )
            ]
            state_notes = []
            for c in path.calls:
                ev = index.events[c]
                for prior_idx in ev["versions"].values():
                    prior_api = index.calls[(c[0], prior_idx)]["api"]
                    if not _GENERIC_API_RE.match(prior_api):
                        state_notes.append(f"after {prior_api}")
                for st_idx in ev["state"]:
                    st_api = index.calls[(c[0], st_idx)]["api"]
                    if not _GENERIC_API_RE.match(st_api):
                        state_notes.append(f"state {st_api}")
            slot = {
                "anchor": anchor(end),
                "label": label,
                "in_pairs": in_pairs(label),
                "chain": chain_str,
                "chain_len": len(chain_apis),
                "non_generic": non_generic,
                "reads": [],
                "has_state": has_state,
                "state_notes": list(dict.fromkeys(state_notes))[:3],
                "overlap": overlap,
                "matched_added": matched_added,
            }
            grouped_chains[key] = slot
        if read_txt and read_txt not in slot["reads"]:
            slot["reads"].append(read_txt)

    best_by_sig: dict[tuple, tuple] = {}
    for item in grouped_chains.values():
        sig = (item["chain"], tuple(sorted(item["reads"][:3])))
        score = (
            bool(item["matched_added"]),
            item["overlap"] > 0,
            item["in_pairs"],
            item["non_generic"] >= 2,
            len(item["reads"]) > 1,
            item["has_state"],
            item["overlap"],
            min(item["chain_len"], 4),
        )
        prev = best_by_sig.get(sig)
        if prev is None or score > prev[0]:
            best_by_sig[sig] = (score, item)

    ranked_chains = [
        item
        for _, item in sorted(best_by_sig.values(), key=lambda x: x[0], reverse=True)
    ]

    # Round-robin: first pick 1 best chain per distinct diff-added entry before general fill
    chosen_chains = []
    chosen_sigs: set[tuple] = set()
    covered_added: set[str] = set()
    seen_consumer_counts: dict[str, int] = defaultdict(int)

    def _add_chain(item: dict) -> bool:
        sig = (item["chain"], tuple(sorted(item["reads"][:3])))
        if sig in chosen_sigs:
            return False
        consumer = item["chain"].rsplit(" -> ", 1)[-1]
        if seen_consumer_counts[consumer] >= 2:
            return False
        chosen_sigs.add(sig)
        seen_consumer_counts[consumer] += 1
        chosen_chains.append(item)
        return True

    for item in ranked_chains:
        unseen_entries = [e for e in item["matched_added"] if e not in covered_added]
        if unseen_entries and _add_chain(item):
            covered_added.update(unseen_entries)
            if len(chosen_chains) >= max_chains:
                break
    for item in ranked_chains:
        if len(chosen_chains) >= max_chains:
            break
        _add_chain(item)

    chain_lines = []
    for item in chosen_chains:
        reads_str = " | ".join(item["reads"][:3])
        state_str = (
            f" | state: {', '.join(item['state_notes'])}"
            if item["state_notes"]
            else ""
        )
        chain_lines.append(
            f"- [{item['anchor']}] {item['chain']} => reads: {reads_str}{state_str}"
        )

    # --- JointConditions: single-API split-observed conditions ---
    reads_by_call: dict[tuple, set[str]] = defaultdict(set)
    for path in index.routes:
        end = path.calls[-1]
        owner = path.read_owner or end[0]
        rname = projection_name(index.text(owner, path.read))
        if rname:
            reads_by_call[path.calls[0]].add(_clean_line(rname, 45))
            reads_by_call[end].add(_clean_line(rname, 45))

    split_candidates = []
    covered_summary = []
    for api, calls in index.by_api.items():
        if _GENERIC_API_RE.match(api):
            continue
        live_calls = [c for c in calls if c in index.reverse.paths]
        if len({c[0] for c in live_calls}) < 2:
            continue
        api_overlap = _symbol_overlap(api, touched_symbols)
        slot_names = sorted(
            {
                arg["slot"]
                for c in live_calls
                for arg in index.calls[c]["inputs"]
                if arg["slot"].startswith("arg")
            }
        )
        for slot in slot_names:
            joint = JointConditions(index)
            entries = []
            for c in live_calls:
                arg = next(
                    (a for a in index.calls[c]["inputs"] if a["slot"] == slot),
                    None,
                )
                if arg is None:
                    continue
                val = _clean_line(index.text(c[0], arg["range"]), 55)
                fixed = index.reverse.held(c, slot)
                reads = frozenset(sorted(reads_by_call.get(c, ()))[:3])
                joint.observe(c, fixed, val, (c, val, reads), fields=reads)
                entries.append((c, fixed, val, reads))

            if len({e[2] for e in entries}) < 2:
                continue

            if api_overlap > 0 or any(in_pairs(e[0][0]) for e in entries):
                covered_pairs = sorted(
                    {f"{e[2]} -> {next(iter(e[3]), 'return')}" for e in entries if e[3]}
                )[:3]
                if covered_pairs:
                    covered_summary.append(
                        (
                            (api_overlap > 0, any(in_pairs(e[0][0]) for e in entries), api_overlap),
                            f"- {api} ({slot}): already observed [{'; '.join(covered_pairs)}]",
                        )
                    )

            by_val: dict[str, tuple] = {}
            for c, fixed, val, reads in entries:
                if val not in by_val or in_pairs(c[0]):
                    by_val[val] = (c, fixed, val, reads)
            rep_entries = list(by_val.values())
            for host_c, host_fixed, host_val, host_reads in rep_entries:
                if not host_reads:
                    continue
                for donor_c, _, donor_val, donor_reads in rep_entries:
                    if donor_c[0] == host_c[0] or donor_val == host_val:
                        continue
                    if _is_bare_var(host_val) and _is_bare_var(donor_val) and host_reads == donor_reads:
                        continue
                    if not joint.covers(host_fixed, donor_val, host_reads):
                        score = (
                            api_overlap > 0,
                            in_pairs(host_c[0]) and in_pairs(donor_c[0]),
                            in_pairs(host_c[0]) or in_pairs(donor_c[0]),
                            host_reads != donor_reads,
                            api_overlap,
                        )
                        host_r = ", ".join(sorted(host_reads)[:2])
                        donor_r = ", ".join(sorted(donor_reads)[:2]) or "return"
                        line = (
                            f"- {api} ({slot}): [{anchor(host_c)}] observed {host_val} => {host_r}; "
                            f"[{anchor(donor_c)}] observed {donor_val} => {donor_r} "
                            f"(NOT jointly observed under [{anchor(host_c)}]'s setup/read)"
                        )
                        split_candidates.append((score, (api, slot), line))
                        break

    split_candidates.sort(key=lambda x: x[0], reverse=True)
    split_lines = []
    seen_api_slot = set()
    for _, key, line in split_candidates:
        if key in seen_api_slot:
            continue
        seen_api_slot.add(key)
        split_lines.append(line)
        if len(split_lines) >= max_splits:
            break

    covered_summary.sort(key=lambda x: x[0], reverse=True)
    covered_lines = list(dict.fromkeys(line for _, line in covered_summary))[:5]

    # --- Improvement 3: Cross-Feature Co-Occurrence Gap Matrix over Diff-Touched Public Surface ---
    # Collect diff-touched public features (CLI flags, option keys, issue-named/public symbols)
    # that actually appear in >=1 executable U# snippet, then find pairs with EMPTY intersection.
    feature_pool: list[tuple[str, bool]] = []
    seen_stems: set[str] = set()
    for tok in added_entries[:40]:
        stem = _feature_stem(tok)
        if stem not in seen_stems and entry_frags.get(tok):
            seen_stems.add(stem)
            feature_pool.append((tok, True))
    extra_feats = []
    for tok in touched_symbols:
        if len(tok) < 5 or tok.startswith("_") or tok.endswith(("Error", "Exception", "Warning")):
            continue
        if not ("_" in tok or any(c.isupper() for c in tok[1:])):
            continue
        stem = _feature_stem(tok)
        if stem in seen_stems or stem in _STOPWORDS:
            continue
        matched = {
            label
            for label, use in exec_uses.items()
            if _token_in_text(tok, use.get("text", ""))
            and not re.search(rf"\bimport\s+{re.escape(tok)}\b", use.get("text", ""))
        }
        if 1 <= len(matched) <= max(1, int(len(exec_uses) * 0.55)):
            in_p = sum(1 for u in matched if in_pairs(u))
            extra_feats.append(((in_p > 0, in_p, len(matched)), tok, stem, matched))
    extra_feats.sort(key=lambda x: x[0], reverse=True)
    for _, tok, stem, matched in extra_feats:
        if stem in seen_stems:
            continue
        seen_stems.add(stem)
        entry_frags[tok] = matched
        feature_pool.append((tok, False))
        if len(feature_pool) >= 28:
            break

    cooccur_candidates = []
    for i, (f1, add1) in enumerate(feature_pool):
        s1 = entry_frags[f1]
        for f2, add2 in feature_pool[i + 1 :]:
            s2 = entry_frags[f2]
            if s1 & s2:
                continue  # Already jointly exercised in at least one trajectory snippet!
            # Avoid near-substring aliases (e.g., flatten and flatten_rename)
            st1, st2 = _feature_stem(f1), _feature_stem(f2)
            if st1 in st2 or st2 in st1:
                continue
            p1 = [aliases[u] for u in sorted(s1) if in_pairs(u)]
            p2 = [aliases[u] for u in sorted(s2) if in_pairs(u)]
            rep1 = (p1[0] if p1 else aliases[next(iter(sorted(s1)))])
            rep2 = (p2[0] if p2 else aliases[next(iter(sorted(s2)))])
            score = (
                bool(p1) and bool(p2),
                add1 and add2,
                add1 or add2,
                (f1.startswith("--") or "_" in f1 or any(c.isupper() for c in f1[1:]))
                and (f2.startswith("--") or "_" in f2 or any(c.isupper() for c in f2[1:])),
                -min(len(s1), len(s2)),
            )
            cooccur_candidates.append(
                (
                    score,
                    f1,
                    f2,
                    f"- `{f1}` (in {rep1}) × `{f2}` (in {rep2}): each tested in trajectory, NEVER jointly exercised in the same snippet",
                )
            )

    cooccur_candidates.sort(key=lambda x: x[0], reverse=True)
    cooccur_lines = []
    used_counts: dict[str, int] = defaultdict(int)
    for _, f1, f2, line in cooccur_candidates:
        if used_counts[f1] >= 2 or used_counts[f2] >= 2:
            continue
        used_counts[f1] += 1
        used_counts[f2] += 1
        cooccur_lines.append(line)
        if len(cooccur_lines) >= max_cooccur:
            break

    return {
        "n_uses": len(index.uses),
        "n_calls": len(index.calls),
        "n_routes": len(index.routes),
        "unexercised": sparse_entries,
        "chains": chain_lines,
        "splits": split_lines,
        "cooccur": cooccur_lines,
        "covered": covered_lines,
    }


def build_reverse_facts_packet(
    submitted_patch: str,
    catalog_args: tuple,
    obs: dict,
    pairs: list[dict] | None = None,
    *,
    issue_text: str = "",
    max_chains: int = 7,
    max_splits: int = 5,
    max_cooccur: int = 5,
) -> dict:
    """Build the complete Reverse Behavioral Facts v2 packet (0 LLM calls)."""
    effective_issue = issue_text or (catalog_args[4] if len(catalog_args) > 4 else "")
    patch_info = extract_patch_decisions(
        submitted_patch, issue_text=effective_issue, max_chars=1700
    )
    traj_info = extract_reverse_trajectory_facts(
        catalog_args,
        obs,
        patch_info["touched_symbols"],
        patch_info["added_entries"],
        pairs=pairs,
        max_chains=max_chains,
        max_splits=max_splits,
        max_cooccur=max_cooccur,
    )
    sections = []
    if patch_info["text"]:
        sections.append(
            "PATCH-SIDE DECISIONS, DEFAULTS & EARLY EXITS (static diff analysis)\n"
            + patch_info["text"]
        )
    if traj_info["unexercised"]:
        sections.append(
            "DIFF-ADDED PUBLIC ENTRIES/FLAGS WITH ZERO OR RARE TRAJECTORY RUNS (blind spots)\n- "
            + ", ".join(traj_info["unexercised"])
        )
    if traj_info["cooccur"]:
        sections.append(
            "CROSS-FEATURE CO-OCCURRENCE GAPS (diff-touched public features tested separately, NEVER together)\n"
            + "\n".join(traj_info["cooccur"])
        )
    if traj_info["chains"]:
        sections.append(
            "TRAJECTORY REVERSE CONSUMPTION CHAINS (diff-anchored round-robin, multi-consumer reads preserved)\n"
            + "\n".join(traj_info["chains"])
        )
    if traj_info["splits"]:
        sections.append(
            "SPLIT-OBSERVED CONDITIONS (verified NOT jointly observed in any single trajectory snippet)\n"
            + "\n".join(traj_info["splits"])
        )
    if traj_info["covered"]:
        sections.append(
            "ALREADY JOINTLY OBSERVED IN TRAJECTORY (avoid redundant re-testing unless changing setup/read)\n"
            + "\n".join(traj_info["covered"])
        )
    return {
        "patch_files": patch_info["prod_files"],
        "n_touched_symbols": len(patch_info["touched_symbols"]),
        "n_uses": traj_info["n_uses"],
        "n_routes": traj_info["n_routes"],
        "n_unexercised": len(traj_info["unexercised"]),
        "n_cooccur": len(traj_info["cooccur"]),
        "n_chains": len(traj_info["chains"]),
        "n_splits": len(traj_info["splits"]),
        "text": "\n\n".join(sections),
    }
