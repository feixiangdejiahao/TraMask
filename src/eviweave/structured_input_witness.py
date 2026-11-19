"""Witness a concrete CSS predicate from one observed input in another."""

import json
import re
from collections import Counter, defaultdict
from functools import lru_cache
from hashlib import sha256
from itertools import combinations
from pathlib import PurePosixPath

import bs4
import soupsieve
import tinycss2
from bs4.builder._lxml import LXMLTreeBuilderForXML
from lxml import etree

from .anchors import STRINGS, SUFFIXES, _parser

STYLE = re.compile(rb"<(?:[\w.-]+:)?style\b")
CALLS = {"call", "call_expression"}
STATIC_PSEUDOS = {
    "not",
    "is",
    "where",
    "has",
    "root",
    "empty",
    "only-child",
    "first-child",
    "last-child",
    "first-of-type",
    "last-of-type",
    "only-of-type",
    "nth-child",
    "nth-last-child",
    "nth-of-type",
    "nth-last-of-type",
}
STYLE_NAMESPACES = {"http://www.w3.org/2000/svg", "http://www.w3.org/1999/xhtml"}


def walk(node):
    yield node
    for child in node.named_children:
        yield from walk(child)


def observed_calls(raw, suffix):
    parser = _parser(suffix)
    root = parser.parse(raw).root_node
    if root.has_error:
        return [], ["unparsed_host"]
    result, issues = [], []
    for node in walk(root):
        if node.type == "macro_invocation":
            obs = node.child_by_field_name("macro").text.decode()
            kind = obs.split("::")[-1]
            if kind not in {"assert_snapshot", "assert_eq", "assert"}:
                continue
            group = next(n for n in node.named_children if n.type == "token_tree")
            # Parsing the token tree as arguments separates the observed operand from expected values.
            prefix = b"fn witness(){ wrapper("
            wrapped = prefix + group.text[1:-1] + b");}"
            syntax = parser.parse(wrapped).root_node
            if syntax.has_error:
                issues.append("unparsed_assertion_arguments")
                continue
            args = next(n for n in walk(syntax) if n.type == "arguments").named_children
            if args:
                value = args[0]
                while value.type in {"try_expression", "parenthesized_expression"}:
                    value = value.named_children[0]
                if value.type in CALLS:
                    result.append(
                        (value, wrapped, group.start_byte + 1 - len(prefix), obs)
                    )
        elif node.type == "assert_statement":
            expr = node.named_children[0]
            operand = (
                expr.named_children[0] if expr.type == "comparison_operator" else expr
            )
            if operand.type in CALLS:
                result.append((operand, raw, 0, "assert"))
        elif node.type in CALLS:
            function = node.child_by_field_name("function")
            args = node.child_by_field_name("arguments")
            if args is None or function is None:
                continue
            name = function.text.decode()
            operands = args.named_children
            if (
                name in {"assert.Equal", "require.Equal"}
                and suffix == ".go"
                and len(operands) >= 3
            ):
                observed = operands[2]
            elif (
                name in {"expect", "assertThat"}
                and suffix not in {".rs", ".py", ".go"}
                and operands
            ):
                outer = node.parent
                if (
                    outer is None
                    or outer.type != "member_expression"
                    or not outer.child_by_field_name("property").text.startswith(b"to")
                ):
                    continue
                if (
                    outer.parent is None
                    or outer.parent.type not in CALLS
                    or outer.parent.child_by_field_name("function") != outer
                ):
                    continue
                observed = operands[0]
                name = outer.child_by_field_name("property").text.decode()
            elif (
                suffix == ".py"
                and name in {"self.assertEqual", "self.assertTrue"}
                and operands
            ):
                observed = operands[0]
            else:
                continue
            if observed.type in CALLS:
                result.append((observed, raw, 0, name))
    return result, issues


