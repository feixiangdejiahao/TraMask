"""Lexical retrieval of concrete material, using standard BM25 defaults."""
from collections import Counter, defaultdict
import math
import re


def words(text):
    for token in re.findall(r'[A-Za-z_][A-Za-z_0-9]*|[0-9]+', text):
        yield token.lower()
        yield from (word for word in re.sub(r'([a-z0-9])([A-Z])', r'\1 \2', token)
                    .replace('_', ' ').lower().split() if word != token.lower())


def material_index(programs, sources):
    postings, lengths = defaultdict(dict), {}
    for program in programs:
        texts = [program['path'], program['name'], program['text']]
        for part in program['parts']:
            raw = sources[part['source']]['text'].encode()
            texts.extend(raw[a:b].decode() for a, b in part['ranges'])
        counts = Counter(words('\n'.join(texts)))
        lengths[program['id']] = sum(counts.values())
        for token, count in counts.items():
            postings[token][program['id']] = count
    return {'postings': dict(postings), 'lengths': lengths,
            'average_length': sum(lengths.values()) / len(lengths)}


def retrieve(index, query, allowed, *, limit=8):
    scores, count = defaultdict(float), len(index['lengths'])
    for token in sorted(set(words(' '.join(query)))):
        posting = index['postings'].get(token, {})
        idf = math.log1p((count - len(posting) + .5) / (len(posting) + .5))
        for identity, frequency in posting.items():
            if identity in allowed:
                norm = index['lengths'][identity] / index['average_length']
                scores[identity] += idf * frequency * 2.2 / (frequency + 1.2 * (.25 + .75 * norm))
    return [{'id': identity, 'score': scores[identity]}
            for identity in sorted(scores, key=lambda i: (-scores[i], i))[:limit]]
