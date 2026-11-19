import ast

import pytest

from eviweave.program_search import program_profile


def observations(body):
    program = {
        "path": "durability_test.go",
        "text": '''package pebble
import (
    "testing"
    "github.com/stretchr/testify/require"
)
func TestReceive(t *testing.T) {
''' + body + "\n}",
    }
    profile = program_profile(program)
    return {tuple(fact)
            for _, (observation, _), _ in profile["operations"]["DurabilityNotify"]
            for fact in ast.literal_eval(observation)}


@pytest.mark.parametrize("body", [
    '''d := OpenDB()
       select {
       case err := <-d.DurabilityNotify(0):
           require.NoError(t, err)
       }''',
    '''d := OpenDB()
       ch := d.DurabilityNotify(7)
       select {
       case err := <-ch:
           require.NoError(t, err)
       }''',
])
def test_channel_result_reaches_assertion_after_receive(body):
    assert ("observer_call", "github.com/stretchr/testify/require.NoError") in observations(body)


def test_unread_channel_does_not_acquire_unrelated_assertion():
    facts = observations('''d := OpenDB()
       ch := d.DurabilityNotify(100)
       _ = ch
       require.NoError(t, nil)
    ''')
    assert not any(fact[0] == "observer_call" for fact in facts)


def test_shadowed_channel_receive_does_not_observe_outer_channel():
    facts = observations('''d := OpenDB()
       ch := d.DurabilityNotify(7)
       {
           ch := make(chan error, 1)
           select {
           case err := <-ch:
               require.NoError(t, err)
           }
       }
       _ = ch
    ''')
    assert not any(fact[0] == "observer_call" for fact in facts)


def test_received_error_binding_does_not_escape_its_case():
    facts = observations('''d := OpenDB()
       select {
       case err := <-d.DurabilityNotify(0):
           _ = err
       }
       var err error
       require.NoError(t, err)
    ''')
    assert not any(fact[0] == "observer_call" for fact in facts)
