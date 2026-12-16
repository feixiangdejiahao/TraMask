"""Write independent probe programs while the whole trajectory is still visible."""

from .grounded import trajectory_material
from .observation_table import compile_body
from .usage_projection import project_imports

PROGRAM = """Write small table-driven regression tests of the public request. Look for combination gaps: two behaviors that agree on the developer's examples but differ on a legitimate use. The implementation may be correct. Collect observations only.

Read the linked P examples as partial tests. Keep a working public operation and its most informative read from one side. Transfer an input, context or event from the other side to that exact read. Check the actual code, skip incidental links and borrow missing facts across pairs. Preserve the simplest original inputs, especially ones from disputed checks C. A private example can supply the input for a public caller. The request can justify unseen cases.

At that read, what smallest change would expose an incomplete implementation? Look at the deciding branch. Choose concrete inputs on which it matters. Separate choices always made together. Require independently tested conditions on the same subject in ONE operation. Try an omitted or partial input and observe the whole result. For transitions retain the same live handle across a change and invoke the observer anew at first use. Keep natural bindings and automatic effects. Record actual side effects even on failure.

Write each comparison immediately. Aim for six to eight short tables covering distinct unresolved effects, including ordinary clients and small clauses. Ten at most. No bug inventory, predictions, assertions, test declarations, test imports or unbounded waits. Use only APIs in base or explicitly requested.

Each table is one program. Give inputs as an array of 2 to 5 small JSON values or objects, including a control and a distinguishing input. The harness calls your SAME function once per input x, records the input and return value, catches errors and continues. Do not write a loop over inputs or construct rows. Recreate the setup inside each call. Put top-level imports only in imports. In body write only unindented function statements. Call stage('operation') immediately before the target action, and return a compact JSON-safe observation. Use JSON newline escapes for code.

Output one JSON object only. Name the source and effect briefly in interaction.
{"selected":[{"interaction":"P1.A + P2.B, change and read","inputs":[0,1],"imports":"","body":"..."}]}"""


def design_input(task, evidence, destination, paths):
    material = trajectory_material(task, evidence)
    imports = project_imports(destination, paths, material, budget=4800)
    parts = [material, f"TEST FILE {destination}", imports]
    if task["internal_symbols"]:
        parts.append(
            "Internal only. Do NOT import these names. Exercise their effects through an existing public caller.\n"
            + ", ".join(task["internal_symbols"])
        )
    signature = (
        "Python statements only. x and stage are provided. Use asyncio.run for coroutines."
        if destination.endswith(".py")
        else "JS/TS statements only. x and stage are provided. Use await for promises."
    )
    return (
        PROGRAM + "\n" + signature + " Return a value on every normal path.",
        "\n\n".join(parts),
    )


def experiments(reply, destination):
    """Bind the ten slots in model order before any execution, including invalid code."""
    items = []
    for rank, row in enumerate(reply["selected"][:10], 1):
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("inputs"), list)
            or not row["inputs"]
            or not isinstance(row.get("imports"), str)
            or not all(
                isinstance(row.get(k), str) and row[k].strip()
                for k in ("interaction", "body")
            )
        ):
            items.append(
                {"rank": rank, "invalid": "missing interaction, inputs or code"}
            )
            continue
        items.append(
            {
                "rank": rank,
                "probe": {
                    "test_id": f"comparison_{rank}",
                    "tested_interaction": row["interaction"],
                    "imports": row["imports"],
                    "body": compile_body(destination, row["inputs"], row["body"]),
                },
            }
        )
    return items
