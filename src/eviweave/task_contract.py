"""Exact public operation mentions and qualified patch declaration receipts.

This is a retrieval boundary, not an API resolver. A prose word such as
``string`` cannot identify a declaration named ``String``. An unqualified
mention may have multiple declaration candidates; those remain separate.
Issue ranges are character offsets; patch lines are one-based.
Patch declarations are line-local lexical candidates. A diff alone does not
provide complete string/comment scope; these receipts do not prove that the
repository parser resolves a name to a declaration.
"""

from pathlib import PurePosixPath
import re

from .anchors import test_path


IDENTIFIER = r"[A-Za-z_$][A-Za-z_0-9$]*"
QUALIFIED = rf"{IDENTIFIER}(?:(?:\.|::){IDENTIFIER})*"
MENTION = re.compile(QUALIFIED)
GO_FUNCTION = re.compile(
    rf"^\s*func\s+(?:\((?P<receiver>[^)]*)\)\s*)?"
    rf"(?P<name>{IDENTIFIER})(?:\[[^]]*\])?\s*\("
)
FUNCTION = re.compile(
    rf"^\s*(?:(?:export|default|async|pub(?:\([^)]*\))|unsafe|const)\s+)*"
    rf"(?:def|function\s*\*?|fn)\s+(?P<name>{IDENTIFIER})\s*(?:<[^>]*>)?\s*\("
)
JS_PROPERTY_FUNCTION = re.compile(
    rf"^\s*(?P<name>{IDENTIFIER})\s*:\s*(?:async\s+)?function\s*\*?"
    rf"(?:\s+{IDENTIFIER})?\s*\("
)
NON_CALLS = {"func", "function", "def", "fn", "if", "while", "for", "switch"}


def _patch_declarations(patch):
    path, declarations = None, []
    for number, line in enumerate(patch.splitlines(), 1):
        if line.startswith("+++ "):
            path = line[4:].split("\t", 1)[0]
            if path.startswith("b/"):
                path = path[2:]
            continue
        if path is None or path == "/dev/null" or test_path(path):
            continue
        if line.startswith("@@"):
            closing = line.find("@@", 2)
            if closing == -1:
                continue
            declaration, basis = line[closing + 2:].strip(), "hunk_context"
        elif line.startswith(("+", "-")) and not line.startswith("---"):
            declaration = line[1:]
            basis = "added" if line[0] == "+" else "removed"
        else:
            continue
        suffix = PurePosixPath(path).suffix
        syntax = 'function'
        match = (GO_FUNCTION if suffix == ".go" else FUNCTION).match(declaration)
        if match is None and suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs"}:
            match = JS_PROPERTY_FUNCTION.match(declaration)
            syntax = 'js_property_function'
        if match is None:
            continue
        receiver = match.groupdict().get("receiver")
        owner = None
        if receiver is not None:
            receiver_type = receiver.split()[-1]
            owner_match = re.fullmatch(rf"\*?({IDENTIFIER})(?:\[[^]]*\])?", receiver_type)
            if owner_match is not None:
                owner = owner_match[1]
        declarations.append({"name": match["name"], "path": path,
                             "syntax": syntax,
                             "receiver": receiver, "owner": owner,
                             "basis": basis, "patch_line": number,
                             "declaration": declaration})
    return declarations


def public_contract(issue, patch):
    """Read direct operation mentions without stemming or casing conversion.

    A call spelling and an isolated code identifier are explicit mentions.
    Bare identifiers qualify when exactly named by a callable declaration and
    written as a qualified name, a mixed-case identifier, or a method-list
    heading. Plain words remain unconfirmed: ``Add`` at the start of a sentence
    does not establish a call to a function named ``Add``. Qualified mentions
    constrain known receiver owners.
    A patch hunk header records context, not proof the declaration was edited.
    Removed declarations remain receipts but cannot establish a bare mention.

    The result retains unresolved explicit spellings. Consumers must not use
    the convenience ``operation_names`` as cross-language alias resolution.
    """
    declarations = _patch_declarations(patch)
    active = {}
    for index, declaration in enumerate(declarations):
        if declaration["basis"] != "removed":
            active.setdefault(declaration["name"], []).append(index)
    explicit = {}
    for match in re.finditer(rf"(?P<name>{QUALIFIED})\(", issue):
        if match["name"] not in NON_CALLS:
            explicit[match.span("name")] = "call_spelling"
    for match in re.finditer(r"`+([^`]+)`+", issue):
        text = match[1].strip()
        if re.fullmatch(QUALIFIED, text):
            start = match.start(1) + len(match[1]) - len(match[1].lstrip())
            explicit.setdefault((start, start + len(text)), "code_identifier")
    for match in re.finditer(rf"(?P<name>{QUALIFIED})\s+func\s*\(", issue):
        explicit[match.span("name")] = "callback_spelling"
    for match in re.finditer(rf"(?P<name>{QUALIFIED})\s+constructor\b", issue):
        explicit[match.span('name')] = 'constructor_spelling'

    list_mentions = set()
    for line in re.finditer(rf"(?m)^\s*(?:[-*]\s+)?(?P<names>{QUALIFIED}(?:\s*/\s*{QUALIFIED})*)\s+[-–:]", issue):
        list_mentions.update((line.start("names") + item.start(), line.start("names") + item.end())
                             for item in MENTION.finditer(line["names"]))

    operations, unconfirmed = [], []
    for match in MENTION.finditer(issue):
        spelling = match[0]
        parts = re.split(r"\.|::", spelling)
        name, qualifier = parts[-1], ".".join(parts[:-1]) or None
        candidates = [index for index in active.get(name, ())
                      if qualifier is None or declarations[index]["owner"] is None
                      or qualifier.split(".")[-1] == declarations[index]["owner"]]
        basis = explicit.get(match.span())
        if basis is None and candidates and (qualifier is not None
                or re.search(r"[a-z0-9][A-Z]", name) or match.span() in list_mentions):
            basis = "exact_declaration_mention"
        if basis is None:
            if candidates:
                unconfirmed.append({"spelling": spelling, "issue_range": list(match.span()),
                                    "declaration_candidates": candidates,
                                    "reason": "bare_word_without_identifier_syntax"})
            continue
        operations.append({"name": name, "spelling": spelling,
                           "qualifier": qualifier, "basis": basis,
                           "issue_range": list(match.span()),
                           "declaration_candidates": candidates,
                           "resolution": "unresolved" if not candidates else "candidate_declarations"})
    return {"operations": operations,
            "operation_names": sorted({row["name"] for row in operations}),
            "unconfirmed_mentions": unconfirmed,
            "patch_declarations": declarations}
