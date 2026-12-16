"""Runtime evidence for a proposed path. No outcomes or reference values are inferred."""

import ast
import json
import textwrap
from itertools import pairwise

from .contracts import typed_equal
from .port_edits import _LITERAL
from .probe import named_rows

WITNESS = """Implement the supplied comparison as one small, executable, assertion-free test. The public caller in A supplies the working setup. B and optional C supply the indicated change, action or observation. A code change excerpt is evidence about a condition, never a module to copy into the test. Use real public calls and fixtures. Keep only imports needed for the actual body, including every referenced constructor and helper. Rebase relative paths to the destination. Do not import tests or private implementation changes. Do not register tests or use assertion helpers.

KEEP and CONTROL define the baseline. Execute the smallest CHANGE on an independently initialized row. Feed changed operands to the real consuming operation. Keep the same live object within each row through all required actions. Preserve joint conditions in one interaction, including setup order, resource identity and options. Do not discard a required condition to fit the donor example. READ fixes which result to snapshot and when. If an intermediate value must be consumed, actually consume it once. Read before later changes, retry, normalization or cleanup can overwrite the evidence. Preserve absent fields explicitly. Neither predict nor assert outcomes.

Implement just one row as a function. The harness invokes it twice, with changed=false for CONTROL and changed=true for CHANGE. The harness names the rows, catches thrown errors and formats the results. Do not run the function, loop over rows, create a table, or catch errors for reporting. Keep genuinely shared fixture declarations above the function and recreate all local fixtures inside. Preserve an explicit reset when required.

Use the same actual state owner throughout a row, or null/None for a free operation. Mark point("input", owner, fact) once immediately before the decisive operation. Record the effective operand, state or order as a small JSON projection. A row label, changed flag or planned count cannot stand in for a live fact.

Use point.run(stage, owner, action) where action is a zero-argument function (Python lambda or JS arrow) containing the actual work. It executes once, records entry and completion or exception, and returns the result unchanged or rethrows. Await async work. Wrap the decisive call including its actual consumption in "operation". Wrap the first public snapshot in "read" and return it. Do not evaluate the action before calling point.run. If asked for surviving state, catch just the operation, use point.run("read", owner, action) immediately in that catch and rethrow the same exception. The harness records which exit reached the read. Put caller cleanup in finally with point.run("cleanup", owner, action). Never emit these stages manually.

When the instructions require a transition, wait with a bound for the state owner to visibly apply the result. Yield to delayed work and check again. A resolved promise or a fixed delay alone is insufficient. If prerequisites fail, return point("stop", owner, lastState) and skip later actions.

Reply as JSON only {"change":"one sentence","imports":"only file-level imports","body":"code defining observe, including any shared setup"}. Use actual line breaks after JSON decoding. In JS/TS define async function observe(changed, point) { ... }. In Python define def observe(changed, point): with an indented body, using async def if needed. The harness supplies point. Do not define or import it."""

REENTRY = """Use the same state owner at every point. Only in the changed row call point("before", owner, state) before settlement and point("after", owner, state) once visibly applied. In both rows mark "input" immediately before the second action, including its current state. Wrap the actual second callback body with point.run("callback", owner, action). Inside it call point("entry", owner, args), then point.run("read", owner, action) on the saved first object's property. Wait for callback completion before finishing the operation. Return the saved snapshot. Do not mark a second read. If the callback never runs, mark "stop" instead."""

MARKER = "EVIWEAVE_PATH "


def _connections(path):
    """Check direct calls only. An interval is not itself a data dependence."""
    at = path.get("at")
    d = path.get("decision")
    if not at or not d or not path.get("window") or path["origin"] == "bound_reentry":
        return {}
    steps = {s["call"]: s for s in path["window"] if s["use"] == at["use"]}
    facts = {}
    if path["kind"] == "joint" and at["receiver"] is None:
        # A stateful receiver can reach a free function through one argument.
        for slot, prior in at["versions"].items():
            write = steps.get(prior)
            if (
                write
                and slot.startswith("arg")
                and slot in at["direct"]
                and at["direct"][slot] == write["receiver"]
            ):
                facts["preparation"] = {
                    "method": write["api"].split(".")[-1],
                    "slot": slot,
                }
                break
    use, k = d["consumed_at"]
    if use != at["use"]:
        return facts
    if path["kind"] == "state":
        # The initial observation precedes an optional public round trip.
        sequence = list(steps.values())
        tail = sequence[sequence.index(at) + 1 :]
        if tail:
            facts["after_snapshot"] = True
    elif k != at["call"]:
        # Only direct result edges qualify. Merely occurring between two
        # calls in the same window does not make a step a consumer.
        chains = {at["call"]: []}
        for end in steps.values():
            parents = set(end["direct"].values()) & chains.keys()
            # obj.decode(obj.encode(x)) has two parents. The outer method
            # consumes the inner value and retains the original receiver.
            if len(parents) > 1 and end["receiver"] == at["call"]:
                parents.discard(at["call"])
            if len(parents) == 1:
                (parent,) = parents
                chains[end["call"]] = [*chains[parent], end]
        tail = chains.get(k, [])
    else:
        tail = []
    links = []
    previous = at
    for end in tail:
        slots = [
            s
            for s, i in end["direct"].items()
            if i == previous["call"] and (s == "receiver" or s.startswith("arg"))
        ]
        if not slots or end.get("local_callee"):
            break
        links.append(
            {
                "name": end["api"].split(".")[-1],
                "slots": slots,
                "construct": bool(end.get("construct")),
                "first_receiver": end["receiver"] == at["call"],
                "same_owner": at["receiver"] is not None
                and at["receiver"] == end["receiver"],
            }
        )
        previous = end
    if links:
        facts["consumption"] = links
    if k != at["call"] and previous["call"] != k:
        # A callback return or an adapter is not a direct value edge. A
        # witnessed prefix cannot attest the uninstrumented suffix.
        facts["unverified_consumer"] = d["consumer"]
    return facts


def _operand(path):
    """Bind only whole scalar interventions. An expression is not its spelling."""
    if path.get("kind") not in {"input", "joint"} or "edit" not in path:
        return
    port = path.get("operand")
    if not port:
        slot = path["slot"]
        if slot.startswith("arg") and slot[3:].isdigit():
            port = {"index": int(slot[3:])}
        elif slot.isidentifier():
            port = {"keyword": slot}
        else:
            return
    values = []
    for name in ("before", "after"):
        expr = path["edit"][name]
        if not expr or not _LITERAL.fullmatch(expr.encode()):
            return
        if expr.startswith("`"):
            if "${" in expr or "\\" in expr:
                return
            value = expr[1:-1]
        else:
            expr = {
                "null": "None",
                "true": "True",
                "false": "False",
                "nil": "None",
            }.get(expr, expr)
            try:
                value = ast.literal_eval(expr)
            except SyntaxError:
                return
            if isinstance(value, bytes):
                return
        values.append(value)
    return {**port, "values": values}


def _result_fields(observer):
    """Only a list of direct projections on one binding names result fields."""
    paths = [expr.strip().split(".") for expr in observer.split(",")]
    if all(
        len(path) > 1
        and path[0] == paths[0][0]
        and all(part.replace("$", "_").isidentifier() for part in path)
        for path in paths
    ):
        return [".".join(path[1:]) for path in paths]


