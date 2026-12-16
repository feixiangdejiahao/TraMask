from ..material_io import content_digest as digest
from .port_flow import PortFlow, unique


def root_for(index, program):
    source = index.file(program["source"])
    if source.root.has_error:
        return None, {
            "reason": "material_source_parse_error",
            "source": program["source"],
            "path": program["path"],
        }
    roots = [
        d
        for d in source.declarations
        if d["kind"] == "callable"
        and [d["node"].start_byte, d["node"].end_byte] == program["body_range"]
    ]
    if program["kind"] == "direct_script" and not roots:
        roots = [
            d
            for d in source.declarations
            if d["kind"] == "callable"
            and not d["owner"]
            and d["name"] == "main"
            and source.package[1] == "main"
        ]
    if len(roots) != 1:
        return None, {
            "reason": "natural_material_callable_root_unresolved",
            "program": program["id"],
            "body_range": program["body_range"],
            "candidates": len(roots),
        }
    return roots[0], None


def query(program, index):
    index.material(program)
    root, issue = root_for(index, program)
    if issue:
        return {
            "program": program["id"],
            "status": "unknown",
            "unresolved": [issue],
            "rows": [],
            "origins": {},
        }
    before = len(index.unresolved)
    flow = PortFlow(index, formal_literals=True)
    flow.walk(root)
    return {
        "program": program["id"],
        "status": "queried",
        "root": index.receipt(root),
        "source_view": "original_primary_and_explicit_helper_parts_plus_submitted_production_query",
        "origins": flow.origins,
        "rows": flow.rows,
        "unresolved": unique(flow.unresolved + index.unresolved[before:]),
        "original_material_sha256": digest(program),
        "historical_execution_claim": False,
    }