def fixtures(text, suffix):
    from .regions import _decode_literal

    raw = text.encode()
    if not STYLE.search(raw):
        return [], []
    if suffix not in SUFFIXES:
        return [], ["unsupported_host"]
    calls, issues = observed_calls(raw, suffix)
    rows = []
    for call, contents, offset, observation in calls:
        callee = call.child_by_field_name("function")
        if any(n.type in CALLS for n in walk(callee)):
            issues.append("method_operand_on_prior_call_result")
            continue
        args = call.child_by_field_name("arguments").named_children
        fields, documents = [], []
        for arg in args:
            value_node = arg
            while value_node.type in CALLS:
                inner = value_node.child_by_field_name("arguments").named_children
                if len(inner) != 1:
                    break
                value_node = inner[0]
            if value_node.type not in STRINGS:
                continue
            spelling = value_node.text
            if b"{" not in spelling and not STYLE.search(spelling):
                continue
            value, _, _, reason = _decode_literal(contents, value_node, suffix)
            if reason:
                issues.append(reason)
                continue
            if STYLE.search(value) and value.lstrip().startswith(b"<"):
                documents.append((value.decode(), value_node))
            elif value.lstrip().startswith(b"{"):
                try:
                    config = json.loads(value)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(config, dict):
                    fields.extend(config.keys())
        for xml, literal in documents:
            rows.append(
                {
                    "xml": xml,
                    "literal_range": [
                        offset + literal.start_byte,
                        offset + literal.end_byte,
                    ],
                    "call_range": [offset + call.start_byte, offset + call.end_byte],
                    "observation": observation,
                    "consumer": call.child_by_field_name("function").text.decode(),
                    "config_keys": sorted(fields),
                }
            )
    return rows, issues


class StrictXML(LXMLTreeBuilderForXML):
    def default_parser(self, encoding):
        return etree.XMLParser(
            target=self,
            recover=False,
            encoding=encoding,
            no_network=True,
            resolve_entities=False,
        )


def static_tokens(tokens):
    for i, t in enumerate(tokens):
        if t.type == "literal" and t.value == "|":
            return False
        if t.type == "literal" and t.value == ":" and (
            i + 1 == len(tokens)
            or getattr(
                tokens[i + 1],
                "lower_value",
                getattr(tokens[i + 1], "lower_name", ""),
            )
            not in STATIC_PSEUDOS
        ):
            return False
        if t.type == "function" and not static_tokens(t.arguments):
            return False
    return True


@lru_cache(maxsize=1024)
def selector(q):
    return soupsieve.compile(q)


def relation(owner, target):
    if owner is target:
        return "self"
    if owner is target.parent:
        return "parent"
    if any(owner is node for node in target.parents):
        return "ancestor"
    if target.parent is owner.parent:
        return (
            "adjacent_sibling"
            if target.find_previous_sibling() is owner
            else "other_sibling"
        )
    return "other"


def attribute_predicates(tokens):
    for i, token in enumerate(tokens):
        if (
            token.type == "literal"
            and token.value == "."
            and i + 1 < len(tokens)
            and tokens[i + 1].type == "ident"
        ):
            yield tinycss2.serialize(tokens[i : i + 2]), "class"
        elif token.type == "hash" and token.is_identifier:
            yield tinycss2.serialize([token]), "id"
        elif token.type == "[] block":
            parts = [
                v for v in token.content if v.type not in {"comment", "whitespace"}
            ]
            if parts and parts[0].type == "ident":
                yield tinycss2.serialize([token]), parts[0].value
        elif token.type == "function":
            yield from attribute_predicates(token.arguments)


def compound_ends(tokens):
    def boundary(t):
        return (
            t.type == "whitespace"
            or t.type == "literal"
            and t.value in {"+", "~", ">", ","}
        )

    for i, t in enumerate(tokens):
        if (
            t.type != "comment"
            and not boundary(t)
            and (i + 1 == len(tokens) or boundary(tokens[i + 1]))
        ):
            yield i + 1


