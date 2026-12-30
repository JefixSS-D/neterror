"""Readable text variation for mailings: homoglyphs, translit, AI paraphrases."""
from __future__ import annotations

import random
import re

from core.cloudflare_ai import ask_ai

# Visually similar replacements — readable to a human, different byte sequence.
ALPHABETS: dict[str, dict[str, str]] = {
    "latin": {
        "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h",
        "о": "o", "р": "p", "с": "c", "т": "t", "у": "y", "х": "x", "і": "i",
    },
    "greek": {
        "а": "α", "в": "β", "е": "ε", "ё": "ё", "к": "κ", "м": "μ", "н": "η",
        "о": "ο", "р": "ρ", "с": "ϲ", "т": "τ", "у": "υ", "х": "χ",
    },
    "mixed": {
        "а": "a", "б": "б", "в": "β", "г": "г", "д": "d", "е": "e", "ё": "ë",
        "ж": "ж", "з": "ʒ", "и": "u", "й": "й", "к": "k", "л": "ʟ", "м": "m",
        "н": "h", "о": "o", "п": "n", "р": "p", "с": "c", "т": "t", "у": "y",
        "ф": "φ", "х": "x", "ц": "ц", "ч": "ч", "ш": "ш", "щ": "щ", "ы": "ы",
        "э": "э", "ю": "ю", "я": "я",
    },
    "soft": {
        "а": "a", "е": "e", "к": "k", "м": "m", "о": "o", "р": "p",
        "с": "c", "т": "t", "у": "y", "х": "x",
    },
}

TOKEN_RE = re.compile(r"https?://\S+|@[\w.]+|\d+|[^\w\s]", re.UNICODE)


def obfuscate(text: str, alphabet: str = "mixed", intensity: float = 0.35,
              seed: int | None = None) -> str:
    """Replace a bounded share of Cyrillic letters with similar glyphs.

    URLs, @mentions, numbers and punctuation are never modified.
    """
    mapping = ALPHABETS.get(alphabet, ALPHABETS["mixed"])
    rng = random.Random(seed)
    protected: list[tuple[int, int]] = [m.span() for m in TOKEN_RE.finditer(text)]

    def is_protected(pos: int) -> bool:
        return any(a <= pos < b for a, b in protected)

    candidates = [
        i for i, ch in enumerate(text)
        if ch.lower() in mapping and not is_protected(i) and ch.isalpha()
    ]
    limit = max(1, int(len(candidates) * min(1.0, max(0.0, intensity))))
    chosen = set(rng.sample(candidates, min(limit, len(candidates)))) if candidates else set()

    out = []
    for i, ch in enumerate(text):
        low = ch.lower()
        if i in chosen and low in mapping:
            repl = mapping[low]
            out.append(repl.upper() if ch.isupper() else repl)
        else:
            out.append(ch)
    return "".join(out)


async def generate_variants(base: str, count: int = 3, style: str = "дружелюбно",
                            alphabet: str = "mixed", intensity: float = 0.35) -> list[str]:
    """Generate semantic variants via Cloudflare AI, then apply readable obfuscation."""
    count = max(1, min(8, int(count)))
    variants: list[str] = []
    cfg = await ask_ai(
        f"Сгенерируй {count} коротких читаемых вариантов одного и того же сообщения "
        f"в стиле «{style}», сохраняя смысл и длину. Верни JSON: {{\"variants\": [\"...\", \"...\"]}}. "
        f"Исходный текст/задача: {base}",
        extra_system="Только JSON с ключом variants, без пояснений.",
    )
    raw = cfg.get("args", {}).get("variants")
    if isinstance(raw, list) and raw:
        variants = [str(v).strip() for v in raw if str(v).strip()][:count]
    if not variants:
        variants = [base] * count

    return [
        obfuscate(v, alphabet=alphabet, intensity=intensity, seed=random.randint(1, 10**9))
        for v in variants
    ]
