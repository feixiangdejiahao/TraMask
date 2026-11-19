"""Lossless source display for a single material-selection request.

Equal text is displayed once. Programs, source versions and allowed attachments
remain separate; a document reference is not an alternative material endpoint.
"""


def material_catalog(programs, sources):
    versions = {source: f'V{i:05d}' for i, source in enumerate(sorted(sources))}
    documents, document_ids, catalog, identities = {}, {}, [], {}
    for index, program in enumerate(programs):
        alias = f'P{index:05d}'
        identities[alias] = program['id']
        sections = []
        pieces = [{'source': program['source'], 'ranges': program['ranges']}, *program['parts']]
        for part_index, part in enumerate(pieces):
            source = sources[part['source']]
            raw = source['text'].encode()
            fragments, texts = [], []
            for start, end in part['ranges']:
                text = raw[start:end].decode()
                if text not in document_ids:
                    document_ids[text] = f'D{len(documents):05d}'
                    documents[document_ids[text]] = text
                fragments.append(document_ids[text])
                texts.append(text)
            if part_index == 0:
                assert '\n'.join(texts) == program['text'], 'Primary source version must reproduce the program'
            sections.append({'section': 'primary' if part_index == 0 else f'part:{part_index - 1}',
                             'version': versions[part['source']], 'path': source['path'],
                             'fragments': fragments})
        catalog.append({'id': alias, 'eligible_A': program['agent_eligible'],
                        'name': program['name'], 'sections': sections})
    return {'programs': catalog, 'documents': documents}, identities