def trace_requirements(path):
    """Freeze the execution obligations from a selected path before writing code."""
    decision = path.get("decision")
    at = path.get("at", {})
    gated = path["origin"] == "bound_reentry"
    name = at.get("local_callee") or (
        decision["operation"].rsplit(".", 1)[-1] if decision and not gated else None
    )
    construct = name and at.get("construct")
    exit_read = bool(
        decision and decision["exit"] == "normal_or_exception_before_cleanup"
    )
    observation = path.get("kind") == "observation" or (
        path["origin"] == "bound_contract" and path.get("slot") == "read"
    )
    requirements = path.get("requirements", {})
    edges = _connections(path)
    if operand := _operand(path):
        edges["operand"] = operand
    fields = _result_fields(decision.get("observer", "")) if decision else None
    named_read = (
        path["origin"] == "program"
        and path.get("kind") in {"input", "joint"}
        and fields
    )
    if (
        (
            operand
            or "operand" in path
            or "guard_arguments" in requirements
            or named_read
            or path.get("whole_result")
        )
        and not (exit_read or observation)
        and (
            not path.get("window")
            or "consumption" in edges
            or tuple(decision["consumed_at"]) == (at["use"], at["call"])
        )
    ):
        edges["result_read"] = True
        if path.get("whole_result"):
            edges["whole_result"] = True
        elif fields:
            edges["result_fields"] = fields
    if "creation_order" in requirements:
        # The first genuine operation on the saved receiver follows both
        # settings. The receiver cannot be passed to a write before it exists.
        operation = decision["consumer"]
        return {
            **requirements,
            "operation": operation,
            "method": operation.split(".")[-1],
            "gated": False,
            "projection": False,
            "owner": True,
            "exit_read": False,
        }
    return {
        "operation": decision["operation"] if decision else None,
        **({"local_callee": name} if at.get("local_callee") else {}),
        "method": name if at.get("receiver") is not None and not construct else None,
        **({"constructor": name} if construct else {}),
        "gated": gated,
        "projection": observation,
        "owner": gated
        or exit_read
        or "preparation" in edges
        or "checkpoint" in requirements
        or bool(decision and decision["subject"]),
        "exit_read": exit_read,
        **edges,
        **requirements,
    }


def trace_instructions(path):
    required = trace_requirements(path)
    parts = []
    if required["operation"]:
        parts.append(
            f'Wrap the operation involving {required["operation"]} in point.run("operation", owner, action).'
        )
    if required["owner"]:
        parts.append(
            "Pass the live owner at every stage. A copy or identifier is insufficient."
        )
    if "operand" in required:
        parts.append(
            "Keep the indicated argument position, keyword names and nested keys. "
            "The harness checks the changed value at the real call."
        )
    if required.get("result_read"):
        parts.append(
            'Assign the result of point.run("operation", ...) to one local variable. '
            "Return the real call result (or last point.consume result) directly from that action. "
            'Use that variable directly inside a single inline expression for point.run("read", ...), '
            "e.g. lambda: result.field or () => result.field. Perform any projection or iteration there."
        )
    if required.get("whole_result"):
        parts.append(
            "Return the entire result directly. For an iterator materialize all elements unchanged in the read expression with list(result), [v for v in result], [...result] or Array.from(result)."
        )
    if fields := required.get("result_fields") or required.get("exit_fields"):
        binding = "owner" if "exit_fields" in required else "result"
        names = ", ".join(f"{binding}.{name}" for name in fields)
        parts.append(
            f"Return {names} directly in the inline read lambda or arrow. "
            "Use the live local variable. For multiple fields return a list or keyed object of these accesses."
        )
    if local := required.get("local_callee"):
        parts.append(
            f"Bind the default export at file scope as {local}, as in the client. Pass that binding directly."
        )
    if setup := required.get("creation_order"):
        parts.append(
            f"Call both {setup['write']} settings and the one {setup['factory']} factory as point.setup(fn, ...args) "
            'before "input". It invokes the supplied function exactly once and returns its value. '
            'Move only the second setting across the factory. Pass the actual saved receiver at "input" and through the read. '
            "The harness records the order and effective settings automatically."
        )
    if prep := required.get("preparation"):
        parts.append(
            f'Before input, replace owner.{prep["method"]}(...args) by point.prepare(owner, "{prep["method"]}", ...args). '
            f"Pass this owner at {prep['slot']} of the operation, preserving original argument order."
        )
    if name := required.get("capture"):
        parts.append(
            "Record the actual argument array at input. Omit the operand entirely on the changed row. "
            f'Keep the captured variable named {name}. Read it directly as point.run("read", owner, () => {name}).'
        )
    if consumers := required.get("consumption"):
        chain = " then ".join(
            f"{c['name']} at {', '.join(c['slots'])}" for c in consumers
        )
        stage = "read" if required.get("after_snapshot") else "operation"
        parts.append(
            f'Inside "{stage}", feed the actual result to {chain}. '
            'Replace each downstream call by point.consume(receiver, "methodName", ...args) on its real receiver, '
            "or point.consume(null, functionName, ...args) for a free function (None in Python). "
            "Keep argument order. It calls the consumer once and returns its result."
        )
        for step in consumers:
            if step["construct"]:
                parts.append(
                    f"Use point.consume(null, {step['name']}, ...args) for this constructor. The harness applies new."
                )
        if required.get("after_snapshot"):
            parts.append(
                'Save the initial result before the continuation. Return {"initial": savedResult, '
                '"fields": point.fields()} after the final point.consume completes. '
                "The harness reads the requested fields directly from its result. Do not read them again."
            )
    if name := required.get("constructor"):
        parts.append(
            f"Inside the operation replace new {name}(...args) with "
            f"point.construct(owner, {name}, ...args). Pass the actual constructor and "
            "the original arguments directly. Use null for owner if there is no prior receiver."
        )
    elif name := required["method"]:
        parts.append(
            f'Inside the operation use point.invoke(owner, "{name}", ...args) in place of '
            f"owner.{name}(...args). It calls this method once on that receiver and returns its result. "
            "Pass the actual arguments directly, omitting them for a zero-argument call."
        )
    elif required["operation"] and not required["gated"]:
        name = required.get("local_callee") or required["operation"].rsplit(".", 1)[-1]
        parts.append(
            f"Inside the operation call point.call(owner, {name}, ...args) with the actual "
            "named function or Python constructor and its arguments. Use null/None for a free operation. "
            "Pass the function itself, without invoking it first."
        )
    if window := required.get("checkpoint"):
        progress = [*window["steps"], "[late]"]
        progress.insert(window["early"], "[early]")
        parts.append(
            'Keep the effective input identical. Wrap the initial action alone in "operation". '
            "If it starts pending work, preserve its original non-blocking launch. "
            'Put all subsequent progress and snapshots inside one point.run("read", owner, action). '
            "Write each progress call as a separate statement, with its original arguments and awaits. "
            "Keep the late snapshot in both returned objects and add an early key only on the changed row. "
            "Follow this timeline with the host's actual arguments in place of underscores. "
            + " → ".join(progress)
        )
        if window["field"]:
            parts.append(
                f"Read owner.{window['marker']} directly at both checkpoints. "
                f"Read owner.{window['field']} directly once at the late checkpoint and, "
                "only in the changed row, once at the early checkpoint. Use a local variable for the owner. "
                'Return "late" as [late marker, late field] and "early" as the early field value alone. '
                "The harness traces these accesses and progress calls automatically."
            )
        else:
            parts.append(
                'At each requested notification snapshot use point("window.sample", owner, history) '
                'on a fresh copy of the live notification history. Return the samples under "late" and, only in the changed row, "early".'
            )
    elif required["projection"]:
        parts.append(
            "Record identical effective inputs in both rows. Return a keyed snapshot in each row. Include the newly requested field under its own name only in the changed row."
        )
    if required["gated"]:
        parts.append(REENTRY)
    if required["exit_read"]:
        parts.append(
            "Take the requested snapshot on both normal and exceptional exits, before caller cleanup."
        )
    if required.get("cleanup"):
        parts.append(
            'Wrap the actual caller cleanup with point.run("cleanup", owner, action) in both rows.'
        )
    if n := required.get("min_consumed"):
        variation = ""
        if "control_item" in required:
            variation = (
                f"Keep the prefix identical through item {n - 1} and vary item {n} (one-based). "
                if n > 1
                else "Vary item 1 only. "
            )
        parts.append(
            f"Pass point.items(owner, iterable) lazily to the consumer in each row. {variation}"
            "If the constructor takes the source, reference the owner inside the lazy generator body "
            "(e.g. yield from point.items(owner, values)) so it is bound by the first pull. "
            "The harness records items only when pulled. Never materialize the input early."
        )
    if n := required.get("min_returned"):
        parts.append(
            f'Consume point.items(owner, results, "returned") inside the operation to observe at least {n} actual results before exit.'
        )
    if required.get("exhaust"):
        parts.append(
            'Drive point.items(owner, results, "returned") to exhaustion inside the operation. Do not stop after a chosen number of results. An exception may end the iteration early.'
        )
    return "\n".join(parts)


