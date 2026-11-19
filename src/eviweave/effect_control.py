"""Structured activation over an already parsed Rust or Go function body.

The DAG describes normal syntactic continuation, not predicate truth or whether
a callee returns. Each predicate retains its source expression and frame. Calls
in separate callable frames are never promoted to invocation evidence. Unsupported
control has explicit unknown body/continuation nodes instead of merged paths.
"""


_IF = {'if_expression', 'if_statement'}
_RETURN = {'return_expression', 'return_statement'}
_CALLABLE = {'closure_expression', 'function_item', 'function_declaration',
             'method_declaration', 'func_literal', 'async_block'}
_DEFERRED = {'defer_statement', 'go_statement'}
_LOOP = {'for_expression', 'while_expression', 'loop_expression', 'for_statement',
         'while_statement', 'for_in_statement', 'do_statement'}
_UNSUPPORTED = {
    **{kind: 'iteration_and_control_transfer' for kind in _LOOP},
    **{kind: 'exception_or_error_continuation' for kind in
       ('try_statement', 'try_block', 'try_block_expression')},
    **{kind: 'branch_selection' for kind in
       ('match_expression', 'match_statement', 'switch_statement',
        'expression_switch_statement', 'type_switch_statement', 'select_statement',
        'conditional_expression', 'ternary_expression')},
    **{kind: 'nonlocal_control_transfer' for kind in
       ('break_expression', 'continue_expression', 'break_statement',
        'continue_statement', 'goto_statement', 'labeled_statement',
        'labeled_expression', 'throw_statement', 'raise_statement')},
    **{kind: 'suspension_and_resumption' for kind in
       ('await_expression', 'await', 'yield_expression', 'yield')},
    'macro_invocation': 'macro_expansion',
    'let_chain': 'pattern_condition_short_circuit',
    'ERROR': 'unparsed_syntax',
}
_AFTER_OPERANDS = {'call_expression', 'new_expression', 'assignment_expression',
                   'assignment_statement', 'augmented_assignment_expression',
                   'augmented_assignment', 'update_expression', 'inc_statement',
                   'dec_statement'}


