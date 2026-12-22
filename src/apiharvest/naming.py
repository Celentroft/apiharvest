"""Identifier helpers: snake_case and naive English singulars."""

from __future__ import annotations

import re

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NON_WORD = re.compile(r"[^0-9A-Za-z]+")


def snake(text: str) -> str:
    """``orderItems`` / ``order-items`` -> ``order_items``."""
    return _NON_WORD.sub("_", _CAMEL.sub("_", text)).strip("_").lower()


def singular(word: str) -> str:
    """Good-enough singular for REST resource names (``categories`` -> ``category``)."""
    if len(word) > 3 and word.endswith("ies"):
        return word[:-3] + "y"
    if word.endswith(("sses", "xes", "ches", "shes", "zzes", "uses")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def pascal(text: str) -> str:
    """``order_items`` / ``order-items`` -> ``OrderItems``."""
    return "".join(word[:1].upper() + word[1:] for word in snake(text).split("_") if word)
