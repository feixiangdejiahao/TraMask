"""Select validation programs with an observable change to one operand relation."""

import ast
import re
from collections import defaultdict
from itertools import combinations

from .program_relations import embedded_syntax


def _used_names(node):
    return {
        n.id
        for n in ast.walk(node)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
    }


def traced_batches(text):
    """A repeated, mixed input is sent to a wrapped callback. Its inputs and output are read."""
    tree = ast.parse(text)
    callbacks = {}
    bindings = {}
    observed = set()
    calls = []
    for stmt in tree.body:
        if isinstance(stmt, ast.FunctionDef):
            params = {arg.arg for arg in stmt.args.args}
            logs = set()
            for expr in stmt.body:
                if not isinstance(expr, ast.Expr) or not isinstance(
                    expr.value, ast.Call
                ):
                    continue
                call = expr.value
                if (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr == "append"
                    and isinstance(call.func.value, ast.Name)
                    and len(call.args) == 1
                    and isinstance(call.args[0], ast.Name)
                    and call.args[0].id in params
                ):
                    logs.add(call.func.value.id)
            if logs and any(
                isinstance(n, ast.Return) and n.value and params & _used_names(n.value)
                for n in stmt.body
            ):
                callbacks[stmt.name] = (logs, stmt)
        if (
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and isinstance(stmt.targets[0], ast.Name)
        ):
            name = stmt.targets[0].id
            if isinstance(stmt.value, ast.Call):
                value = stmt.value
                if isinstance(value.func, ast.Attribute) and isinstance(
                    value.func.value, ast.Name
                ):
                    receiver = value.func.value.id
                    for arg in value.args:
                        if not isinstance(arg, (ast.List, ast.Tuple)) or not all(
                            isinstance(e, ast.Constant) for e in arg.elts
                        ):
                            continue
                        values = [e.value for e in arg.elts]
                        if 1 < len(set(values)) < len(values) and receiver in bindings:
                            calls.append(
                                (
                                    stmt.lineno,
                                    name,
                                    bindings[receiver],
                                    ast.unparse(value),
                                    values,
                                )
                            )
                bindings[name] = _used_names(value) & callbacks.keys()
        if isinstance(stmt, ast.Assert) or (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Name)
            and stmt.value.func.id == "print"
        ):
            observed.update((n, stmt.lineno) for n in _used_names(stmt))
    for line, result, suppliers, operation, values in calls:
        later = {name for name, pos in observed if pos > line}
        if result not in later:
            continue
        for fn in suppliers:
            logs, definition = callbacks[fn]
            if not logs & later:
                continue
            # Strip one standalone callback call. Matching full trees constrain every other
            # operation, return, argument, import and observer in the two programs.
            full = ast.dump(tree)
            for i, stmt in enumerate(definition.body):
                if not isinstance(stmt, ast.Expr) or not isinstance(
                    stmt.value, ast.Call
                ):
                    continue
                if _used_names(stmt) & logs:
                    continue
                definition.body.pop(i)
                stripped = ast.dump(tree)
                definition.body.insert(i, stmt)
                yield full, stripped, ast.unparse(stmt), operation, values
            yield full, None, None, operation, values


def _object_fields(words):
    """Read the names of first-level fields in a balanced object literal or pattern."""
    fields = {}
    depth, start = 0, 0
    for i, token in enumerate([*words, ","]):
        if token == "," and depth == 0:
            part = words[start:i]
            if part and re.fullmatch(r"[a-zA-Z_]\w*", part[0]):
                fields[part[0]] = part[1:]
            start = i + 1
        depth += (token in {"(", "{", "["}) - (token in {")", "}", "]"})
    return fields


def guest_objects(text):
    """Find returned structured parameters and assignment defaults flowing into a result variable."""
    parsed = embedded_syntax(text)
    if parsed["issues"]:
        return [], parsed["issues"]
    words = [tok[0] for tok in parsed["tokens"]]
    close = parsed["matching"]
    rows = []
    for i, token in enumerate(words):
        if token != "{":
            continue
        j = close[i]
        fields = _object_fields(words[i + 1 : j])
        if (
            i >= 4
            and words[i - 3] in {"=", ":="}
            and words[i - 2] in {"func", "function"}
            and words[i - 1] == "("
            and words[j + 1 : j + 3] == [")", "{"]
        ):
            name = words[i - 4]
            end = close[j + 2]
            body = words[j + 3 : end]
            if "return" not in body:
                continue
            for k in range(end + 3, len(words) - 2):
                if words[k - 1] not in {"=", ":="} or words[k : k + 3] != [
                    name,
                    "(",
                    "{",
                ]:
                    continue
                actual = _object_fields(words[k + 3 : close[k + 2]])
                sink = words[k - 2]
                for key in fields.keys() & actual.keys():
                    formal = fields[key]
                    bound = formal[1] if len(formal) > 1 and formal[0] == ":" else key
                    if bound in body[body.index("return") + 1 :]:
                        rows.append(("parameter", key, actual[key], sink))
        if words[j + 1 : j + 3] in ([":=", "{"], ["=", "{"]):
            supplied = _object_fields(words[j + 3 : close[j + 2]])
            rest = words[close[j + 2] + 1 :]
            for key, expr in fields.items():
                if "=" not in expr:
                    continue
                bound = expr[1] if expr[0] == ":" else key
                for k in range(2, len(rest)):
                    if rest[k - 1 : k + 1] == ["=", bound]:
                        rows.append(
                            (
                                "present" if key in supplied else "absent",
                                key,
                                expr,
                                rest[k - 2],
                            )
                        )
    return rows, []