class Document:
    def __init__(self, xml):
        self.tree = bs4.BeautifulSoup(
            xml.encode(), builder=StrictXML(), from_encoding="utf-8"
        )
        self.nodes = self.tree.find_all(True)
        self.indices = {id(n): i for i, n in enumerate(self.nodes)}
        self.rules, self.issues = [], []
        for tag in self.tree.find_all("style"):
            if (
                tag.namespace not in STYLE_NAMESPACES
                or tag.get("type", "text/css") != "text/css"
                or tag.get("media", "all").strip() not in {"", "all"}
            ):
                self.issues.append("unsupported_stylesheet_context")
                continue
            for rule in tinycss2.parse_stylesheet(
                tag.get_text(), skip_comments=True, skip_whitespace=True
            ):
                if rule.type != "qualified-rule" or not static_tokens(rule.prelude):
                    self.issues.append("unsupported_stylesheet_rule")
                    continue
                if not any(
                    v.type == "declaration"
                    for v in tinycss2.parse_declaration_list(rule.content)
                ):
                    self.issues.append("missing_css_declaration")
                    continue
                q = tinycss2.serialize(rule.prelude).strip()
                try:
                    selector(q)
                except (soupsieve.SelectorSyntaxError, NotImplementedError):
                    self.issues.append("unsupported_selector")
                    continue
                self.rules.append(q)
        self.rules = sorted(set(self.rules))

    def matched(self, query):
        return {self.indices[id(t)] for t in selector(query).select(self.tree)}

    def donors(self):
        for q in self.rules:
            before = self.matched(q)
            if not before:
                continue
            for predicate, name in sorted(
                set(attribute_predicates(tinycss2.parse_component_value_list(q)))
            ):
                for node in selector(predicate).select(self.tree):
                    if name not in node.attrs:
                        continue
                    value = node.attrs.pop(name)
                    removed = before - self.matched(q)
                    node.attrs[name] = value
                    for subject in sorted(removed):
                        yield {
                            "query": q,
                            "predicate": predicate,
                            "name": name,
                            "value": value,
                            "owner": self.indices[id(node)],
                            "subject": subject,
                            "relation": relation(node, self.nodes[subject]),
                        }

    def contrasts(self):
        for q in self.rules:
            selected = self.matched(q)
            for base in self.nodes:
                groups = defaultdict(list)
                for node in base.find_all(recursive=False):
                    contents = {self.indices[id(n)] for n in node.find_all(True)}
                    if contents:
                        groups[(node.namespace, node.name)].append(
                            (self.indices[id(node)], contents)
                        )
                for siblings in groups.values():
                    for first, second in combinations(siblings, 2):
                        for (a, left), (b, right) in [(first, second), (second, first)]:
                            subjects = selected & left
                            if subjects and not (selected & (right | {b})):
                                for s in sorted(subjects):
                                    yield q, a, b, s, right | {b}

    def transfers(self, contrasts, predicate, name, value):
        for query, branch, control, subject, control_nodes in contrasts:
            parts = tinycss2.parse_component_value_list(query)
            path = [self.nodes[subject]]
            while path[-1] is not self.nodes[branch]:
                path.append(path[-1].parent)
            for split in compound_ends(parts):
                refined = (
                    tinycss2.serialize(parts[:split])
                    + predicate
                    + tinycss2.serialize(parts[split:])
                )
                for owner in path:
                    # No overwrite of an existing attribute; the only change is B's value.
                    if name in owner.attrs:
                        continue
                    before = self.matched(refined)
                    if subject in before:
                        continue
                    owner.attrs[name] = value
                    after = self.matched(refined)
                    del owner.attrs[name]
                    if subject in after and not (after & control_nodes):
                        yield {
                            "query": query,
                            "refined": refined,
                            "branch": branch,
                            "control": control,
                            "owner": self.indices[id(owner)],
                            "subject": subject,
                            "relation": relation(owner, self.nodes[subject]),
                            "with_value": sorted(after),
                            "without_value": sorted(before),
                        }


