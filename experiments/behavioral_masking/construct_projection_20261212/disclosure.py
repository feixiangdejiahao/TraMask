"""Omit account metadata and authentication-bearing text from external requests."""

import re

IDENTITY = re.compile(
    r"(?im)^.*(?:https?://[^\s/@]+@|[a-z0-9_.+-]+@[a-z0-9-]+\.[a-z]{2,}\b|"
    r"\b(?:user\.email|(?:git|config)\b.*\buser\.name|user\.name\s*[:=]|(?:api[_-]?key|access[_-]?token|password|passwd|authorization|https?_proxy)\s*[:=])|"
    r"(?:ghp_|sk-|github_pat_)[A-Za-z0-9_-]{16,}|(?:/home/|/Users/)[^/\s]+/).*$"
)


def redact(text):
    return IDENTITY.sub("[identity omitted]", text)
