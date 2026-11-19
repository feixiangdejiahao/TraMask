"""Shared F views and material references for directed material search."""
import hashlib
from pathlib import Path, PurePosixPath

from .anchors import SUFFIXES, js_test_registration
from .artifacts import read_json
from .behavior_projection import ProjectionIndex, project_input
from .evidence import SourceGraph
from .history import step_contexts
from .material_entries import MaterialConnections
from .relational_alignment import digest
from .slice_behavior import execution_context, indexes, read_behavior_graph, source_behavior, write_behavior_graph
from .slicing import ContextProgram, TrajectorySlicer


def read_projections(out):
    """Read the shared projection table, retaining shared visible-domain objects."""
    out = Path(out)
    projections = read_behavior_graph(out / 'projections.json.gz')
    domains = read_behavior_graph(out / 'projection_domains.json.gz')
    for projection in projections.values():
        if projection['mode'] == 'program':
            domain = domains[projection.pop('domain_ref')]
            projection.update(nodes=domain['nodes'], identity=domain['identity'])
    return projections


class MaterialSlicePool:
    def __init__(self, data, out):
        self.data, self.out = data, Path(out)
        self.sources = {s['id']: s for s in data['sources']}
        self.slicer = TrajectorySlicer(data['manifest_path'], manifest=data['manifest'],
                                     trajectory=data['trajectory'])
        self.connections = MaterialConnections(data['materials'], data['actions'], root='/app')
        self.graphs, self.graph_references, self.projection_indices = {}, {}, {}
        self.saved_graphs = set()
        self.views, self.projections, self.entries = [], {}, []
        self.executions, self.documents, self.requests, self.episodes = {}, {}, {}, {}
        self.by_view = {}
        self.original_path = Path(data['manifest']['replay']) / 'inputs/trajectory.json'
        self.original = read_json(self.original_path)

    def _reference(self, material):
        return str(self.slicer.trajectory.path) + '#/materials/' + material

    def _graph(self, graph, origin, physical_digest):
        key = graph.source['path'], physical_digest
        if key not in self.graph_references:
            reference = 'graphs/' + str(len(self.graph_references)) + '.json.gz'
            self.graph_references[key] = reference
            self.graphs[reference] = {'graph': graph, 'origin': origin,
                                      'physical_sha256': physical_digest}
            self.projection_indices[reference] = ProjectionIndex(graph)
        return self.graph_references[key]

    def _roots(self, graph, spans):
        behavior, _ = indexes(graph)
        result = {}
        for start, end in spans:
            containing = [op for op in behavior.operations
                          if start <= op['expression_range'][0] and op['expression_range'][1] <= end
                          or op['expression_range'][0] <= start and end <= op['expression_range'][1]]
            calls = []
            for op in containing:
                if op['kind'] not in {'call', 'jsx_element'} or op['observation'] is not None:
                    continue
                ast = graph.root.descendant_for_byte_range(*[op['expression_range'][0], op['expression_range'][1]-1])
                if js_test_registration(graph.raw, ast) is not None:
                    continue
                if op['name'] in {'raises', 'assert_raises', 'fail', 'equal', 'notEqual', 'strictEqual', 'deepEqual'}:
                    continue
                calls.append(op)
            exact = [op for op in calls if tuple(op['expression_range']) == (start, end)]
            containers = [op for op in calls if op['expression_range'][0] <= start
                          and end <= op['expression_range'][1]]
            selected = exact or ([min(containers, key=lambda op: op['expression_range'][1] - op['expression_range'][0])]
                                 if containers else calls)
            # A matched JSX child is an operand of its enclosing input tree.
            # Keep those explicit constructors as roots too: a Patch may name
            # only a leaf while the transferable properties belong to a parent.
            jsx = [op for op in selected if op['kind'] == 'jsx_element']
            selected.extend(op for op in containing if op['kind'] == 'jsx_element'
                            and op not in selected and any(
                                op['statement'] == child['statement']
                                and op['expression_range'][0] <= child['expression_range'][0]
                                and child['expression_range'][1] <= op['expression_range'][1]
                                for child in jsx))
            if not selected:
                selected = [op for op in containing if op['kind'] in {'member_read', 'member_write',
                                                                      'subscript_read', 'subscript_write'}]
            if not selected:
                selected = [op for op in containing if op['observation'] is not None]
            criterion = graph.criterion(start, end)
            if selected:
                for op in selected:
                    result.setdefault(op['statement'], {'node': op['statement'], 'points': set(),
                                                         'operations': set()})
                    result[op['statement']]['points'].add(tuple(op['expression_range']))
                    result[op['statement']]['operations'].add(op['id'])
            elif criterion is not None:
                result.setdefault(criterion['node'], {'node': criterion['node'], 'points': set(), 'operations': set()})
                result[criterion['node']]['points'].add((start, end))
        return [{'node': node, 'points': [list(x) for x in sorted(row['points'])],
                 'operations': sorted(row['operations'])} for node, row in sorted(result.items())]

    def _document(self, identity):
        document = self.connections.documents[identity]
        self.documents[identity] = {k: v for k, v in document.items() if k != 'text'}
        return document['source']

    def _execution(self, execution):
        if execution not in self.executions:
            if execution not in self.slicer.execution_contexts:
                self.slicer.execution_contexts[execution] = execution_context(self.slicer.trajectory, execution)
            context = self.slicer.execution_contexts[execution]
            self.executions[execution] = {
                'execution': execution, 'cwd': context['cwd'],
                'inputs': [self._reference(m) for m in context['inputs']],
                'outputs': [self._reference(m) for m in context['outputs']],
                'basis': 'observed_execution_IO; operation_to_material_may_be_unresolved'}
        return 'executions.json.gz#/' + execution

    def _input(self, source, spans, mode, consumer_execution, issues=()):
        files = [{'source': source['id'], 'origin': source['origin'], 'path': source['path'],
                  'ranges': [list(span) for span in spans], 'nodes': [], 'graph': None}]
        identity = digest([source['id'], spans, mode, consumer_execution])
        if identity not in self.by_view:
            owners = set(source['creators'])
            if consumer_execution is not None:
                owners.add(self.slicer.trajectory.events[consumer_execution]['action'])
            projection_id = 'P' + digest([identity, 'source_input'])
            input_context = source['context'] if consumer_execution is None else consumer_execution
            projections = [project_input({**source, 'context': input_context}, span, view_id=projection_id)
                           for span in spans]
            # Each input range has a separate source address but shares one view.
            projection_ids = []
            for number, projection in enumerate(projections):
                key = projection_id + ':' + str(number)
                projection['id'] = key
                self.projections[key] = projection
                projection_ids.append(key)
            view = {'id': identity, 'mode': mode, 'source': source['id'], 'files': files,
                    'execution': consumer_execution, 'projections': projection_ids,
                    'source_context': source['context'],
                    'attachments': [{'source': self._document(document), 'relation': 'input_action_context', 'via': action}
                                    for action in sorted(owners) for document in sorted(self.connections.by_action[action])],
                    'issues': list(issues), 'actions': sorted(owners),
                    'step_contexts': step_contexts(self.original_path, sorted(owners), trajectory=self.original)}
            if consumer_execution is not None:
                view['execution_context_ref'] = self._execution(consumer_execution)
            self.views.append(view)
            self.by_view[identity] = view
        return {'view': identity, 'projections': self.by_view[identity]['projections'],
                'materials': ['view:' + identity]}

    def _save_view(self, source, root_graph, ports, row, reader_execution=None):
        original = row['view']
        if original['mode'] == 'source_input':
            return self._input(source, [[0, len(source['raw'])]], 'source_input', original['execution'])
        files, source_views, owners = [], [], set(source['creators'])
        execution = original['execution']
        if execution is not None:
            owners.add(self.slicer.trajectory.events[execution]['action'])
        if reader_execution is not None:
            owners.add(self.slicer.trajectory.events[reader_execution]['action'])
        if 'files' in original:
            for file in original['files']:
                material = file['material']
                info = self.slicer.trajectory.materials[material]
                graph = self.slicer.cache[info['path'], info['sha256']]
                origin = {'source': self._reference(material)}
                logical = self.data['version_sources'].get((info['path'], info['sha256']), origin['source'])
                reference = self._graph(graph, origin, info['sha256'])
                nodes = sorted(set(file['nodes'] + file['context_nodes']))
                files.append({'source': logical, 'origin': origin, 'path': file['path'],
                              'ranges': file['ranges'], 'nodes': nodes, 'graph': reference,
                              'material': material, 'binding': file['binding']})
                source_views.append((graph, file['ranges']))
        else:
            static = original['static_slice']
            physical = hashlib.sha256(source['raw']).hexdigest()
            reference = self._graph(root_graph, source['origin'], physical)
            nodes = sorted(set(static['nodes'] + static['context_nodes']))
            files.append({'source': source['id'], 'origin': source['origin'], 'path': source['path'],
                          'ranges': static['ranges'], 'nodes': nodes, 'graph': reference,
                          'binding': 'recorded_source_without_observed_consumer'})
            source_views.append((root_graph, static['ranges']))
        links = self.connections.links(source_views, actions=owners)
        attachments = [{'source': self._document(link['material']),
                        'relation': link['relation'], 'via': link['via']} for link in links]
        for link in original.get('material_links', []):
            attachments.extend({'source': self._reference(material), 'relation': link['certainty'],
                                'via': {'operation': link['operation'], 'port': link['port']}}
                               for material in link['candidates'])
        context = execution if execution is not None else {
            'basis': original.get('basis', original.get('reason', 'static_snapshot')),
            'material': original.get('material'), 'reader_execution': reader_execution}
        identity = digest([files, context, attachments])
        if identity not in self.by_view:
            view = {'id': identity, 'mode': original['mode'], 'source': source['id'],
                    'files': files, 'execution': execution, 'reader_execution': reader_execution,
                    'context': context, 'attachments': attachments, 'actions': sorted(owners),
                    'step_contexts': step_contexts(self.original_path, sorted(owners), trajectory=self.original),
                    'projections': [], 'unresolved': original['unresolved'],
                    'calls': original['calls'], 'state_dependencies': original['state_dependencies'],
                    'version_alternatives': original['version_alternatives'],
                    'program_entries': original['entries']}
            criterion = original.get('trajectory_criterion', {
                'seeds': [reader_execution] if reader_execution is not None else sorted(owners),
                'inputs': [file['material'] for file in original.get('files', [])]})
            episode = digest(criterion)
            self.episodes[episode] = criterion
            view['trajectory_criterion_ref'] = 'episodes.json.gz#/' + episode
            if execution is not None:
                view['execution_context_ref'] = self._execution(execution)
            self.views.append(view)
            self.by_view[identity] = view
        view = self.by_view[identity]
        wanted_ranges = {tuple(point) for port in ports if port['node'] in row['group']['matches']
                         for point in port['points']}
        projection_ids = []
        for file in files:
            graph = self.graphs[file['graph']]['graph']
            index = self.projection_indices[file['graph']]
            # Criterion operation IDs were produced by the same cached graph;
            # cross-file helpers are dependencies, not new independent roots.
            roots = [operation['id'] for operation in index.operations.values()
                     if graph.raw == root_graph.raw and tuple(operation['expression_range']) in wanted_ranges
                     and operation['statement'] in file['nodes']]
            for operation in roots:
                key = 'P' + digest([identity, file['graph'], operation])
                if key not in self.projections:
                    projection = index.project(file['nodes'], operation, view_id=key, context=context)
                    projection.update(graph=file['graph'], material_source=file['source'])
                    self.projections[key] = projection
                if key not in view['projections']:
                    view['projections'].append(key)
                projection_ids.append(key)
        return {'view': identity, 'projections': projection_ids, 'materials': ['view:' + identity]}

    def slice(self, source_id, spans, *, source_input=False, consumer_execution=None):
        spans = sorted({tuple(span) for span in spans})
        key = source_id, tuple(spans), source_input, consumer_execution
        if key in self.requests:
            return self.requests[key]
        source = self.sources[source_id]
        entries = []
        for start, end in spans:
            entry = {'id': len(self.entries), 'source': source_id, 'start': start, 'end': end,
                     'kind': 'source_input' if source_input else 'program', 'status': 'pending', 'view_ids': []}
            self.entries.append(entry)
            entries.append(entry)
        if source_input or PurePosixPath(source['path']).suffix not in SUFFIXES:
            rows = [self._input(source, spans, 'source_input' if source_input else 'data', consumer_execution)]
            for entry in entries:
                entry.update(status='input_material' if source_input else 'data_material', view_ids=[r['view'] for r in rows])
        else:
            raw_digest = hashlib.sha256(source['raw']).hexdigest()
            origin = source['origin']
            command = 'inline' in origin or 'write' in origin
            excerpt = source['kind'] == 'recorded_source_excerpt'
            if command or excerpt:
                graph_key = source['path'], raw_digest
                if graph_key not in self.slicer.cache:
                    self.slicer.cache[graph_key] = SourceGraph({'id': source_id, 'path': source['path'], 'raw': source['raw']})
                graph = self.slicer.cache[graph_key]
                references = ([] if excerpt else self.slicer.command_references(
                    {**origin, 'path': source['path']}, raw_digest))
            else:
                path, physical_digest, raw = self.slicer.source(origin['source'])
                graph_key = path, physical_digest
                if graph_key not in self.slicer.cache:
                    self.slicer.cache[graph_key] = SourceGraph({'id': source_id, 'path': path, 'raw': raw})
                graph = self.slicer.cache[graph_key]
                references = [origin['source']]
            self._graph(graph, origin, graph_key[1])
            if graph.issues:
                rows = [self._input(source, spans, 'unparsed_program', consumer_execution, graph.issues)]
                for entry in entries:
                    entry.update(status='source_parse_error', view_ids=[r['view'] for r in rows], issues=graph.issues)
            else:
                ports = self._roots(graph, spans)
                unbound_harness = False
                if consumer_execution is not None:
                    context = self.slicer.trajectory.context(consumer_execution)
                    roots = [material for material in context['source_versions'].get(source['path'], [])
                             if self.slicer.trajectory.materials[material]['sha256'] == graph_key[1]]
                    unbound_harness = not roots
                    grouped = []
                    for material in roots:
                        program = ContextProgram(self.slicer.trajectory.materials, {**context, 'execution': None},
                                                 self.slicer.cache, self.slicer.program_source)
                        for row in program.grouped_slices(material, [p['node'] for p in ports]):
                            row['view'].update(source=source_id, mode='static_program', material=material,
                                               basis='static_harness_in_input_consumer_context')
                            grouped.append(row)
                elif references:
                    grouped = [row for reference in references for row in self.slicer.grouped_locations(reference, ports)]
                else:
                    grouped = self.slicer.static_groups(origin, graph, ports)
                rows = []
                for row in grouped:
                    execution = row['view']['execution']
                    if row['view']['mode'] == 'source_input':
                        material = row['view']['material']
                        context = self.slicer.trajectory.context(row['view']['consumer'])
                        context = {**context, 'execution': None}
                        program = ContextProgram(self.slicer.trajectory.materials, context,
                                                 self.slicer.cache, self.slicer.program_source)
                        for static in program.grouped_slices(material, [p['node'] for p in ports]):
                            static['view'].update(source=source_id, mode='static_program',
                                                  basis='static_dependencies_in_read_snapshot')
                            rows.append(self._save_view(source, graph, ports, static, reader_execution=execution))
                    else:
                        rows.append(self._save_view(source, graph, ports, row,
                                                    reader_execution=consumer_execution))
                for entry in entries:
                    criterion = graph.criterion(entry['start'], entry['end'])
                    entry.update(kind=criterion['kind'] if criterion is not None else 'unmapped',
                                 status='mapped' if rows else 'harness_version_not_in_consumer_context'
                                 if unbound_harness else 'criterion_not_mapped',
                                 view_ids=sorted({r['view'] for r in rows}))
                    entry['root_points'] = [point for port in ports for point in port['points']
                                            if entry['start'] <= point[0] and point[1] <= entry['end']
                                            or point[0] <= entry['start'] and entry['end'] <= point[1]]
                    if rows and not any(row['projections'] for row in rows):
                        entry['projection_issue'] = 'no_indexed_operation_at_criterion'
                    if criterion is not None:
                        entry['criterion'] = criterion
        for row in rows:
            row['entry_ids'] = [entry['id'] for entry in entries]
        self.requests[key] = rows
        return rows

    def comparison_inputs(self):
        sources, views = {}, []
        for reference, row in self.graphs.items():
            graph = row['graph']
            sources[reference] = graph, self.projection_indices[reference].behavior
        for identity, view in enumerate(self.views):
            for file in view['files']:
                if file['graph'] is None:
                    continue
                anchors = {(file['graph'], self.projections[p]['root']) for p in view['projections']
                           if self.projections[p]['mode'] == 'program' and self.projections[p]['graph'] == file['graph']}
                views.append({'id': identity, 'source': file['graph'], 'nodes': set(file['nodes']), 'anchors': anchors})
        return sources, views

    def save(self):
        for reference, row in self.graphs.items():
            if reference in self.saved_graphs:
                continue
            graph = row['graph']
            write_behavior_graph(self.out / reference, {
                'source': graph.source['id'], 'path': graph.source['path'], 'origin': row['origin'],
                'physical_sha256': row['physical_sha256'], 'syntax_sha256': hashlib.sha256(graph.raw).hexdigest(),
                'nodes': graph.export_nodes(), 'issues': graph.issues,
                'behavior': source_behavior(graph, [node['id'] for node in graph.nodes])})
            self.saved_graphs.add(reference)
        write_behavior_graph(self.out / 'views.json.gz', self.views)
        projections, domains, domain_ids = {}, {}, {}
        for key, projection in self.projections.items():
            if projection['mode'] != 'program':
                projections[key] = projection
                continue
            # The per-source ProjectionIndex shares these exact domain objects
            # across roots. Root-specific S/I/O roles and facts stay in each row.
            domain_key = projection['graph'], id(projection['nodes'])
            if domain_key not in domain_ids:
                identity = digest([projection['graph'], [n['id'] for n in projection['nodes']]])
                domain_ids[domain_key] = identity
                domains[identity] = {'graph': projection['graph'], 'nodes': projection['nodes'],
                                     'identity': projection['identity']}
            projections[key] = {name: value for name, value in projection.items() if name not in {'nodes', 'identity'}}
            projections[key]['domain_ref'] = domain_ids[domain_key]
        write_behavior_graph(self.out / 'projection_domains.json.gz', domains)
        write_behavior_graph(self.out / 'projections.json.gz', projections)
        write_behavior_graph(self.out / 'entries.json.gz', self.entries)
        write_behavior_graph(self.out / 'executions.json.gz', self.executions)
        write_behavior_graph(self.out / 'episodes.json.gz', self.episodes)
        write_behavior_graph(self.out / 'documents.json.gz', self.documents)