def extract_effect_control(body, text):
    """Return shared activation DAG and contexts indexed by ``tree_node.id``.

    The caller supplies a Rust/Go body; other languages' declaration/evaluation
    rules are outside this contract. ``text(node)`` reads the original source
    bytes; this function neither parses nor resolves names. Persist ``dag``, ``frames``, ``unsupported`` and
    ``normal_exit_ref`` with the owning function/source, not the internal context
    index. DAG/frame IDs are local to that function and must not be joined across
    source summaries without ownership. False/true are DAG nodes 0/1.

    Every named descendant, including expression operands, has a context.
    ``entry_ref`` denotes entry; ``activation_ref`` for calls and writes denotes
    normal operand completion. Go deferred calls have a separate invocation
    frame, while their operands retain caller contexts. Block/control contexts denote entry. Unsupported
    IDs include preceding unresolved continuation as well as enclosing regions.
    """
    dag = [{'kind': 'false'}, {'kind': 'true'}]
    intern = {('false',): 0, ('true',): 1}
    contexts, frames, unsupported = {}, [], []

    def span(node):
        return [node.start_byte, node.end_byte]

    def add(key, value):
        if key not in intern:
            intern[key] = len(dag)
            dag.append(value)
        return intern[key]

    def negate(ref):
        if ref < 2:
            return 1 - ref
        if dag[ref]['kind'] == 'not':
            return dag[ref]['arg']
        return add(('not', ref), {'kind': 'not', 'arg': ref})

    def combine(kind, left, right):
        unit, absorbing = (1, 0) if kind == 'and' else (0, 1)
        if left == absorbing or right == absorbing:
            return absorbing
        if left == unit:
            return right
        if right == unit or left == right:
            return left
        if ((dag[left]['kind'] == 'not' and dag[left]['arg'] == right)
                or (dag[right]['kind'] == 'not' and dag[right]['arg'] == left)):
            return absorbing
        args = tuple(sorted((left, right)))
        return add((kind, *args), {'kind': kind, 'args': list(args)})

    def operator(node):
        op = node.child_by_field_name('operator')
        return text(op) if op is not None else None

    def predicate(node, frame):
        if node.type == 'parenthesized_expression' and len(node.named_children) == 1:
            return predicate(node.named_children[0], frame)
        op = operator(node)
        if node.type in {'binary_expression', 'boolean_operator'} and op in {'&&', '||', 'and', 'or'}:
            return combine('and' if op in {'&&', 'and'} else 'or',
                           predicate(node.child_by_field_name('left'), frame),
                           predicate(node.child_by_field_name('right'), frame))
        if node.type in {'unary_expression', 'unary_operator', 'not_operator'} and any(
                child.type in {'!', 'not'} for child in node.children):
            return negate(predicate(node.named_children[-1], frame))
        return add(('predicate', frame, node.start_byte, node.end_byte),
                   {'kind': 'predicate', 'frame': frame, 'range': span(node),
                    'ast_type': node.type, 'text': text(node)})

    def context(node, ref, frame, issues):
        contexts[node.id] = {'entry_ref': ref, 'activation_ref': ref,
                             'frame': frame, 'unsupported': issues}

    def new_frame(node, parent, kind, creation):
        identity = len(frames)
        frames.append({'id': identity, 'kind': kind, 'parent': parent,
                       'range': span(node), 'ast_type': node.type,
                       'creation_activation_ref': creation})
        return identity

    def unknown(node, frame, reason, role):
        issue = len(unsupported)
        unsupported.append({'id': issue, 'reason': reason, 'frame': frame,
                            'range': span(node), 'ast_type': node.type})
        ref = add(('unknown', issue, role),
                  {'kind': 'unknown', 'unsupported': issue, 'role': role, 'frame': frame})
        return ref, issue

    def issue_union(*groups):
        return tuple(dict.fromkeys(item for group in groups for item in group))

    def opaque(node, ref, frame, issues):
        """Retain source ownership inside an unsupported region, not its paths."""
        context(node, ref, frame, issues)
        for child in node.named_children:
            if child.type in _CALLABLE:
                nested_callable(child, ref, frame, issues)
            elif child.type in _DEFERRED:
                deferred_call(child, ref, frame, issues)
            else:
                opaque(child, ref, frame, issues)

    def nested_callable(node, ref, frame, issues):
        context(node, ref, frame, issues)
        child_frame = new_frame(node, frame, 'callable', ref)
        child_ref, issue = unknown(node, child_frame, 'invocation_not_established', 'invocation')
        child_issues = (issue,)
        for child in node.named_children:
            visit(child, child_ref, child_frame, child_issues)
        return ref, issues

    def deferred_call(node, ref, frame, issues):
        context(node, ref, frame, issues)
        calls = [child for child in node.named_children if child.type == 'call_expression']
        if len(calls) != 1:
            return uncertain(node, ref, frame, issues, 'unsupported_deferred_call_shape')
        call = calls[0]
        for child in node.named_children:
            if child != call:
                opaque(child, ref, frame, issues)
        # Go captures the callee and argument values now; only invocation is
        # deferred/concurrent. In defer use(cell.Take()), Take belongs here.
        normal, pending = sequence(call.named_children, ref, frame, issues)
        child_frame = new_frame(node, frame, 'deferred', normal)
        child_ref, issue = unknown(node, child_frame, 'invocation_not_established', 'invocation')
        context(call, child_ref, child_frame, (issue,))
        return normal, pending

    def uncertain(node, ref, frame, issues, reason):
        child_frame = new_frame(node, frame, 'unsupported_control', ref)
        body_ref, issue = unknown(node, child_frame, reason, 'body_activation')
        affected = issue_union(issues, (issue,))
        opaque(node, combine('and', ref, body_ref), child_frame, affected)
        continuation = add(('unknown', issue, 'normal_continuation'),
                           {'kind': 'unknown', 'unsupported': issue,
                            'role': 'normal_continuation', 'frame': frame})
        return combine('and', ref, continuation), affected

    def sequence(children, ref, frame, issues):
        for child in children:
            ref, issues = visit(child, ref, frame, issues)
        return ref, issues

    def visit(node, ref, frame, issues):
        context(node, ref, frame, issues)
        if node.type in _CALLABLE:
            return nested_callable(node, ref, frame, issues)
        if node.type in _DEFERRED:
            return deferred_call(node, ref, frame, issues)
        if node.type == 'try_expression':
            # Rust evaluates the operand before deciding whether ? returns.
            # Keep that call in its current frame; only normal continuation
            # depends on the unresolved Try/FromResidual behavior.
            normal, pending = sequence(node.named_children, ref, frame, issues)
            continuation, issue = unknown(node, frame, 'exception_or_error_continuation',
                                          'normal_continuation')
            contexts[node.id]['activation_ref'] = normal
            contexts[node.id]['unsupported'] = pending
            return combine('and', normal, continuation), issue_union(pending, (issue,))
        if node.type in _UNSUPPORTED:
            return uncertain(node, ref, frame, issues, _UNSUPPORTED[node.type])
        if node.type == 'let_declaration' and node.child_by_field_name('alternative') is not None:
            return uncertain(node, ref, frame, issues, 'pattern_else_continuation')
        if node.type in _IF:
            condition = node.child_by_field_name('condition')
            consequence = node.child_by_field_name('consequence')
            alternatives = node.children_by_field_name('alternative')
            if condition is None or consequence is None or len(alternatives) > 1:
                return uncertain(node, ref, frame, issues, 'unsupported_if_shape')
            alternative = alternatives[0] if alternatives else None
            prefix = [child for child in node.named_children
                      if child != condition and child != consequence and child != alternative]
            live, pending = sequence(prefix, ref, frame, issues)
            live, pending = visit(condition, live, frame, pending)
            test = predicate(condition, frame)
            then_entry = combine('and', live, test)
            else_entry = combine('and', live, negate(test))
            then_exit, then_issues = visit(consequence, then_entry, frame, pending)
            else_exit, else_issues = (visit(alternative, else_entry, frame, pending)
                                      if alternative is not None else (else_entry, pending))
            normal = (live if then_exit == then_entry and else_exit == else_entry
                      else combine('or', then_exit, else_exit))
            return normal, issue_union(then_issues if then_exit else (),
                                       else_issues if else_exit else ())
        op = operator(node)
        if node.type in {'binary_expression', 'boolean_operator'} and op in {'&&', '||', 'and', 'or'}:
            left, right = node.child_by_field_name('left'), node.child_by_field_name('right')
            for child in node.named_children:
                if child != left and child != right:
                    opaque(child, ref, frame, issues)
            live, pending = visit(left, ref, frame, issues)
            test = predicate(left, frame)
            right_condition = test if op in {'&&', 'and'} else negate(test)
            right_entry = combine('and', live, right_condition)
            right_exit, right_issues = visit(right, right_entry, frame, pending)
            normal = (live if right_exit == right_entry else combine(
                'or', combine('and', live, negate(right_condition)), right_exit))
            return normal, issue_union(pending, right_issues)
        normal, pending = sequence(node.named_children, ref, frame, issues)
        if node.type in _AFTER_OPERANDS | _RETURN:
            contexts[node.id]['activation_ref'] = normal
            contexts[node.id]['unsupported'] = pending
        return (0, pending) if node.type in _RETURN else (normal, pending)

    new_frame(body, None, 'function_body', 1)
    normal, _ = visit(body, 1, 0, ())
    return {'dag': dag, 'contexts': contexts, 'frames': frames,
            'unsupported': unsupported, 'normal_exit_ref': normal}
