"""Customers never read about "the knowledge": that is our name for the files a team uploads."""

import re
from collections.abc import Callable

_EN = re.compile(
    r"\b(?:the|our|my|this)\s+(?:(?:provided|given|available|supplied|current)\s+)?"
    r"knowledge(?:[\s-]*base)?\b(?!\s+(?:of|about|gap|page|tab|section|sharing|test|cent(?:er|re))\b)",
    re.IGNORECASE,
)
_HINGLISH = re.compile(
    r"\b(?:(?:hamar[ie]|humar[ie]|mer[ie]|is|di\s+gay?i|available|the)\s+)*"
    r"knowledge(?:\s+base)?(?=\s+(?:mein|me|ke|ka|ki|se)\b)",
    re.IGNORECASE,
)
_HINDI = re.compile(
    r"(?:(?:हमारी|हमारे|मेरी|मेरे|इस|दी\s+गई|उपलब्ध)\s+)*नॉलेज(?:\s*बेस)?(?=\s+(?:में|के|का|की|से))"
)


def say_plainly(reply: str, sources: list[str]) -> str:
    """ "The knowledge does not list ..." -> "The information I have does not list ...".

    The AI is told not to say it, and now and then says it anyway. Left alone when the
    business's own text uses the word: then it may be the name of something they sell."""
    if any("knowledge" in s.lower() or "नॉलेज" in s for s in sources):
        return reply

    def put(words: str) -> Callable[[re.Match[str]], str]:
        def one(m: re.Match[str]) -> str:
            return words[0].upper() + words[1:] if m.group(0)[0].isupper() else words

        return one

    reply = _HINGLISH.sub(put("meri jaankari"), reply)
    reply = _EN.sub(put("the information I have"), reply)
    return _HINDI.sub("मेरी जानकारी", reply)
