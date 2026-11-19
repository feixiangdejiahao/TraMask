from eviweave.operand_relations import operand_offers


def test_unrelated_identifier_spelling_does_not_supply_a_comparator_operand():
    compare_test = """package queue
import "testing"
func TestValueOrder(t *testing.T) {
    rows := []struct { left, right string }{{"1.0", "1.00"}}
    for _, row := range rows {
        result := compare(row.left, row.right)
        if result < 0 { t.Log(result) }
    }
}
"""
    inventory_test = """package inventory
import "testing"
func TestCache(t *testing.T) { t.Log(cacheNode("0001")) }
"""
    host = {"id": "host", "path": "queue/values_test.go", "text": compare_test, "parts": []}
    donor = {"id": "other", "path": "inventory/cache_test.go", "text": inventory_test, "parts": []}
    assert operand_offers([host], [donor]) == ([], [])
