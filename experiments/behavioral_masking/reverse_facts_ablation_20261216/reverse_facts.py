"""Pure-program Reverse Behavioral Fact Extractor (0 LLM calls).

Extracts two complementary, language-agnostic structural fact sets anchored to
the submitted production diff and the developer's validation trajectory:

1. Patch-side decision & early-exit skeleton (modified functions/defaults,
   early returns/throws/guards, and conditional branches in production files).
2. Trajectory reverse consumption & joint-coverage facts (diff-anchored
   producer->consumer chains with multi-consumer reads preserved, state/version
   transitions, and JointConditions already-covered vs split-observed gaps).

Designed to supplement (never hide or replace) intact trajectory snippets.
"""

from bisect import bisect_right
from collections import defaultdict
import re

from eviweave.agentic_construct import split_prod_patch_by_file
from eviweave.observation_search import JointConditions, projection_name
from eviweave.path_selection import Uses, syntax_key

_IDENT_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]{2,}\b")
_MEMBER_RE = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]{1,})")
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


def _is_bare_var(expr: str) -> bool:
    return bool(_BARE_IDENT_RE.match(expr)) and expr.lower() not in _BOOL_OR_NULL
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
    "text", "code", "msg", "message", "check", "test", "assert",
}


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


def extract_patch_decisions(submitted_patch: str, *, max_chars: int = 2400) -> dict:
    """Extract compact decision, default-parameter, and early-exit skeleton from prod diff."""
    prod_files = _split_diff_files(submitted_patch)
    touched_symbols: set[str] = set()
    file_entries: list[str] = []

    for rel_path, diff_text in prod_files:
        cur_line = 0
        cur_fn = ""
        entries: list[tuple[int, str]] = []  # (priority, formatted_line)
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

            # Track enclosing def/method signature
            dm = _DEF_RE.match(body) or _METHOD_RE.match(body)
            if dm:
                cur_fn = dm.group(1)
                if cur_fn.lower() not in _STOPWORDS:
                    touched_symbols.add(cur_fn)
                if is_added or _DEFAULT_PARAM_RE.search(body):
                    tag = "sig+default" if _DEFAULT_PARAM_RE.search(body) else "sig"
                    item = f"  L{line_no} [{tag}] {_clean_line(body)}"
                    if item not in seen_lines:
                        seen_lines.add(item)
                        entries.append((0 if "default" in tag else 2, item))
                continue

            if not is_added:
                continue

            # Check for early-exit guard (same line or next added line inside if-body)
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
    """Map Uses U# labels to human-readable P#.A/B aliases when present in ranked pairs."""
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


def extract_reverse_trajectory_facts(
    args: tuple,
    obs: dict,
    touched_symbols: set[str],
    pairs: list[dict] | None = None,
    *,
    max_chains: int = 12,
    max_splits: int = 10,
) -> dict:
    """Extract diff-anchored reverse consumption chains and JointConditions split-observed gaps."""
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

    # 1) Reverse consumption chains with multi-consumer read aggregation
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
            overlap = sum(
                _symbol_overlap(api, touched_symbols)
                for api in chain_apis
                if not _GENERIC_API_RE.match(api)
            )
            overlap += _symbol_overlap(read_txt, touched_symbols)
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
                "chain": " -> ".join(chain_apis),
                "chain_len": len(chain_apis),
                "non_generic": non_generic,
                "reads": [],
                "has_state": has_state,
                "state_notes": list(dict.fromkeys(state_notes))[:3],
                "overlap": overlap,
            }
            grouped_chains[key] = slot
        if read_txt and read_txt not in slot["reads"]:
            slot["reads"].append(read_txt)

    # Deduplicate by (chain, sorted_reads) keeping highest-priority anchor
    best_by_sig: dict[tuple, dict] = {}
    for item in grouped_chains.values():
        sig = (item["chain"], tuple(sorted(item["reads"][:3])))
        score = (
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
    chain_lines = []
    seen_consumer_counts: dict[str, int] = defaultdict(int)
    for item in ranked_chains:
        consumer = item["chain"].rsplit(" -> ", 1)[-1]
        if seen_consumer_counts[consumer] >= 3:
            continue
        seen_consumer_counts[consumer] += 1
        reads_str = " | ".join(item["reads"][:3])
        state_str = (
            f" | state: {', '.join(item['state_notes'])}"
            if item["state_notes"]
            else ""
        )
        chain_lines.append(
            f"- [{item['anchor']}] {item['chain']} => reads: {reads_str}{state_str}"
        )
        if len(chain_lines) >= max_chains:
            break

    # 2) JointConditions: already-jointly-observed vs split-observed gaps per API & slot
    # Group observed terminal reads per call site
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
        distinct_uses = {c[0] for c in live_calls}
        if len(distinct_uses) < 2:
            continue
        api_overlap = _symbol_overlap(api, touched_symbols)
        # Inspect each input slot that actually varies across fragments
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

            distinct_vals = {e[2] for e in entries}
            if len(distinct_vals) < 2:
                continue

            # Record already jointly observed combinations for this API/slot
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

            # Find split-observed gaps via JointConditions.covers()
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
                        # Highlight only when fixed context or reads actually differ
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

    # Pick top distinct (api, slot) split-observed gaps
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
    covered_lines = list(dict.fromkeys(line for _, line in covered_summary))[:6]

    return {
        "n_uses": len(index.uses),
        "n_calls": len(index.calls),
        "n_routes": len(index.routes),
        "chains": chain_lines,
        "splits": split_lines,
        "covered": covered_lines,
    }


def build_reverse_facts_packet(
    submitted_patch: str,
    catalog_args: tuple,
    obs: dict,
    pairs: list[dict] | None = None,
    *,
    max_chains: int = 8,
    max_splits: int = 6,
) -> dict:
    """Build the complete Reverse Behavioral Facts packet (0 LLM calls)."""
    patch_info = extract_patch_decisions(submitted_patch, max_chars=2000)
    traj_info = extract_reverse_trajectory_facts(
        catalog_args,
        obs,
        patch_info["touched_symbols"],
        pairs=pairs,
        max_chains=max_chains,
        max_splits=max_splits,
    )
    sections = []
    if patch_info["text"]:
        sections.append(
            "PATCH-SIDE DECISIONS, DEFAULTS & EARLY EXITS (static diff analysis)\n"
            + patch_info["text"]
        )
    if traj_info["chains"]:
        sections.append(
            "TRAJECTORY REVERSE CONSUMPTION CHAINS (diff-anchored, multi-consumer reads preserved)\n"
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
        "n_chains": len(traj_info["chains"]),
        "n_splits": len(traj_info["splits"]),
        "text": "\n\n".join(sections),
    }