_PY = """import weakref as _ew_weakref
_ew_seen = []
def _ew_owner(obj):
    if obj is None:
        return None
    for i, ref in enumerate(_ew_seen, 1):
        if ref() is obj:
            return i
    try:
        ref = _ew_weakref.ref(obj)
    except TypeError:
        return None
    _ew_seen.append(ref)
    return len(_ew_seen)
def _ew_emit(label, stage, token, fact):
    _ew_orig_print("EVIWEAVE_PATH " + _ew_json.dumps([label, stage, token, _ew_ser(fact)]), flush=True)
    return fact
def ewPoint(label, stage, owner, fact):
    return _ew_emit(label, stage, _ew_owner(owner), fact)
"""

_JS = """const __ewOwners = new WeakMap();
let __ewNextOwner = 0;
function __ewOwner(owner) {
  if (owner == null || (typeof owner !== "object" && typeof owner !== "function")) return null;
  if (!__ewOwners.has(owner)) __ewOwners.set(owner, ++__ewNextOwner);
  return __ewOwners.get(owner);
}
function __ewEmit(label, stage, identity, fact) {
  __ewOrigLog("EVIWEAVE_PATH " + JSON.stringify([label, stage, identity, __ewSer(fact, new Set())]));
  return fact;
}
function ewPoint(label, stage, owner, fact) {
  return __ewEmit(label, stage, __ewOwner(owner), fact);
}
"""


def instrument(spec, destination):
    """Attach the recorder to the body only. Keep the public result schema unchanged."""
    helper = _PY if destination.endswith(".py") else _JS
    return dict(spec, body=helper + textwrap.dedent(spec["body"]))


# This exception boundary is inside the isolated test. A failing subject is
# an observation on one row and must not prevent the other row from running.
_PY_ROWS = """
import inspect as _ew_inspect
import asyncio as _ew_asyncio
from collections.abc import Iterable as _ew_iterable, AsyncIterable as _ew_async_iterable
def _ew_error(e):
    return type(e).__name__ + ': ' + str(e)
def _ew_run_row(changed):
    label = 'transferred' if changed else 'original'
    row = {'input':label, 'phase':'setup'}
    last_owner = None
    operation_error = None
    target_code = None
    target_value = object()
    first_value = []
    accesses = []
    def access(value, field):
        same = _ew_owner(value) == last_owner if _ew_read == 'owner' else value is target_value
        if same:
            accesses.append(field)
        return value
    def point(stage, owner, fact):
        nonlocal last_owner
        last_owner = _ew_owner(owner)
        if stage == 'input':
            row['phase'] = 'operation'
        if stage in ('read.error', 'surviving.error', 'cleanup.error'):
            row['phase'] = 'read'
        if stage in ('read', 'surviving', 'stop'):
            row['value'] = _ew_ser(fact)
            _ew_emit(label, stage, last_owner, row['value'])
            return fact
        return _ew_emit(label, stage, last_owner, fact)
    def run(stage, owner, action):
        nonlocal target_code
        if stage == 'read' and operation_error is not None:
            stage = 'surviving'
        if stage == 'operation':
            target_code = getattr(action, '__code__', None)
        def failed(error):
            nonlocal operation_error
            if stage == 'operation':
                operation_error = error
            frame = error.__traceback__
            entered = frame.tb_frame.f_code is target_code
            while frame.tb_next:
                frame = frame.tb_next
                entered |= frame.tb_frame.f_code is target_code
            point(stage + '.error', owner, {'error': _ew_error(error),
                  'operation': frame.tb_frame.f_code.co_name, 'line': frame.tb_lineno,
                  'from_wrapped_call': entered})
        def done(value):
            if stage in ('read', 'surviving'):
                if _ew_read:
                    # The serializer represents an unconsumed iterator by its repr.
                    if (_ew_read == 'whole' and value is target_value
                        and isinstance(value, (_ew_iterable, _ew_async_iterable))
                        and not isinstance(value, (str, bytes, bytearray, list, tuple, dict, set, frozenset))):
                        accesses.clear()
                    point("edge.read", owner, accesses)
                point(stage, owner, value)
            else:
                point(stage + '.done', owner, None)
            return value
        async def wait(result):
            try:
                value = await result
            except Exception as e:
                failed(e)
                raise
            return done(value)
        point(stage + '.begin', owner, getattr(action, '__name__', None) if stage == 'operation' else None)
        try:
            result = action()
        except Exception as e:
            failed(e)
            raise
        return wait(result) if _ew_inspect.isawaitable(result) else done(result)
    def items(owner, iterable, stage='consumed'):
        if stage == 'returned' and iterable is not target_value:
            point('edge.wrong_return_source', owner, None)
        async def asynchronous():
            async for value in iterable:
                yield point(stage, owner, value)
            if stage == 'returned':
                point('returned.done', owner, None)
        def synchronous():
            for value in iterable:
                yield point(stage, owner, value)
            if stage == 'returned':
                point('returned.done', owner, None)
        if hasattr(iterable, '__aiter__'):
            return asynchronous()
        return synchronous()
    def save(value):
        nonlocal target_value
        if _ew_inspect.isawaitable(value):
            async def remember():
                nonlocal target_value
                target_value = await value
                return target_value
            return remember()
        target_value = value
        return value
    def record_operand(owner, args, kwargs):
        keyword = _ew_operand.get('keyword')
        missing = object()
        if keyword is not None:
            value = kwargs.get(keyword, missing)
        else:
            i = _ew_operand['index']
            value = args[i] if i < len(args) else missing
        for key in _ew_operand.get('fields', ()):
            value = value.get(key, missing) if isinstance(value, dict) else missing
        point('edge.operand', owner, [value] if value is None or type(value) in (int, float, str, bool) else [])
    def prepare(owner, name, /, *args, **kwargs):
        fn = getattr(owner, name)
        point('edge.prepare', owner, name)
        return fn(*args, **kwargs)
    def consume(receiver, method, /, *args, **kwargs):
        if not first_value:
            first_value.append(target_value)
        fn = method if receiver is None else getattr(receiver, method)
        name = getattr(fn, '__name__', None) if receiver is None else method
        slots = [f'arg{i}' for i, v in enumerate((*args, *kwargs.values())) if v is target_value]
        if receiver is not None and receiver is target_value:
            slots.append('receiver')
        fact = {'name': name, 'slots': slots, 'same_owner': receiver is not None and _ew_owner(receiver) == last_owner,
                'first_receiver': receiver is not None and receiver is first_value[0]}
        if _ew_member_field:
            fact['initial'] = target_value
        _ew_emit(label, 'edge.consume', last_owner, fact)
        return save(fn(*args, **kwargs))
    def invoke(owner, name, /, *args, **kwargs):
        nonlocal target_code
        method = getattr(owner, name)
        target_code = getattr(method, '__code__', None)
        if callable(method):
            if _ew_operand:
                record_operand(owner, args, kwargs)
            fact = name
            if _ew_member_field:
                members = getattr(owner, '__dict__', {}).get(_ew_member_field)
                fact = {'name': name, 'members': list(members) if isinstance(members, (list, tuple, set, frozenset)) else None}
            point('operation.method', owner, fact)
        return save(method(*args, **kwargs))
    def call(owner, fn, /, *args, **kwargs):
        nonlocal target_code
        target_code = getattr(fn, '__code__', None)
        fact = getattr(fn, '__name__', None)
        if _ew_guard:
            bound = _ew_inspect.signature(fn).bind(*args, **kwargs)
            fact = {'name': fact, 'arguments': {k: bound.arguments[k] for k in _ew_guard if k in bound.arguments}}
        if _ew_prepare:
            point('edge.owner', owner, [f'arg{i}' for i, v in enumerate((*args, *kwargs.values())) if v is owner])
        if _ew_operand:
            record_operand(owner, args, kwargs)
        point('operation.call', owner, fact)
        return save(fn(*args, **kwargs))
    def window(owner, stage, name, value):
        if row['phase'] == 'operation' and 'value' not in row:
            token = last_owner if stage == 'window.wait' else _ew_owner(owner)
            _ew_emit(label, stage, token, {'name': name, 'value': value} if stage == 'window.field' else name)
        return value
    point.window = window
    point.access = access
    point.run = run
    point.items = items
    point.invoke = invoke
    def fields():
        source = target_value if isinstance(target_value, dict) else vars(target_value)
        values = [{'key': k, 'present': k in source, 'value': source.get(k)} for k in _ew_fields]
        return _ew_emit(label, 'edge.fields', last_owner, values)
    point.fields = fields
    point.call = call
    point.prepare = prepare
    point.consume = consume
    try:
        result = observe(changed, point)
        if _ew_inspect.isawaitable(result):
            _ew_asyncio.run(result)
    except Exception as e:
        row['error'] = _ew_error(e)
        if operation_error is not None and e is not operation_error:
            _ew_emit(label, 'operation.replaced', last_owner, row['error'])
        _ew_emit(label, 'throw', last_owner, row['error'])
    else:
        row['phase'] = 'observed' if 'value' in row else 'missing_return'
    return row
return {'rows': [_ew_run_row(False), _ew_run_row(True)]}
"""

