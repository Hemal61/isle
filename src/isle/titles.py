"""Short chat titles from the first message, without asking the model.

"Can you please move the old invoices into the archive folder and rename them by date?"
becomes "Move old invoices into archive folder". Politeness and filler at the start are
dropped, the first clause is kept, and the title is cut to about five words on a word
boundary, never ending on a little word like "the" or "and".
"""

from __future__ import annotations

import re

MAX_WORDS = 5
MAX_CHARS = 48

_LEAD = re.compile(
    r"^(?:(?:hi|hey|hello|ok|okay|so|um|well|thanks|thank you)[,!. ]+)*"
    r"(?:(?:can|could|would|will) you(?: please)?|please|pls|kindly|i(?:'d| would) like (?:you )?to|"
    r"i want (?:you )?to|i need (?:you )?to|help me(?: to)?|let'?s|we need to|i'm trying to|"
    r"i am trying to|how (?:do|can) i|is it possible to)\s+",
    re.I,
)
_SKIP = {"the", "a", "an", "this", "that", "these", "those", "my", "our", "your", "some"}
_TAIL = _SKIP | {"and", "or", "to", "of", "for", "in", "on", "at", "with", "by", "from", "into", "is", "are"}


def short_title(text: str, fallback: str = "New chat") -> str:
    t = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)  # code blocks say little about the topic
    t = re.sub(r"\s+", " ", t).strip()
    for _ in range(3):  # "Hi, could you please …"
        t2 = _LEAD.sub("", t)
        if t2 == t:
            break
        t = t2
    clause = re.split(r"(?<=[.!?;:])\s|\s(?:and then|then|because|so that)\s|,\s", t, maxsplit=1)[0]
    rel = re.split(r"\s(?:that|which|who)\s", clause, maxsplit=1)
    if len(rel) == 2 and len(rel[0].split()) >= 3:  # "write a script that renames photos"
        clause = rel[0]
    words = [w.strip("\"'`()[]{}<>.,!?;:") for w in clause.split()]
    words = [w for w in words if w]
    if not words:
        return fallback
    kept: list[str] = []
    for w in words:
        if len(kept) >= MAX_WORDS:
            break
        if w.lower() in _SKIP and kept:  # "move the old files" -> "move old files"
            continue
        kept.append(w)
    while len(kept) > 1 and kept[-1].lower() in _TAIL:
        kept.pop()
    title = " ".join(kept)
    if len(title) > MAX_CHARS:
        title = title[:MAX_CHARS].rsplit(" ", 1)[0] or title[:MAX_CHARS]
    return title[:1].upper() + title[1:]
