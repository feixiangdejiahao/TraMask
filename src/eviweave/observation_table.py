"""Run the same observation on a sequence of JSON inputs in one native probe."""

import json
import re

from .probe import _indent_block


def compile_body(destination, inputs, body) -> str:
    """Embed a single-input function body in the slot's ordinary probe wrapper."""
    if str(destination).endswith(".py"):
        # A model may indent every statement. Match that suite's indentation
        # without stripping meaningful whitespace from multiline strings.
        first = re.search(r"^([ \t]*)[^\s#]", body, re.MULTILINE)
        indent = first.group(1) if first else ""
        return f"""from copy import deepcopy as _ew_copy
_ew_missing = object()

def _ew_observe(x, stage):
{_indent_block(body, 4)}
    {indent}return _ew_missing

_ew_rows = []
for _ew_input in {inputs!r}:
    _ew_row = {{"input": _ew_copy(_ew_input), "phase": "setup"}}
    def _ew_stage(phase):
        _ew_row["phase"] = phase
    try:
        _ew_value = _ew_observe(_ew_input, _ew_stage)
    except Exception as _ew_error:
        _ew_row["error"] = f"{{type(_ew_error).__name__}}: {{_ew_error}}"
    else:
        if _ew_value is _ew_missing:
            _ew_row["phase"] = "missing_return"
        else:
            _ew_row.update(phase="observed", value=_ew_ser(_ew_value))
    _ew_rows.append(_ew_row)
return {{"rows": _ew_rows}}"""

    # Decode each JSON input separately for the test and for its immutable record.
    encoded = [json.dumps(x, allow_nan=False, separators=(",", ":")) for x in inputs]
    return f"""const __ewMissing = Symbol();
async function __ewObserve(x, stage) {{
{_indent_block(body, 2, is_python=False)}
  return __ewMissing;
}}

const __ewRows = [];
for (const source of {json.dumps(encoded)}) {{
  const row = {{input: JSON.parse(source), phase: "setup"}};
  const argument = JSON.parse(source);
  let value;
  try {{
    value = await __ewObserve(argument, phase => {{ row.phase = phase; }});
  }} catch (error) {{
    row.error = String(error?.name ?? typeof error) + ": " + String(error?.message ?? error);
    __ewRows.push(row);
    continue;
  }}
  if (value === __ewMissing) {{
    row.phase = "missing_return";
  }} else {{
    row.phase = "observed";
    row.value = __ewSer(value, new Set());
  }}
  __ewRows.push(row);
}}
return {{rows: __ewRows}};"""