_JS_ROWS = """
async function __ewRunRow(changed) {
  const label = changed ? "transferred" : "original";
  const row = {input: label, phase: "setup"};
  let lastOwner = null;
  let operationFailure;
  let targetFailure, targetResult;
  const accesses = [];
  let firstValue, stepIndex = 0;
  const setup = [];
  let created;
  function point(stage, owner, fact) {
    lastOwner = __ewOwner(owner);
    if (stage === "input") {
      row.phase = "operation";
      if (__ewFactory) fact = {setup, same: owner === created};
    }
    if (["read.error", "surviving.error", "cleanup.error"].includes(stage)) row.phase = "read";
    if (["read", "surviving", "stop"].includes(stage)) {
      row.value = __ewSer(fact, new Set());
      __ewEmit(label, stage, lastOwner, row.value);
      return fact;
    }
    return __ewEmit(label, stage, lastOwner, fact);
  }
  point.setup = function(fn, ...args) {
    const making = fn.name === __ewFactory;
    setup.push({name: fn.name, options: making ? null : __ewSer(args[0], new Set())});
    const value = Reflect.apply(fn, undefined, args);
    if (making) created = value;
    return value;
  };
  point.access = function(value, field) {
    if (__ewRead === "owner" ? __ewOwner(value) === lastOwner : Object.is(value, targetResult)) accesses.push(field);
    return value;
  };
  point.run = function(stage, owner, action) {
    if (stage === "read" && operationFailure) stage = "surviving";
    function done(value) {
      if (stage === "read" || stage === "surviving") {
        if (__ewRead) {
          if (__ewRead === "whole" && targetResult && typeof targetResult === "object" &&
              (value === targetResult
                ? (Symbol.iterator in value || Symbol.asyncIterator in value) &&
                  !(Array.isArray(value) || value instanceof Map || value instanceof Set || value instanceof Uint8Array)
                : !(Symbol.iterator in targetResult))) {
            accesses.length = 0;
          }
          point("edge.read", owner, accesses);
        }
        point(stage, owner, value);
      }
      else point(stage + ".done", owner, null);
      return value;
    }
    function failed(error) {
      if (stage === "operation") operationFailure = {error};
      const stack = typeof error?.stack === "string" ? error.stack.split("\\n") : [];
      point(stage + ".error", owner, {error: String(error),
        frame: stack.find(line => line.trim().startsWith("at ")) || null,
        from_wrapped_call: !!targetFailure && Object.is(targetFailure.error, error)});
      throw error;
    }
    point(stage + ".begin", owner, stage === "operation" ? action.name : null);
    let result;
    try { result = action(); } catch (error) { return failed(error); }
    return result && typeof result.then === "function" ? result.then(done, failed) : done(result);
  };
  point.items = function(owner, iterable, stage = "consumed") {
    if (stage === "returned" && iterable !== targetResult) point("edge.wrong_return_source", owner, null);
    function failed(error) {
      if (stage === "returned" && iterable === targetResult) targetFailure = {error};
      throw error;
    }
    if (iterable[Symbol.asyncIterator]) {
      return (async function*() {
        try { for await (const value of iterable) yield point(stage, owner, value); }
        catch (error) { failed(error); }
        if (stage === "returned") point("returned.done", owner, null);
      })();
    }
    return (function*() {
      try { for (const value of iterable) yield point(stage, owner, value); }
      catch (error) { failed(error); }
      if (stage === "returned") point("returned.done", owner, null);
    })();
  };
  function invoke(fn, receiver, args) {
    function failed(error) { targetFailure = {error}; throw error; }
    try { targetResult = Reflect.apply(fn, receiver, args); }
    catch (error) { return failed(error); }
    if (targetResult && typeof targetResult.then === "function") {
      return targetResult.then(value => targetResult = value, failed);
    }
    return targetResult;
  }
  function recordOperand(owner, args) {
    let value = args[__ewOperand.index];
    for (const key of (__ewOperand.fields || [])) {
      value = value == null ? undefined : Object.getOwnPropertyDescriptor(value, key)?.value;
    }
    const scalar = value === null || ["string", "boolean"].includes(typeof value) || Number.isFinite(value);
    point("edge.operand", owner, scalar ? [value] : []);
  }
  point.invoke = function(owner, name, ...args) {
    const method = owner[name];
    if (typeof method === "function") {
      if (__ewOperand) recordOperand(owner, args);
      let fact = __ewCapture ? {name, args} : name;
      if (__ewMemberField) {
        const data = Object.getOwnPropertyDescriptor(owner, __ewMemberField)?.value;
        fact = {name, members: Array.isArray(data) || data instanceof Set ? [...data] : null};
      }
      point("operation.method", owner, fact);
    }
    return invoke(method, owner, args);
  };
  point.call = function(owner, fn, ...args) {
    if (__ewPrepare) point("edge.owner", owner, args.flatMap((v, i) => v === owner ? ["arg"+i] : []));
    if (__ewOperand) recordOperand(owner, args);
    if (typeof fn === "function") point("operation.call", owner, __ewCallee(fn));
    return invoke(fn, undefined, args);
  };
  point.prepare = function(owner, name, ...args) {
    point("edge.prepare", owner, name);
    return Reflect.apply(owner[name], owner, args);
  };
  point.consume = function(receiver, method, ...args) {
    if (stepIndex === 0) firstValue = targetResult;
    const construct = __ewConstructSteps[stepIndex++];
    const fn = receiver == null ? method : receiver[method];
    const name = receiver == null ? fn.name : method;
    const slots = args.flatMap((v, i) => Object.is(v, targetResult) ? ["arg"+i] : []);
    if (receiver != null && receiver === targetResult) slots.push("receiver");
    const fact = {name, slots, same_owner: receiver != null && __ewOwner(receiver) === lastOwner,
      first_receiver: receiver != null && receiver === firstValue};
    if (__ewMemberField) fact.initial = targetResult;
    __ewEmit(label, "edge.consume", lastOwner, fact);
    if (construct) {
      targetResult = Reflect.construct(fn, args);
      return targetResult;
    }
    return invoke(fn, receiver, args);
  };
  point.fields = function() {
    const values = __ewFields.map(key => {
      const present = Object.prototype.hasOwnProperty.call(targetResult, key);
      return {key, present, value: present ? targetResult[key] : null};
    });
    return __ewEmit(label, "edge.fields", lastOwner, values);
  };
  point.capture = function(value) {
    __ewEmit(label, "edge.capture", lastOwner, value);
    return value;
  };
  point.construct = function(owner, ctor, ...args) {
    if (__ewOperand) recordOperand(owner, args);
    targetResult = Reflect.construct(ctor, args);
    point("operation.construct", owner, __ewCallee(ctor));
    return targetResult;
  };
  point.window = function(owner, stage, name, value) {
    if (row.phase === "operation" && !("value" in row)) {
      __ewEmit(label, stage, stage === "window.wait" ? lastOwner : __ewOwner(owner),
        stage === "window.field" ? {name, value} : name);
    }
    return value;
  };
  try {
    await observe(changed, point);
    row.phase = "value" in row ? "observed" : "missing_return";
  } catch (err) {
    row.error = String(err);
    if (operationFailure && !Object.is(err, operationFailure.error)) {
      __ewEmit(label, "operation.replaced", lastOwner, row.error);
    }
    __ewEmit(label, "throw", lastOwner, row.error);
  }
  return row;
}
return {rows: [await __ewRunRow(false), await __ewRunRow(true)]};
"""


