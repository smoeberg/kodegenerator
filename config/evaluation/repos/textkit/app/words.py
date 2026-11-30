"""Word statistics."""

import re

WORD = re.compile(r"[A-Za-zÆØÅæøå0-9']+")


def words(text: str) -> list[str]:
    return WORD.findall(text)


def count(text: str) -> int:
    return len(words(text))
