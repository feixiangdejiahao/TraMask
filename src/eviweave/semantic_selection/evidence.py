"""Evidence gathered and joined within one source-backed combination search."""

from collections import defaultdict
from pathlib import Path

from eviweave.material_io import content_digest, material_bytes
from eviweave.source_return_ports import _ReturnIndex

from . import embedded_go_handoff as embedded
from . import go_classifier_contrast as classifier
from . import observed_equal_inputs, schema_slot_search
from .duration_relation import payload
from .embedded_go_transfer import transfer_options
from .go_compiler_views import compiler_views


class SemanticEvidence:
    """Keep the manifest's historical witnesses bound to the pairs and sources they explain."""

    def __init__(self):
        self.classifier_provenance = []
        self.native_programs = {}
        self.native_receipts = {}
        self.manifest_path = None

    def bind_manifest(self, path, manifest):
        """Read compiler witnesses before historical test dependency closure is built."""
        self.manifest_path = path
        self.versions = manifest["source_versions"]
        views, receipts = compiler_views(path, manifest)
        self.classifier_provenance = [
            (row, classifier.stdout_record(Path(row["trace_path"]), row["runner"]))
            for row in receipts
        ]
        self.extra_sources, programs, self.native_receipts = embedded.recover_native(path, manifest)
        self.native_programs = {p["id"]: p for p in programs}
        return views

    def add_native_programs(self, material, submitted):
        """Include recorded go run programs and their embedded files in the same inventory."""
        programs, sources = material["agent"]["programs"], material["sources"]
        assert not ({p["id"] for p in programs} & self.native_programs.keys())
        programs.extend(self.native_programs.values())
        sources.update(self.extra_sources)
        self.sources = sources
        if self.native_programs:
            self.return_index = _ReturnIndex(sources, submitted)


class EvidenceSearch:
    """Relations and pair indices for one search over the recovered evidence."""

    def __init__(self, evidence):
        self.evidence = evidence
        self.classifier_links = None
        self.embedded_links = {}
        self.embedded_roots = {}
        self.schema_transfers = defaultdict(lambda: defaultdict(dict))

    def admit_embedded(self, programs, analyses, pairs):
        if not self.evidence.native_receipts:
            return
        present = {(p["a"], p["b"]) for p in pairs}
        native_indices = {
            i: self.evidence.native_receipts[p["id"]] for i, p in enumerate(programs)
            if p["id"] in self.evidence.native_receipts
        }
        for b, program in enumerate(programs):
            if not program["path"].endswith(".go") or "MapFS" not in program["text"]:
                continue
            guests = list(embedded.virtual_guests(program, self.evidence.return_index))
            for a, receipts in native_indices.items():
                for guest in guests:
                    for native in receipts:
                        files = embedded._compatible(native, guest)
                        if not files:
                            continue
                        key = programs[a]["id"], program["id"]
                        self.embedded_links.setdefault(key, []).append({
                            "native": native, "guest": guest, "joined_files": files,
                        })
                        if (a, b) in present:
                            continue
                        common = analyses[a]["operations"].keys() & analyses[b]["operations"].keys()
                        pairs.append({
                            "a": a, "b": b, "common": sorted(common),
                            "bytes": material_bytes(programs[a]) + material_bytes(program),
                        })
                        present.add((a, b))

    def embedded_relations(self, programs, pairs, projection):
        relations = defaultdict(list)
        if not self.embedded_links:
            return relations
        for i, pair in enumerate(pairs):
            a, b = pair["a"], pair["b"]
            key = programs[a]["id"], programs[b]["id"]
            for link in self.embedded_links.get(key, ()):
                native = link["native"]
                roots = list(embedded._root(programs[a], projection["programs"][a], native))
                for target, receipt in roots:
                    atom = ("embedded_file_observation", "Go", "embed.FS", "source_directory_glob", target)
                    relations[i].append({
                        "target": target, "port": "observed_output", "atom": atom,
                        "receipt": {**link, "native_root": receipt},
                    })
                if roots:
                    row = {**link, "native_roots": roots, "file_source": native["file_source"]}
                    previous = self.embedded_roots.setdefault(key, [])
                    if row not in previous:
                        previous.append(row)
        return relations

    def classifier_relations(self, programs, agents, pairs, projection):
        if not self.evidence.classifier_provenance:
            return {}
        if self.classifier_links is None:
            self.classifier_links = classifier.class_links(
                programs, set(agents), pairs, self.evidence.sources, self.evidence.classifier_provenance,
            )
        return classifier.ranking_relations(programs, pairs, projection, self.classifier_links)

    def schema_links(self, programs, pairs, sources, submitted):
        return schema_slot_search.links(
            programs, pairs, sources, submitted, {}, self.schema_transfers,
        )

    def publish_guests(self, groups, programs, authored, sources, submitted):
        if self.schema_transfers:
            options = []
            for row, anchored, closed in schema_slot_search.distinct_offers(self.schema_transfers):
                programs[anchored["id"]] = anchored
                programs[closed["id"]] = closed
                options.append(row)
            groups[schema_slot_search.ORIGIN] = options
        if self.evidence.manifest_path is not None:
            material = {"agent": {"programs": authored}, "sources": sources, "submitted": submitted}
            offers, known_sources, _ = observed_equal_inputs.proposals(self.evidence.manifest_path, self.evidence.versions, material)
            publish_equal_inputs(offers, known_sources, groups, programs, sources)

    def embedded_options(self, authored, repository):
        if not self.embedded_roots:
            return [], {}, {}
        return transfer_options(self.embedded_roots, self.evidence.native_programs, authored, repository)


def publish_equal_inputs(offers, known_sources, groups, programs, sources):
    """Retain every distinct source closure when a donor admits several substitutions."""
    if not offers:
        return
    variants = defaultdict(set)
    closed = []
    for offer in offers:
        a, b = payload(offer)
        digest = content_digest(b)
        variants[b["id"]].add(digest)
        closed.append((a, b, digest, offer["proof"]))
    alternatives = []
    for a, b, digest, proof in closed:
        if len(variants[b["id"]]) > 1 or (b["id"] in programs and programs[b["id"]] != b):
            b = {**b, "id": digest}
        for part in b["parts"]:
            if part["source"] not in sources:
                sources[part["source"]] = known_sources[part["source"]]
        programs[a["id"]] = a
        programs[b["id"]] = b
        alternatives.append({"A": a["id"], "B": b["id"], "observation_transfer": proof})
    groups[observed_equal_inputs.ORIGIN] = alternatives
