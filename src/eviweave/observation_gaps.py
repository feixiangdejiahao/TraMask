"""Separate the meaning of an observation from how a program reaches it."""

# A declaration, fixture input or production callback can supply an operand,
# but it does not by itself exercise the submitted program.
HOSTS = frozenset(
    {
        "formal_test",
        "repository_test",
        "registration_unknown",
        "direct_script",
        "validation_invocation",
    }
)