GUEST_FORMAL = re.compile(r"\b(?:func|function)\s*\(\s*\{")


def has_guest_parameters(agents):
    return any(
        p["path"].endswith(".go") and GUEST_FORMAL.search(p["text"]) for p in agents
    )


def _guest_hosts(program):
    hosts = defaultdict(list)
    errors = []
    for edge in program.get("helper_dependencies", []):
        if edge["reference"]["source"] != program["source"] or "invocation" not in edge:
            continue
        args = edge["arguments"]
        if not args or len(args[-1]["actuals"]) != 1:
            continue
        decl = edge["declaration"]
        for i, argument in enumerate(args[:-1]):
            if len(argument["actuals"]) != 1:
                continue
            literal = argument["actuals"][0]["text"]
            if not (
                literal.startswith("`")
                and literal.endswith("`")
                and "{" in literal
                and "=" in literal
            ):
                continue
            value = literal[1:-1]
            entries, failed = guest_objects(value)
            errors.extend(failed)
            host = (
                decl["source"],
                tuple(decl["range"]),
                edge["reference"]["text"],
                i,
                len(args),
            )
            for role, key, operand, sink in entries:
                hosts[host, key, sink].append(
                    (role, tuple(operand), value, args[-1]["actuals"][0]["text"])
                )
    return hosts, errors


def operand_offers(agents, repository=()):
    """Find traced callback edits and input contrasts at the same bound helper.

    Historical drivers also pass a repository iterator. Both remaining relations
    use the recovered agent programs and their own source attachments.
    """
    variants, records = {}, []
    guests = defaultdict(list)
    issues = []
    inspect_guests = has_guest_parameters(agents)
    for p in agents:
        text = p["text"]
        if p["path"].endswith(".py") and ".append(" in text and "return " in text:
            try:
                entries = list(traced_batches(text))
            except SyntaxError as exc:
                issues.append([p["id"], exc.msg])
                continue
            for key, short, delta, op, values in entries:
                if short is None:
                    variants.setdefault(key, []).append(p)
                else:
                    records.append((short, p, delta, op, values))
        if not p["path"].endswith(".go"):
            continue
        if inspect_guests and "`" in text and "{" in text and "=" in text:
            hosts, failed = _guest_hosts(p)
            issues.extend([p["id"], reason] for reason in failed)
            for port, rows in hosts.items():
                guests[port].append((p, rows))

    choices = defaultdict(list)

    def offer(kind, a, b, evidence):
        if a["id"] == b["id"]:
            return
        cost = sum(
            len(p["text"].encode())
            + sum(hi - lo + 1 for part in p["parts"] for lo, hi in part["ranges"])
            - len(p["parts"])
            for p in (a, b)
        )
        choices[kind].append((cost, a["id"], b["id"], evidence))

    for short, slower, delta, op, values in records:
        for smaller in variants.get(short, []):
            offer(
                "callback_contrast",
                smaller,
                slower,
                {"added_call": delta, "operation": op, "ordered_input": values},
            )
    for (port, key, sink), programs in guests.items():
        for a, formal in programs:
            params = [entry for entry in formal if entry[0] == "parameter"]
            if not params:
                continue
            for b, other in programs:
                for absent, present in combinations(other, 2):
                    if (
                        {absent[0], present[0]} != {"present", "absent"}
                        or absent[1] != present[1]
                        or absent[3] == present[3]
                    ):
                        continue
                    offer(
                        "parameter_default",
                        a,
                        b,
                        {
                            "host": port,
                            "key": key,
                            "sink": sink,
                            "parameter": params[0],
                            "controls": [absent, present],
                        },
                    )
    result = []
    for kind, rows in sorted(choices.items()):
        _, a, b, ev = min(rows, key=lambda row: row[:3])
        result.append(
            {
                "kind": kind,
                "A": a,
                "B": b,
                "evidence": ev,
                "pairs": len({(a, b) for _, a, b, _ in rows}),
            }
        )
    return result, issues
