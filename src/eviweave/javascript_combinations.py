"""Find validation complements through JavaScript/TypeScript source bindings."""

import json
import re
import subprocess

from .javascript_declarations import (
    RECOVER_DECLARATIONS,
    declaration_material,
    focused_declarations,
)
from .js_public_identity import SUFFIXES
from .material_io import material_bytes
from .normalized_literal_transfer import changed_normalizations, literal_transfer_pairs
from .sibling_default_calls import default_crossings
from .source_task_entries import _changed_lines
from .test_double_shapes import double_shape_offers

ELIGIBLE = re.compile(r"\.[cm]?[jt]sx?$")


def javascript_combinations(
    agents, repository, inventory, sources, submitted, patch, *, typescript=None
):
    eligible = [
        p for p in inventory if p["agent_eligible"] and ELIGIBLE.search(p["path"])
    ]
    changed_js = any(path.endswith(SUFFIXES) for path in _changed_lines(patch))
    targets = changed_normalizations(sources, submitted, patch) if changed_js else set()
    authored = {p["id"]: p for p in agents}
    results, evidence = {}, {}
    if eligible:
        caller_sources = {p["source"] for p in eligible}
        source_input = {
            sid: {key: source[key] for key in ("path", "sha256", "text")}
            for sid, source in sources.items()
            if sid in caller_sources
            or (
                ELIGIBLE.search(source["path"])
                and submitted.get(source["path"]) == source["sha256"]
            )
        }
        command = ["node", RECOVER_DECLARATIONS]
        if typescript is not None:
            command.append(typescript.resolve(strict=True))
        request = {
            "sources": source_input,
            "submitted": submitted,
            "inventory": [
                {key: p[key] for key in ("id", "source", "body_range")}
                for p in eligible
            ],
        }
        result = subprocess.run(
            command,
            check=True,
            input=json.dumps(request, ensure_ascii=False),
            text=True,
            encoding="utf-8",
            stdout=subprocess.PIPE,
        )
        recovery = json.loads(result.stdout)
        closures = {row["id"]: row for row in recovery["materials"]}
        evidence["unresolved_declarations"] = recovery["unresolved"]
        declarations, siblings = {}, []
        packets, declaration_trees, sibling_trees = {}, {}, {}
        for link in recovery["links"]:
            pieces = focused_declarations(
                link, closures[link["B"]], sources, declaration_trees
            )
            if pieces:
                packet = declaration_material(
                    pieces, link["owner_source"], link["owner"], sources
                )
                packets[packet["id"]] = packet
                entry = declarations.setdefault(
                    (link["A"], packet["id"]),
                    {"A": link["A"], "B": packet["id"], "bindings": []},
                )
                entry["bindings"].append({k: v for k, v in link.items() if k not in {"A", "B"}})
            siblings.extend(default_crossings(link, sources, sibling_trees))
        if declarations:
            # Source connectivity qualifies the pair. It does not supply a separate score.
            results["declared_member"] = (
                list(declarations.values()),
                {**authored, **packets},
            )

        for row in siblings:
            source = row["default_source"]
            packet = declaration_material(
                [{"source": source["source"], "ranges": [source["range"]]}],
                source["source"],
                source["name"],
                sources,
                "method_with_default",
            )
            packets[packet["id"]] = packet
            row["B"] = packet["id"]
        doubles = list(double_shape_offers(agents, sources, submitted, patch))
        for row in doubles:
            source = row["provider_source"]
            packet = declaration_material(
                [{"source": source, "ranges": row["ranges"]}],
                source,
                row["class"],
                sources,
                "test_double_shape_provider",
            )
            packets[packet["id"]] = packet
            row["B"] = packet["id"]
        qualified = {
            a: {**p, "agent_eligible": True, "agent_carrier_ids": p["carrier_ids"]}
            for a, p in authored.items()
        }
        for origin, hits, fields in (
            ("default_contrast", siblings, ("B", "sibling", "observer")),
            (
                "test_double",
                doubles,
                (
                    "provider_source",
                    "consumer_class",
                    "consumer",
                    "slot",
                    "operation",
                    "field",
                ),
            ),
        ):
            evidence[origin] = hits
            by_relation = {}
            for hit in sorted(
                hits,
                key=lambda row: (
                    material_bytes(authored[row["A"]])
                    + material_bytes(packets[row["B"]]),
                    row["A"],
                    row["B"],
                ),
            ):
                by_relation.setdefault(tuple(hit[key] for key in fields), hit)
            if by_relation:
                results[origin] = (list(by_relation.values()), {**qualified, **packets})

    if targets:
        pairs = literal_transfer_pairs(agents, repository, sources, submitted, targets)
        pool = {p["id"]: p for p in repository}
        pool.update(
            {
                a: {**p, "agent_eligible": True, "agent_carrier_ids": p["carrier_ids"]}
                for a, p in authored.items()
            }
        )
        by_relation = {}
        for aid, bid, *relation in sorted(
            pairs,
            key=lambda row: (sum(material_bytes(pool[key]) for key in row[:2]), row),
        ):
            option, before, after, token, normalization = relation
            by_relation.setdefault(
                tuple(relation),
                {"A": aid, "B": bid, "option": option, "before": before,
                 "after": after, "token": token, "normalization": normalization},
            )
        evidence["spelling_contrast"] = pairs
        if by_relation:
            results["spelling_contrast"] = (list(by_relation.values()), pool)
    return results, evidence