def _returned_field(node, snapshot):
    """Allow a field chain to be packed into the snapshot without transforming it."""
    fields = []
    while node != snapshot and node.parent.type in {"attribute", "member_expression"}:
        parent = node.parent
        if parent.child_by_field_name("object") != node or parent.child_by_field_name(
            "optional_chain"
        ):
            return
        field = parent.child_by_field_name("attribute") or parent.child_by_field_name(
            "property"
        )
        fields.append(field.text.decode())
        node = parent
    while node != snapshot:
        parent = node.parent
        if parent.type == "pair":
            if parent.child_by_field_name("value") != node:
                return
        elif parent.type not in {
            "parenthesized_expression",
            "list",
            "array",
            "tuple",
            "dictionary",
            "object",
        }:
            return
        node = parent
    return ".".join(fields)


def _whole_read(node, snapshot):
    """Require an unfiltered, identity-preserving materialization or a direct return."""
    while node != snapshot and node.parent.type == "parenthesized_expression":
        node = node.parent
    if node == snapshot:
        return True
    parent = node.parent
    if parent.parent != snapshot:
        return False
    if parent.type == "for_in_clause" and snapshot.type == "list_comprehension":
        item = parent.child_by_field_name("left")
        return (
            parent.child_by_field_name("right") == node
            and snapshot.named_child_count == 2
            and item.type == "identifier"
            and snapshot.child_by_field_name("body").text == item.text
        )
    if parent.type == "spread_element":
        return snapshot.type == "array" and snapshot.named_child_count == 1
    if parent.type in {"arguments", "argument_list"} and parent.named_child_count == 1:
        fn = snapshot.child_by_field_name("function")
        names = {b"Array.from"} if parent.type == "arguments" else {b"list", b"tuple"}
        return fn is not None and fn.text in names
    return False


def _contributes_to_read(node, snapshot):
    """Do not credit a binding used only as a gate or a discarded element."""
    while node != snapshot:
        parent = node.parent
        if parent.type == "conditional_expression":
            expressions = [c for c in parent.named_children if c.type != "comment"]
            if node == expressions[1]:
                return False
        if parent.type == "ternary_expression" and node == parent.child_by_field_name(
            "condition"
        ):
            return False
        if parent.type in {"comparison_operator", "binary_expression"} and any(
            c.type in {"is", "is not", "===", "!=="} for c in parent.children
        ):
            return False
        if parent.type in {"boolean_operator", "binary_expression"} and (
            parent.child_by_field_name("left") == node
            and parent.child_by_field_name("operator").text
            in {b"and", b"or", b"&&", b"||", b"??"}
        ):
            return False
        if parent.type in {"tuple", "list", "array"}:
            sub = parent.parent
            if sub.type in {"subscript", "subscript_expression"}:
                key = sub.child_by_field_name("subscript") or sub.child_by_field_name(
                    "index"
                )
                if key and key.text.isdigit():
                    elements = [c for c in parent.named_children if c.type != "comment"]
                    if elements.index(node) != int(key.text):
                        return False
        node = parent
    return True


