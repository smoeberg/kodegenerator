"""Redact credentials and secret-bearing values before evidence is persisted."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_SECRET_FIELD = re.compile(
    r"(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|"
    r"password|passwd|secret|authorization|cookie|credential)",
    re.IGNORECASE,
)
_PATTERNS = (
    (
        re.compile(r"(?i)\\bBearer\\s+[A-Za-z0-9._~+/=-]+"),
        "Bearer [REDACTED]",
    ),
    (
        re.compile(
            r"(?i)\\b(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]{20,}|"
            r"github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}|"
            r"AKIA[0-9A-Z]{16})\\b"
        ),
        "[REDACTED]",
    ),
    (
        re.compile(
            r"""(?i)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|passwd|secret|authorization|cookie)["']?\\s*[:=]\\s*["']?)([^"'\\s,;}]+)"""
        ),
        r"\\1[REDACTED]",
    ),
)


def redact_text(
    value: str, *, secrets: list[str | None] | tuple[str | None, ...] = ()
) -> str:
    """Mask known credentials and common credential formats in free text."""
    redacted = value
    known_secrets = {
        item for item in secrets if isinstance(item, str) and len(item) >= 4
    }
    for secret in sorted(known_secrets, key=len, reverse=True):
        redacted = redacted.replace(secret, "[REDACTED]")
    for pattern, replacement in _PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


def redact_value(
    value: Any, *, secrets: list[str | None] | tuple[str | None, ...] = ()
) -> Any:
    """Recursively redact secret-named fields and credential strings."""
    if isinstance(value, Mapping):
        return {
            key: (
                "[REDACTED]"
                if _SECRET_FIELD.search(str(key)) and item not in (None, "")
                else redact_value(item, secrets=secrets)
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [redact_value(item, secrets=secrets) for item in value]
    if isinstance(value, tuple):
        return [redact_value(item, secrets=secrets) for item in value]
    if isinstance(value, str):
        return redact_text(value, secrets=secrets)
    return value
