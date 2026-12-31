"""Does this message ask for a ticket? "I want to raise a ticket", "ticket raise karo", ...

Plain word rules, no AI: instant, free, and the same answer every time.
"""

import re

_NOUN = r"(?:ticket|complaint|complain)"
# Common typing slips, read as "ticket".
_SLIPS = re.compile(r"\b(?:tickt|tiket|tikcet|ticet|tickit|tciket|tikket|tickte)\b")
_NOT_AFTER = r"(?!\s+(?:number|no|id|status|price|prices|booking|sales?|system|limit)\b)"
_FILL = r"(?:\s+(?:up|in|me|us|a|an|one|new|another|fresh|support|help|customer|service|formal))"
_DO = r"(?:raise|raising|rise|create|creating|make|submit|file|filing|log|register|lodge|generate)"

# "raise a ticket", "open a new support ticket". Never "open the ticket": that one exists.
_ENGLISH = re.compile(
    rf"\b(?:{_DO}(?:\s+(?:my|the|this))?{_FILL}{{0,4}}|(?:open|opening|start|add|put){_FILL}{{1,4}})"
    rf"\s+{_NOUN}\b{_NOT_AFTER}"
    r"|\b(?:want|like|wish|need|have) to complain\b"
)
# "ticket raise karo", "ticket bana do", "complaint karni hai"
_HINDI = re.compile(
    rf"\b{_NOUN}\s+(?:raise|create|generate|register|darj|bana\w*|kar\w*|chahiye|daal\w*)\b"
)
# Said just before the verb: they are not asking for one now.
_NEGATIVE = re.compile(
    r"\b(?:don't|dont|do not|didn't|did not|doesn't|no need|not want|without|never)"
    r"(?:\s+(?!know\b|understand\b|see\b|how\b)\w+){0,3}\s*$"
)
_ABOUT = re.compile(
    r"(?<!how )\b(?:if|when|after|once|before|did|have|will|do)\s+(?:i|we|you|they)(?:\s+(?!how\b)\w+)?\s*$"
)

# Words that say nothing about the problem itself.
_EMPTY = frozenset(
    """a able am an and another any are bhai button can can't cannot cant chat could do don't dont
    for from get gonna have hai hello help here hey hi how i i'd i'm id im in is it just karna karni
    karo kar kaise ke kindly know let like liye me mujhe my need new no not now of ok okay on one
    option or please pls plz se see sir support thanks thank the there this to trying unable us
    want wanna way we where why will with would yes you your ek want's problem issue something
    regarding""".split()
)
# "ticket please", "I need a ticket": only when nothing else is said ("a ticket for the show").
_BARE = frozenset(
    """a an ek chahiye can could get give hai hello help hey hi i i'd like me mujhe need new ok
    okay one please pls plz sir support to want wanna would yes ticket complaint""".split()
)


def _plain(text: str) -> str:
    return _SLIPS.sub("ticket", " ".join(text.lower().replace("\u2019", "'").split()))


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", text)


def _match(plain: str) -> re.Match[str] | None:
    for found in (*_ENGLISH.finditer(plain), *_HINDI.finditer(plain)):
        before = plain[: found.start()]
        if not (_NEGATIVE.search(before) or _ABOUT.search(before)):
            return found
    return None


def only_asks_for_ticket(text: str) -> bool:
    """They ask for a ticket and say nothing about the problem yet."""
    plain = _plain(text)
    found = _match(plain)
    if found is None:
        words = _words(plain)
        return bool({"ticket", "complaint"} & set(words)) and set(words) <= _BARE
    rest = plain[: found.start()] + " " + plain[found.end() :]
    return set(_words(rest)) <= _EMPTY


def asks_for_ticket(text: str) -> bool:
    """They want a ticket now. A "how do I..." question with more in it is left to the
    knowledge ("How do I create a ticket in Jira?" may well have an answer there)."""
    if only_asks_for_ticket(text):
        return True
    plain = _plain(text)
    return _match(plain) is not None and not re.match(r"(?:how|what|why|where|when)\b", plain)