def _window_body(body, destination, required):
    """Tap the actual access or completed action without repeating it.

    A result tap is placed on the saved binding *inside* the snapshot expression.
    Its runtime value must still be the result of the final actual call. Other
    paths tap a named capture or the specified progress and checkpoint reads.
    """
    from .anchors import _parser
    from .directed_index import _grammar
    from .observation_windows import step_name

    raw = body.encode()
    root = _parser(_grammar(destination)).parse(raw).root_node
    if root.has_error:
        return body  # Leave syntax diagnostics to the probe wrapper.
    checkpoint = required.get("checkpoint")
    capture = required.get("capture")
    exit_fields = required.get("exit_fields")
    fields = {checkpoint["marker"], checkpoint["field"]} if checkpoint else set()
    steps = set(checkpoint["steps"]) if checkpoint else set()
    external = "None" if destination.endswith(".py") else "null"
    pieces = []
    offset = 0
    saved = None
    snapshot = None

    def wrap(node, owner, stage, name):
        nonlocal offset
        pieces.extend(
            (
                raw[offset : node.start_byte],
                f"point.window({owner}, 'window.{stage}', {name!r}, ".encode(),
                node.text,
                b")",
            )
        )
        offset = node.end_byte

    stack = [
        fn.child_by_field_name("body")
        for fn in reversed(root.named_children)
        if fn.type in {"function_definition", "function_declaration"}
        and fn.child_by_field_name("name").text == b"observe"
    ]
    while stack:
        node = stack.pop()
        # A test-local fixture may itself wait on the same clock. Its method
        # internals are not caller progress; only tap the outward invocation.
        if node.type in {"class_definition", "class_declaration", "method_definition"}:
            continue
        if required.get("result_read") or exit_fields:
            if (
                node.type in {"call", "call_expression"}
                and node.child_by_field_name("function").text == b"point.run"
            ):
                args = node.child_by_field_name("arguments").named_children
                if args and args[0].text in {b'"operation"', b"'operation'"}:
                    parent = node.parent
                    while parent.type in {
                        "await",
                        "await_expression",
                        "parenthesized_expression",
                    }:
                        parent = parent.parent
                    if parent.type in {"assignment", "variable_declarator"}:
                        target = parent.child_by_field_name(
                            "left"
                        ) or parent.child_by_field_name("name")
                        if target.type == "identifier":
                            saved = target.text
                if (
                    len(args) == 3
                    and args[0].text.strip(b"'\"") in {b"read", b"surviving"}
                    and args[2].type in {"lambda", "arrow_function"}
                ):
                    expr = args[2].child_by_field_name("body")
                    if expr.type != "statement_block":
                        snapshot = expr
            elif (
                snapshot and snapshot.start_byte <= node.start_byte < snapshot.end_byte
            ):
                # Exclude shadowing callbacks, binding targets and keyword labels.
                if node.type in {"lambda", "arrow_function", "function_expression"}:
                    continue
                if node.type in {"identifier", "shorthand_property_identifier"} and (
                    exit_fields or node.text == saved
                ):
                    if exit_fields or required.get("result_fields"):
                        access = _returned_field(node, snapshot)
                        if not access:
                            continue
                    elif required.get("whole_result"):
                        if not _whole_read(node, snapshot):
                            continue
                        access = ""
                    else:
                        if not _contributes_to_read(node, snapshot):
                            continue
                        access = ""
                    if (
                        node.parent.child_by_field_name("attribute") == node
                        or node.parent.child_by_field_name("name") == node
                        or (
                            node.parent.type in {"assignment", "for_in_clause"}
                            and node.parent.child_by_field_name("left") == node
                        )
                    ):
                        continue
                    prefix = b"" if node.type == "identifier" else node.text + b": "
                    pieces.extend(
                        (
                            raw[offset : node.start_byte],
                            prefix + b"point.access(",
                            node.text,
                            f", {access!r})".encode(),
                        )
                    )
                    offset = node.end_byte
            stack.extend(reversed(node.named_children))
            continue
        if capture:
            expr = (
                node.child_by_field_name("body")
                if node.type == "arrow_function"
                else None
            )
            if (
                expr
                and expr.type == "identifier"
                and expr.text.decode() == capture
                and node.parent.type == "arguments"
                and node.parent.parent.type == "call_expression"
                and node.parent.parent.child_by_field_name("function").text
                == b"point.run"
                and node.parent.named_child(0).text in {b'"read"', b"'read'"}
            ):
                pieces.extend(
                    (raw[offset : expr.start_byte], b"point.capture(", expr.text, b")")
                )
                offset = expr.end_byte
            else:
                stack.extend(reversed(node.named_children))
            continue
        if node.type == "expression_statement":
            expr = node.named_child(0)
            call = (
                expr.named_child(0)
                if expr.type in {"await", "await_expression"}
                else expr
            )
            if call.type in {"call", "call_expression"}:
                fn = call.child_by_field_name("function")
                wait = step_name(expr, on_owner=False)
                if wait in steps:
                    wrap(expr, external, "wait", wait)
                    continue
                if fn.type in {"attribute", "member_expression"}:
                    owner = fn.child_by_field_name("object")
                    name = step_name(expr, on_owner=True)
                    if name in steps and owner.type == "identifier":
                        wrap(expr, owner.text.decode(), "step", name)
                        continue
        if node.type in {"attribute", "member_expression"}:
            owner = node.child_by_field_name("object")
            field = node.child_by_field_name("property") or node.child_by_field_name(
                "attribute"
            )
            parent = node.parent
            if (
                owner.type == "identifier"
                and field.text.decode() in fields
                and parent.child_by_field_name("function") != node
                and not (
                    "assignment" in parent.type
                    and parent.child_by_field_name("left") == node
                )
                and parent.type not in {"update_expression", "delete_statement"}
                and not (
                    parent.type == "unary_expression"
                    and parent.children[0].type == "delete"
                )
            ):
                wrap(node, owner.text.decode(), "field", field.text.decode())
                continue
        stack.extend(reversed(node.named_children))
    pieces.append(raw[offset:])
    return b"".join(pieces).decode()


def instrument_rows(spec, destination, required=None):
    """The author supplies one calculation. The harness owns both row identities."""
    required = required or {}
    field = required.get("member_field")
    fields = required["member_values"][1] if required.get("after_snapshot") else []
    prepare = "preparation" in required
    operand = {
        k: v for k, v in required.get("operand", {}).items() if k != "values"
    } or None
    read = None
    if required.get("exit_fields"):
        read = "owner"
    elif required.get("result_read"):
        read = "whole" if required.get("whole_result") else "result"
    if destination.endswith(".py"):
        guard = (
            tuple(required["guard_arguments"][0])
            if "guard_arguments" in required
            else ()
        )
        runner = (
            f"\n_ew_fields = {fields!r}\n_ew_guard = {guard!r}\n_ew_member_field = {field!r}\n_ew_prepare = {prepare}\n_ew_read = {read!r}\n_ew_operand = {operand!r}\n"
            + _PY_ROWS
        )
    else:
        local = required.get("local_callee")
        callee = (
            f"obj === __ewBinding ? {json.dumps(local)} : null" if local else "obj.name"
        )
        factory = (
            required["creation_order"]["factory"]
            if "creation_order" in required
            else None
        )
        constructors = [c["construct"] for c in required.get("consumption", ())]
        runner = (
            f"\nconst __ewOperand = {json.dumps(operand)}, __ewRead = {json.dumps(read)};"
            f"\nconst __ewFields = {json.dumps(fields)}, __ewConstructSteps = {json.dumps(constructors)}, __ewFactory = {json.dumps(factory)}, __ewCapture = {json.dumps('capture' in required)}, __ewMemberField = {json.dumps(field)}, __ewPrepare = {json.dumps(prepare)}, __ewBinding = {local or 'null'};\nfunction __ewCallee(obj) {{ return {callee}; }}\n"
            + _JS_ROWS
        )
    if "checkpoint" in required or "capture" in required or read:
        spec = dict(
            spec,
            body=_window_body(textwrap.dedent(spec["body"]), destination, required),
        )
    body = instrument(spec, destination)
    body["body"] += runner
    return body


def _points(stdout):
    """Read complete points from harness output. Canonicalize identities per run."""
    points = []
    identities = {}
    issues = []
    decoder = json.JSONDecoder()
    for line in stdout.split("\n"):
        while (pos := line.find(MARKER)) >= 0:
            raw = line[pos + len(MARKER) :]
            try:
                event, end = decoder.raw_decode(raw)
            except json.JSONDecodeError:
                issues.append("invalid_marker")
                break
            line = raw[end:]
            if not isinstance(event, list) or len(event) != 4:
                issues.append("invalid_marker")
                continue
            label, stage, identity, fact = event
            if (
                label not in ("original", "transferred")
                or not isinstance(stage, str)
                or (identity is not None and type(identity) is not int)
                or (
                    stage == "operation.error"
                    and (
                        not isinstance(fact, dict)
                        or not isinstance(fact.get("error"), str)
                        or type(fact.get("from_wrapped_call")) is not bool
                    )
                )
            ):
                issues.append("invalid_point")
                continue
            if identity is not None:
                identity = identities.setdefault(identity, len(identities) + 1)
            points.append(
                {"label": label, "stage": stage, "owner": identity, "fact": fact}
            )
    return points, issues