def _transfer_witnesses(documents, entries, inventory, issues, counts):
    donors, anchors = defaultdict(list), {}
    for key, xml in documents.items():
        try:
            doc = Document(xml)
        except (etree.XMLSyntaxError, bs4.ParserRejectedMarkup) as error:
            issues.append({"doc": key, "reason": str(error)})
            continue
        if doc.issues:
            issues.append({"doc": key, "reasons": doc.issues})
        for witness in doc.donors():
            signature = witness["predicate"], witness["name"], witness["value"]
            donors[signature].extend((entry, key, witness) for entry in entries[key])
        if any(row["role"] == "agent" for row in entries[key]):
            contrasts = list(doc.contrasts())
            if contrasts:
                anchors[key] = doc, contrasts
    counts.update(anchor_documents=len(anchors), donor_predicate_values=len(donors))

    valid = {p["id"] for p in inventory}
    eligible = {p["id"] for p in inventory if p["agent_eligible"]}
    pairs = defaultdict(dict)
    for akey, (doc, contrasts) in anchors.items():
        hosts = [
            row
            for row in entries[akey]
            if row["role"] == "agent" and row["program"] in eligible
        ]
        if not hosts:
            continue
        for signature, examples in donors.items():
            for transfer in doc.transfers(contrasts, *signature):
                for host in hosts:
                    a = host["program"]
                    for donor, bkey, witness in examples:
                        b = donor["program"]
                        if a == b or akey == bkey or b not in valid:
                            continue
                        cell = (
                            host["consumer"],
                            tuple(host["config_keys"]),
                            transfer["relation"],
                            witness["relation"],
                        )
                        if cell not in pairs[a, b]:
                            pairs[a, b][cell] = {
                                "A": host,
                                "A_doc": akey,
                                "transfer": transfer,
                                "B": donor,
                                "B_doc": bkey,
                                "donor": witness,
                            }
    return pairs


def style_attribute_offers(agents, repository, inventory, material_bytes):
    """Find observed CSS attribute transfers and retain witnesses for every eligible pair."""
    counts, issues, sizes = Counter(), [], {}
    documents, entries = {}, defaultdict(list)
    for role, programs in (("agent", agents), ("repo", repository)):
        counts[role] = len(programs)
        for program in programs:
            if not STYLE.search(program["text"].encode()):
                continue
            counts[role + "_style_marker"] += 1
            found, problems = fixtures(
                program["text"], PurePosixPath(program["path"]).suffix
            )
            if not found and not problems:
                problems = ["no_observed_call_with_xml_stylesheet_actual"]
            if problems:
                issues.append(
                    {
                        "role": role,
                        "program": program["id"],
                        "reasons": sorted(set(problems)),
                    }
                )
            if found:
                counts[role + "_with_observed_input"] += 1
                sizes[program["id"]] = material_bytes(program)
            for row in found:
                xml = row.pop("xml")
                key = sha256(xml.encode()).hexdigest()
                documents[key] = xml
                entries[key].append(dict(row, role=role, program=program["id"]))

    pairs = _transfer_witnesses(documents, entries, inventory, issues, counts)
    ranked, covered, used = [], set(), set()
    while len(ranked) < 10:
        best = None
        for (a, b), evidence in pairs.items():
            fresh = evidence.keys() - covered
            if fresh and b not in used:
                order = (
                    -len(fresh),
                    min(len(cell[1]) for cell in fresh),
                    sizes[a] + sizes[b],
                    a,
                    b,
                )
                if best is None or order < best[0]:
                    best = order, fresh
        if best is None:
            break
        (_, _, _, a, b), fresh = best
        ranked.append(
            {
                "A": a,
                "B": b,
                "rank": len(ranked) + 1,
                "witnesses": [
                    {"cell": cell, "evidence": pairs[a, b][cell]}
                    for cell in sorted(fresh)
                ],
            }
        )
        covered.update(fresh)
        used.add(b)
    counts.update(
        distinct_documents=len(documents),
        pre_greedy_pairs=len(pairs),
        branch_size=len(ranked),
    )
    return ranked, {
        "counts": dict(counts),
        "issues": issues,
        "fixtures": {"entries": dict(entries), "xml": documents},
        "candidates": [
            {
                "A": a,
                "B": b,
                "cells": [
                    {"cell": cell, "evidence": witness}
                    for cell, witness in sorted(cells.items())
                ],
            }
            for (a, b), cells in sorted(pairs.items())
        ],
    }
