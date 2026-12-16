from eviweave.task_contract import public_contract


def test_unquoted_public_methods_do_not_promote_close_implementation():
    issue = (
        "Add these DB methods: WaitForDurability / WaitForDurabilityContext - "
        "block until durable; durability/close errors take precedence. "
        "DurableState() returns the sequence. "
        "Add an EventListener.BatchDurable func(BatchDurableInfo) callback."
    )
    patch = """+++ b/durability.go
@@ -1 +1 @@
+func (d *DB) WaitForDurability(seqNum base.SeqNum) error {
+func (d *DB) WaitForDurabilityContext(ctx context.Context, seqNum base.SeqNum) error {
+func (d *DB) DurableState() (base.SeqNum, error) {
+++ b/db.go
@@ -10,2 +10,3 @@ func (d *DB) Close() error {
+ d.durability.close()
"""
    contract = public_contract(issue, patch)
    assert set(contract["operation_names"]) == {
        "WaitForDurability", "WaitForDurabilityContext", "DurableState", "BatchDurable"
    }
    callback = next(row for row in contract["operations"] if row["name"] == "BatchDurable")
    assert callback["qualifier"] == "EventListener"
    assert callback["resolution"] == "unresolved"
    close = next(row for row in contract["patch_declarations"] if row["name"] == "Close")
    assert close["path"] == "db.go"
    assert close["owner"] == "DB"
    assert close["basis"] == "hunk_context"


def test_embedded_free_call_does_not_alias_host_method_by_case():
    contract = public_contract(
        '`throw(value)` converts any value to a string; `string(value)` observes it.',
        """+++ b/ast/print.go
@@ -1 +1 @@
+func (n *TryNode) String() string {
+++ b/runtime/error.go
@@ -1 +1 @@
+func (t ErrorType) String() string {
+func ErrorString(v any) string {
""",
    )
    assert set(contract["operation_names"]) == {"throw", "string"}
    assert all(row["resolution"] == "unresolved" for row in contract["operations"])
    declarations = contract["patch_declarations"]
    assert [(row["path"], row["owner"]) for row in declarations if row["name"] == "String"] == [
        ("ast/print.go", "TryNode"), ("runtime/error.go", "ErrorType")
    ]
    # A noun alone does not establish a language builtin or a host alias.
    assert not public_contract("the message is its string conversion", "")["operations"]


def test_qualified_mentions_keep_receiver_candidates_separate():
    patch = """+++ b/first.go
@@ -1 +1 @@
+func (a *First) Read() string {
+++ b/second.go
@@ -1 +1 @@
+func (b *Second) Read() string {
"""
    contract = public_contract("Call First.Read(), then Read().", patch)
    first, unqualified = contract["operations"]
    assert first["declaration_candidates"] == [0]
    assert unqualified["declaration_candidates"] == [0, 1]
    for operation in contract["operations"]:
        start, end = operation["issue_range"]
        assert "Call First.Read(), then Read()."[start:end] == operation["spelling"]


def test_removed_or_test_only_declarations_cannot_establish_bare_operations():
    contract = public_contract(
        "Old and TestProbe describe prior checks. `New` is requested; `Retry` remains explicit.",
        """+++ b/api.py
@@ -1 +1 @@
-def Old():
+def New():
+++ b/api_test.go
@@ -1 +1 @@
+func TestProbe(t *testing.T) {
""",
    )
    assert set(contract["operation_names"]) == {"New", "Retry"}
    assert contract["patch_declarations"][0]["basis"] == "removed"
    assert not any(row["name"] == "TestProbe" for row in contract["patch_declarations"])


def test_prose_parentheses_and_sentence_verbs_remain_unconfirmed():
    contract = public_contract(
        "Add error handling. The error propagates (overriding any prior result). "
        "Durability errors take precedence over DB close.\n"
        "  Read / Write - access data.\n",
        """+++ b/api.go
@@ -1 +1 @@
+func Add(a, b any) any {
+func close() {
+func (d *DB) Read() string {
+func (d *DB) Write(value string) {
""",
    )
    assert contract["operation_names"] == ["Read", "Write"]
    assert {row["spelling"] for row in contract["unconfirmed_mentions"]} == {"Add", "close"}


def test_named_constructor_is_an_explicit_operation_even_without_call_syntax():
    contract = public_contract('The Reporter constructor validates configuration.', '')
    assert contract['operation_names'] == ['Reporter']
    assert contract['operations'][0]['basis'] == 'constructor_spelling'


def test_javascript_object_functions_keep_public_property_name():
    patch = '''+++ b/client.js
@@ -1 +1 @@
+  stopSession: function() {
+  loadResult: async function implementation() {
+  readChunks: function*() {
+  descriptor: { kind: "function" },
+  callback: registerHandler(),
+++ b/client_test.js
@@ -1 +1 @@
+  testSession: function() {
'''
    contract = public_contract(
        'stopSession finishes the session. loadResult and readChunks consume it. testSession is a check.', patch)
    assert contract['operation_names'] == ['loadResult', 'readChunks', 'stopSession']
    assert [(row['name'], row['basis']) for row in contract['patch_declarations']] == [
        ('stopSession', 'added'), ('loadResult', 'added'), ('readChunks', 'added')]
    assert all(row['basis'] == 'exact_declaration_mention' for row in contract['operations'])


def test_object_function_spelling_is_language_specific_and_removed_is_not_active():
    contract = public_contract('stopSession is removed. loadResult is data.', '''+++ b/client.js
@@ -1 +1 @@
-  stopSession: function() {
+++ b/data.py
@@ -1 +1 @@
+  loadResult: function()
''')
    assert contract['operation_names'] == []
    assert [(row['name'], row['basis']) for row in contract['patch_declarations']] == [('stopSession', 'removed')]
