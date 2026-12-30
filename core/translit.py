"""Cyrillic -> Latin transliteration for campaign texts (spam-filter evasion)."""
from __future__ import annotations

_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit(text: str) -> str:
    out: list[str] = []
    for ch in str(text or ""):
        low = ch.lower()
        if low in _MAP:
            rep = _MAP[low]
            if ch.isupper() and rep:
                rep = rep[0].upper() + rep[1:]
            out.append(rep)
        else:
            out.append(ch)
    return "".join(out)


# ---------------------------------------------------------- symbol bypass
# "Как мы": translit + Cyrillic homoglyph swaps (identical look, breaks
# keyword matching) + zero-width separators + rare leet substitutions.

_HOMO = {
    "a": "а", "e": "е", "o": "о", "p": "р", "c": "с", "x": "х",
    "y": "у", "k": "к", "m": "м",
    "A": "А", "B": "В", "E": "Е", "K": "К", "M": "М", "H": "Н",
    "O": "О", "P": "Р", "C": "С", "T": "Т", "X": "Х",
}
_LEET = {"a": "@", "e": "3", "o": "0", "s": "$", "i": "1"}
_ZWSP = "\u200b"


def obfuscate(text: str, rng=None) -> str:
    """Transliterated text passed through homoglyph/leet/zero-width bypass."""
    import random as _random

    rng = rng or _random
    base = translit(text)
    out: list[str] = []
    for ch in base:
        rep = ch
        if ch.isalpha():
            r = rng.random()
            low = ch.lower()
            if ch.islower() and low in _LEET and r < 0.06:
                rep = _LEET[low]
            elif ch in _HOMO and r < 0.55:
                rep = _HOMO[ch]
        out.append(rep)
        if ch.isalpha() and rng.random() < 0.30:
            out.append(_ZWSP)
    return "".join(out)


def apply_bypass(text: str, mode: int) -> str:
    """mode: 0=off, 1=plain translit, 2=symbol bypass."""
    mode = int(mode or 0)
    if mode == 1:
        return translit(text)
    if mode == 2:
        return obfuscate(text)
    return text
