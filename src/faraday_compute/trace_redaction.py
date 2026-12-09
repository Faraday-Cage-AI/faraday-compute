"""A second line of defense for common secrets, not a complete DLP system."""

import re

KEY = re.compile(r"password|passwd|secret|token|authorization|cookie|credential|api.?key", re.I)
PATTERNS = (
    re.compile(r"\bfc[ti]_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})\b"),
    re.compile(
        r"""(?i)(?:password|passwd|api[_-]?key|secret|access[_-]?token)["']?\s*[=:]\s*["']?[^\s,;}]+"""
    ),
)
MARKER = "[REDACTED]"


def redact(value):
    """Return sanitized JSON and replacement count; never retain the original."""
    count = 0
    if isinstance(value, str):
        for pattern in PATTERNS:
            value, replacements = pattern.subn(MARKER, value)
            count += replacements
    elif isinstance(value, dict):
        cleaned = {}
        for key, item in value.items():
            safe_key, replacements = redact(key)
            count += replacements
            if KEY.search(key):
                # Drop the entire value, including nested objects and arrays.
                cleaned[safe_key] = MARKER
                count += 1
            else:
                cleaned[safe_key], replacements = redact(item)
                count += replacements
        value = cleaned
    elif isinstance(value, list):
        cleaned = []
        for item in value:
            item, replacements = redact(item)
            cleaned.append(item)
            count += replacements
        value = cleaned
    return value, count