def assess(stdout, rows, *, gated, consumed_at=None, projection=False):
    """Measure the strength of the taps. Use assess_delivery to verify a path.

    'ordered' establishes a contrast and the event order at the taps. 'owner'
    additionally observes the same receiver at every tap within each independent
    row. Neither establishes that the intended contract or defect was reached.
    """
    points, issues = _points(stdout)
    if not rows:
        issues.append("missing_rows")
    if any(
        a["label"] == "transferred" and b["label"] == "original"
        for a, b in pairwise(points)
    ):
        issues.append("interleaved_rows")
    inputs = []
    owners = []
    for label in ("original", "transferred"):
        path = [p for p in points if p["label"] == label]
        stages = [
            p["stage"]
            for p in path
            if "." not in p["stage"] and p["stage"] not in ("consumed", "returned")
        ]
        ids = {p["owner"] for p in path}
        phase = rows[label]["phase"] if rows else None
        if phase in ("setup", "missing_return"):
            issues.append(f"{label}:{phase}")
        if "stop" in stages:
            issues.append(f"{label}:stopped")
            continue
        if len(ids) > 1:
            issues.append(f"{label}:owner_changed")
        if ids and None not in ids:
            owners.append(path[0]["owner"])
        required = ["input"]
        if gated:
            required.append("entry")
            if label == "transferred":
                required[:0] = ["before", "after"]
        tails = (
            [["throw"], ["throw", "read"], ["surviving", "throw"]]
            if phase in ("operation", "read")
            else [["read"]]
        )
        if stages not in [required + tail for tail in tails]:
            issues.append(f"{label}:incomplete_order")
            continue
        facts = {p["stage"]: p["fact"] for p in path}
        if "before" in facts and typed_equal(facts["before"], facts["after"]):
            issues.append(f"{label}:no_transition")
        if "consumed" in facts:
            consumed = [p["fact"] for p in path if p["stage"] == "consumed"]
            if consumed_at is None:
                # An adapter may split either payload into different chunks.
                inputs.append(consumed)
            elif len(consumed) >= consumed_at:
                inputs.append(consumed[consumed_at - 1])
        else:
            inputs.append(facts["input"])
    if projection:
        if len(inputs) == 2 and not typed_equal(*inputs):
            issues.append("changed_projection_input")
        if rows:
            control, variant = (
                rows[key].get("value") for key in ("original", "transferred")
            )
            if not (
                isinstance(control, dict)
                and isinstance(variant, dict)
                and variant.keys() - control.keys()
            ):
                issues.append("missing_new_field")
    elif len(inputs) == 2 and typed_equal(*inputs):
        issues.append("unchanged_consumed_item" if consumed_at else "no_input_contrast")
    if len(owners) == 2 and owners[0] == owners[1]:
        issues.append("shared_owner")
    if gated and len(owners) != 2:
        issues.append("untracked_transition_owner")
    strength = "owner" if len(owners) == 2 else "ordered"
    if issues:
        strength = "partial" if points else "none"
    return {"strength": strength, "issues": issues, "points": points}


def _window_checks(events, row, checkpoint):
    """An earlier observation preserves both the schedule and the late read."""
    steps, samples, markers = [], [], {}
    for event in events:
        stage, fact = event["stage"], event["fact"]
        if stage in {"window.wait", "window.step"}:
            steps.append(fact)
        elif stage == "window.field" and fact["name"] == checkpoint["marker"]:
            markers[len(steps)] = fact["value"]
        elif stage == "window.field" and fact["name"] == checkpoint["field"]:
            samples.append((len(steps), fact["value"]))
        elif stage == "window.sample" and checkpoint["field"] is None:
            samples.append((len(steps), fact))
        else:
            yield "unexpected_window_event"
    early, late = checkpoint["early"], len(checkpoint["steps"])
    if steps != checkpoint["steps"]:
        yield "wrong_progress"
    if checkpoint["marker"] and not {early, late} <= markers.keys():
        yield "missing_checkpoint_marker"
        return
    changed = row["input"] == "transferred"
    if [n for n, _ in samples] != ([early, late] if changed else [late]):
        yield "wrong_observation_window"
        return
    result = row.get("value")
    if not isinstance(result, dict) or ("early" in result) != changed:
        yield "missing_checkpoint_result"
        return
    if changed and not typed_equal(result["early"], samples[0][1]):
        yield "wrong_early_snapshot"
    final = samples[-1][1]
    if checkpoint["marker"]:
        final = [markers[late], final]
    if "late" not in result or not typed_equal(result["late"], final):
        yield "wrong_late_snapshot"


def _creation_checks(inputs, order):
    """Only the position of the factory may differ between these two rows."""
    writes = []
    for i, fact in enumerate(inputs):
        expected = [order["write"], order["write"]]
        expected.insert(1 if i else 2, order["factory"])
        if (
            not fact
            or not fact["same"]
            or [s["name"] for s in fact["setup"]] != expected
        ):
            yield "wrong_creation_order"
            return
        pair = [s["options"] for s in fact["setup"] if s["name"] == order["write"]]
        if len(pair) != 2 or not all(isinstance(x, dict) for x in pair):
            yield "missing_configuration"
            return
        changes = {
            k
            for k in pair[0].keys() | pair[1].keys()
            if k not in pair[0]
            or k not in pair[1]
            or not typed_equal(pair[0][k], pair[1][k])
        }
        if changes != {order["field"]}:
            yield "wrong_configuration_change"
        for actual, source in zip(pair, order["settings"], strict=True):
            if actual.keys() != source.keys() or any(
                kind[0] in {"string", "boolean", "null"}
                and not typed_equal(actual[key], kind[1])
                for key, kind in source.items()
            ):
                yield "wrong_configuration"
        writes.append(pair)
    if not typed_equal(*writes):
        yield "changed_configuration"


