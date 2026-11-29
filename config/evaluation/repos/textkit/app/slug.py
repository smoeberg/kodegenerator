"""URL slugs."""

import re


def slugify(text: str) -> str:
    text = text.lower()
    # BUG (task txt-bug-danish): æ, ø and å are dropped instead of transliterated.
    text = re.sub(r"[^a-z0-9]+", "-", text)
    return text.strip("-")
