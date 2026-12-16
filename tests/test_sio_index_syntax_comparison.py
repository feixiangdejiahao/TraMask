import importlib.util
from pathlib import Path

from eviweave import directed_index


spec = importlib.util.spec_from_file_location('index_comparison', Path(__file__).parents[1] / 'scripts/compare_sio_index_syntax.py')
comparison = importlib.util.module_from_spec(spec)
spec.loader.exec_module(comparison)


def test_generic_diagnostic_requires_an_actual_declared_parameter():
    code = b'''struct Concrete; struct Example<T>(T);
impl<T> Example<T> { fn transform(&self, input:T) -> T { input } }
fn ordinary(input:Concrete) -> Concrete { input }
'''
    source = {'id': 'historical-rust', 'path': '/app/old.rs', 'raw': code}
    generic = code.index(b'fn transform')
    concrete = code.index(b'fn ordinary')
    edges = [{'source': source['id'], 'field': 'owners', 'value': value, 'from': 'api',
              'basis': 'declaration_interface', 'start': start, 'end': code.index(b'}', start) + 1}
             for start, value in [(generic, 'T'), (generic, 'Concrete'), (concrete, 'Concrete')]]
    diagnostic = comparison.generic_expansions([source], edges, directed_index)
    assert diagnostic['expansion_edges'] == 1
    assert diagnostic['values'] == {'T': 1}
    assert diagnostic['examples'][0]['path'] == '/app/old.rs'


def test_hit_footprint_is_independent_of_duplicate_and_iteration_order():
    a = {'source': 'old-version', 'start': 5, 'end': 9, 'unit_start': 0, 'unit_end': 12,
         'kind': 'call', 'name': 'run'}
    b = {**a, 'source': 'temporary-script'}
    assert comparison.footprint([a, b, a]) == comparison.footprint([b, a])
    assert comparison.footprint([a]) != comparison.footprint([b])
