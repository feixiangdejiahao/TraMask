"""Real conditional syntax controls source-ordered receiver phase facts."""
import ast

from eviweave.program_search import program_profile


def phases(source, api):
    result = program_profile({'path': 'probe.ts', 'text': source})
    assert not result['issues']
    rows = result['operations'][api]
    before = {fact[1] for row in rows for fact in ast.literal_eval(row[0][1])
              if fact[0] == 'same_receiver_before'}
    after = {fact[1] for row in rows for fact in ast.literal_eval(row[1][1])
             if fact[0] == 'same_receiver_after'}
    return before, after, result


def test_ternary_effect_success_and_failure_are_not_receiver_phases_of_each_other():
    source = ('import { Effect } from "effect";'
              'const handler = ({ fail }) => fail !== undefined'
              ' ? Effect.fail(new Error("failed")) : Effect.succeed({value: 1});')
    before, _, _ = phases(source, 'effect.Effect.succeed')
    _, after, _ = phases(source, 'effect.Effect.fail')
    assert 'effect.Effect.fail' not in before
    assert 'effect.Effect.succeed' not in after


def test_if_else_arms_are_exclusive_but_condition_and_following_call_are_not():
    source = ('const state = create();'
              'if (state.ready()) {state.write(1)} else {state.read()}'
              'state.close();')
    before, after, _ = phases(source, 'read')
    assert before == {'ready'}
    assert after == {'close'}
    before_close, _, _ = phases(source, 'close')
    assert {'write', 'read'} <= before_close


def test_calls_in_the_same_arm_keep_phase_order_and_ternary_control_receipt():
    source = ('const state = create();'
              'flag ? (state.write(1), state.read()) : state.close();')
    before, after, result = phases(source, 'read')
    assert before == {'write'}
    assert after == set()
    assert 'ternary_expression' in repr(result['operations']['read'])
    assert 'flag' in repr(result['operations']['read'])


def test_namespace_receiver_can_hold_real_shared_state():
    source = 'import * as random from "random"; random.seed(1); random.next();'
    before, _, _ = phases(source, 'random.next')
    assert before == {'random.seed'}


def test_different_conditions_and_repeated_loop_arms_remain_may_flow():
    independent = ('const state = create();'
                   'if (flag) state.write(1); if (!flag) state.read();')
    before, _, _ = phases(independent, 'read')
    assert 'write' in before
    repeated = ('const state = create(); for (const flag of flags) {'
                'if (flag) state.write(1); else state.read();}')
    before, _, _ = phases(repeated, 'read')
    assert 'write' in before


def test_nested_conditional_keeps_outer_exclusivity():
    source = ('const state = create(); if (outer) {'
              'for (const flag of flags) {if (flag) state.write(1); else state.update(2)}'
              '} else {state.read()}')
    before, _, _ = phases(source, 'read')
    assert not {'write', 'update'} & before