def _row_checks(path, row, required):
    """A read is valid only inside its original observation window."""
    stages = []
    facts = {p["stage"]: p["fact"] for p in path}
    activation = "operation.begin"
    if required.get("constructor"):
        activation = "operation.construct"
    elif required["method"]:
        activation = "operation.method"
    elif not required["gated"] and required["operation"]:
        activation = "operation.call"
    counts = {"consumed": 0, "returned": 0}
    events = []
    for p in path:
        stage = p["stage"]
        if stage == "edge.wrong_return_source":
            yield "wrong_return_source"
            continue
        if "checkpoint" in required and stage.startswith("window."):
            if not stages or stages[-1] != "read.begin":
                yield "outside_read_window"
            events.append(p)
            continue
        if stage in counts:
            counts[stage] += 1
            p["ordinal"] = counts[stage]
            if not stages or stages[-1] != activation:
                yield "outside_consumption"
            if (
                stage == "returned"
                and required.get("min_consumed")
                and not counts["consumed"]
            ):
                yield "return_before_input"
            if (
                stage == "consumed"
                and counts[stage] == required.get("min_consumed")
                and counts["returned"] < required.get("min_returned", 0)
            ):
                yield "prefix_not_returned"
        else:
            stages.append(stage)
    for name, count in counts.items():
        if count < required.get("min_" + name, 0):
            yield "insufficient_" + name
    if "control_item" in required and counts["consumed"] > required["min_consumed"]:
        yield "extra_consumed"
    for stage in stages:
        if stage.endswith(".error") and stage != "operation.error":
            yield stage
    if row is None:
        return
    if "checkpoint" in required:
        yield from _window_checks(events, row, required["checkpoint"])
    exceptional = "operation.error" in stages
    if "operation.replaced" in stages:
        yield "wrong_exception_source"
    expected = ["input", "operation.begin"]
    if prep := required.get("preparation"):
        expected.insert(0, "edge.prepare")
        expected.append("edge.owner")
        if facts.get("edge.prepare") != prep["method"] or prep["slot"] not in facts.get(
            "edge.owner", ()
        ):
            yield "wrong_prepared_owner"
    target_matched = False
    actual = facts.get(activation)
    variant = int(row["input"] == "transferred")
    if operand := required.get("operand"):
        expected.append("edge.operand")
        if not typed_equal(facts.get("edge.operand"), [operand["values"][variant]]):
            yield "wrong_operand"
    if required.get("exit_fields") or (required.get("result_read") and not exceptional):
        fields = required.get("exit_fields") or required.get("result_fields", ())
        accesses = facts.get("edge.read")
        if not accesses or not set(fields).issubset(accesses):
            yield (
                "unread_exit_fields" if required.get("exit_fields") else "unread_result"
            )
    if "guard_arguments" in required:
        if not isinstance(actual, dict) or not typed_equal(
            actual["arguments"], required["guard_arguments"][variant]
        ):
            yield "wrong_guard_arguments"
        actual = actual["name"] if isinstance(actual, dict) else None
    if "capture" in required:
        args = actual.get("args") if isinstance(actual, dict) else None
        if (
            not isinstance(args, list)
            or len(args) != required["argument_counts"][variant]
            or not typed_equal(args, facts.get("input"))
        ):
            yield "wrong_arguments"
        actual = actual["name"] if isinstance(actual, dict) else None
    if "member_values" in required:
        members = actual["members"] if isinstance(actual, dict) else None
        wanted = required["member_values"][variant]
        if (
            not isinstance(members, list)
            or not all(isinstance(key, str) for key in members)
            or not (
                members == wanted
                if required["member_ordered"]
                else set(members) == set(wanted)
            )
        ):
            yield "wrong_member_state"
        actual = actual["name"] if isinstance(actual, dict) else None
    if name := required.get("constructor"):
        expected.append(activation)
        target_matched = facts.get(activation) == name
        if not target_matched:
            yield "wrong_constructor"
    elif required["method"]:
        expected.append(activation)
        target_matched = actual == required["method"]
        if not target_matched:
            yield "wrong_method"
    elif not required["gated"] and required["operation"]:
        expected.append(activation)
        name = (
            required.get("guard_function")
            or required.get("local_callee")
            or required["operation"].rsplit(".", 1)[-1]
        )
        target_matched = actual == name
        if not target_matched:
            yield "wrong_function"
    links = required.get("consumption", ())
    tail = ["edge.consume"] * len(links)
    if links:
        actual_links = [p["fact"] for p in path if p["stage"] == "edge.consume"]
        if len(actual_links) != len(links) or any(
            dest["name"] != step["name"]
            or not set(step["slots"]) <= set(dest["slots"])
            or (step["same_owner"] and not dest["same_owner"])
            or (step["first_receiver"] and not dest["first_receiver"])
            for step, dest in zip(links, actual_links)
        ):
            yield "wrong_consumer"
        elif required.get("after_snapshot"):
            output = row.get("value")
            if (
                not isinstance(output, dict)
                or "initial" not in output
                or not typed_equal(output["initial"], actual_links[0]["initial"])
            ):
                yield "wrong_initial_snapshot"
            fields = output.get("fields") if isinstance(output, dict) else None
            if not isinstance(fields, list) or not typed_equal(
                fields, facts.get("edge.fields")
            ):
                yield "missing_final_fields"
            tail.append("edge.fields")
        if not required.get("after_snapshot"):
            expected.extend(tail)
            tail = []
    if "capture" in required:
        tail.append("edge.capture")
        if "edge.capture" not in facts or not typed_equal(
            facts.get("read"), facts["edge.capture"]
        ):
            yield "wrong_capture"
    if required.get("result_read") or required.get("exit_fields"):
        tail.append("edge.read")
    if not exceptional:
        if "returned.done" in stages:
            expected.append("returned.done")
        elif required.get("exhaust"):
            yield "not_exhausted"
    if required["gated"]:
        if row["input"] == "transferred":
            expected[:0] = ["before", "after"]
        expected += [
            "callback.begin",
            "entry",
            "read.begin",
            "read",
            "callback.done",
            "operation.done",
        ]
        if "callback.done" not in stages:
            yield "callback_incomplete"
    elif exceptional:
        expected += ["operation.error", "surviving.begin", *tail, "surviving"]
        # A wrapper can propagate a real error from the wrong kind of call.
        error = facts["operation.error"]
        error["from_target"] = target_matched and error["from_wrapped_call"]
        if not error["from_target"]:
            yield "wrong_exception_source"
        if not required["exit_read"]:
            yield "unexpected_exit"
    else:
        expected += ["operation.done", "read.begin", *tail, "read"]
    if required.get("cleanup") or "cleanup.begin" in stages:
        expected += ["cleanup.begin", "cleanup.done"]
        if "cleanup.done" not in stages:
            yield "cleanup_unconfirmed"
    if exceptional:
        expected.append("throw")
    read = "surviving" if exceptional else "read"
    if not required["gated"] and read in stages:
        exit_stage = "operation.error" if exceptional else "operation.done"
        if exit_stage not in stages[: stages.index(read)]:
            yield "read_before_exit"
    if (
        "cleanup.begin" in stages
        and read in stages
        and stages.index("cleanup.begin") < stages.index(read)
    ):
        yield "read_after_cleanup"
    if stages != expected:
        yield "incomplete_operation_order"
        return
    if "value" not in row or not typed_equal(row["value"], facts[read]):
        yield "snapshot_mismatch"
    if exceptional and (
        row["phase"] != "operation"
        or row["error"] != facts["operation.error"]["error"]
        or row["error"] != facts["throw"]
    ):
        yield "wrong_exception_source"


def assess_delivery(stdout, status, event, required):
    """Assess one already-executed, named probe against its frozen requirements.

    Retain all facts even if an operation was never reached or both reads agree.
    The wrapped work is chosen by the author. These events cannot establish
    source-level branch coverage, contract validity or a need for repair.
    """
    parse, rows = named_rows(event)
    trace = assess(
        stdout,
        rows,
        gated=required["gated"],
        consumed_at=required.get("min_consumed")
        if "control_item" in required
        else None,
        projection=required["projection"],
    )
    issues = trace["issues"]
    if "unverified_consumer" in required:
        issues.append("unverified_consumer")
    if status != "ok" or parse != "ok":
        issues.append(f"{status}/{parse}")
    if not required["operation"]:
        issues.append("unbound_operation")
    if required["owner"] and any(p["owner"] is None for p in trace["points"]):
        issues.append("untracked_owner")
    streams = []
    inputs = []
    for label in ("original", "transferred"):
        path = [p for p in trace["points"] if p["label"] == label]
        inputs.append(next((p["fact"] for p in path if p["stage"] == "input"), None))
        issues.extend(
            f"{label}:{reason}"
            for reason in _row_checks(path, rows.get(label), required)
        )
        streams.append([p["fact"] for p in path if p["stage"] == "consumed"])
    if "creation_order" in required:
        issues.extend(_creation_checks(inputs, required["creation_order"]))
    if "control_item" in required:
        n = required["min_consumed"]
        control, variant = streams
        if min(len(control), len(variant)) >= n:
            if not typed_equal(control[: n - 1], variant[: n - 1]):
                issues.append("changed_prefix")
            if "prefix_items" in required and not typed_equal(
                control[: n - 1], required["prefix_items"]
            ):
                issues.append("wrong_prefix")
            for name, stream in (("control_item", control), ("variant_item", variant)):
                if name in required and not typed_equal(stream[n - 1], required[name]):
                    issues.append("wrong_" + name)
    if issues:
        trace["strength"] = "partial" if trace["points"] else "none"
    return dict(trace, reached=not issues, observation_only=True, requirements=required)
