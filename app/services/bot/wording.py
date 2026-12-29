"""Do two messages use the same words? The search model alone can't say: to it, "free above
Rs 1500?" and "free above Rs 500?" are 96% alike, and so are "refund policy" and "return policy".
"""

import re

_WORD_RE = re.compile(r"[\w\u0900-\u0963\u0966-\u0dff]+|[₹$]")  # Indic vowel signs belong to the word

_ASKING = set("how what when where who whom whose why which much many".split())
# Words that don't change what is being asked, in English and Hinglish.
_FILLER = set(
    "a an the is are am was were be been being do does did can could would will shall should may "
    "i we you they it he she my our your their his her its me us them this that these those there "
    "have has had having of in on at to for from with by as and or so if about any some please pls "
    "plz kindly tell know want wanted need like get got give let just also too hi hello hey hii ok "
    "okay sir madam bro dear thanks thank available possible im ive id dont s m re ve ll d t "
    "me mein main hai hain ho hoti hota hote kya ka ki ke ko se par pe aap mujhe mera meri kar "
    "karna karni karo raha rahi hun hoon chahiye batao bata do na ji bhai".split()
)
# Words that say little about the subject. Knowledge that lacks one can still be the answer.
_VAGUE = set(
    "take takes took time real between into over per via set setup long happen happens happened happening after before until till while during later when "
    "someone somebody anyone people person everyone thing things stuff way ways one ones up out "
    "own put use using used work works working make making made handle go going see find show "
    "more most some less much many lot exactly really actually directly already still yet again "
    "different value kind type start started today now new every each all only no not cant dont "
    "wont doesnt isnt should must without myself yourself able explain help know work please "
    "kaise kaisa kitne kitna kab kahan kaun kyun kyu nahi nahin aaya aata gaya lagaye lagana "
    "lagta milega milta hoga hogi sakta sakte sakti kuch koi wala wali abhi aur bhi toh".split()
)
_PERSON = set(
    "ticket human person agent someone somebody question query doubt help support team issue "
    "problem executive representative operator care".split()
)
_REACHING = set(
    "raise create open new talk speak chat call contact connect reach ask asking discuss customer "
    "real live baat another one more".split()
)


def _stem(word: str) -> str:
    """ "plans" and "plan", "deliver" and "delivery": the same. Numbers count in full."""
    if any(c.isdigit() for c in word):
        return word
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    return word[:5]


def _words(text: str) -> list[str]:
    joined = re.sub(r"(?<=\d),(?=\d)", "", text.lower())  # 1,500 is 1500
    return _WORD_RE.findall(re.sub(r"['’]", "", joined))


def meaning(text: str) -> frozenset[str]:
    """What a question is about, without small words, word order and endings. "Do you deliver to
    Pune?" and "delivery to pune available" give the same; "deliver to Delhi" doesn't."""
    return frozenset(_stem(w) for w in _words(text) if w not in _FILLER)


# What may differ between two forms of one word: "verify", "verifying", "verification".
_ENDINGS = set(
    ["", "s", "es", "e", "d", "ed", "r", "er", "ers", "or", "ing", "ings", "ment", "ments", "ly"]
    + ["al", "y", "ies", "ied", "ion", "ions", "ation", "ations", "ication", "ications"]
    + ["able", "ee", "ery", "eries", "ance", "ive", "ting", "ted", "ning", "ned", "ling", "led"]
)
_SHORT_ENDINGS = {"", "s", "es", "ed", "ing", "ment", "ments"}
# Different words for one thing. Only words that can't mean something else to a customer:
# "refund" and "return" are not here.
_SAME = [
    "price prices pricing cost costs charge charges fee fees rate rates kitne kitna daam paisa",
    "deliver delivery deliveries delivers delivered ship shipping shipment ships",
    "cancel cancelled cancellation cancelling stop",
    "email emails mail mails e-mail",
    "photo photos picture pictures image images pic pics",
    "color colors colour colours",
    "signup signups signs signing sign register registration",
    "visit visits visited visitor visitors traffic",
    "timing timings hours",
    "mobile phone call",
    "cash cod",
    "discount discounts off",
    "contact reach talk",
    "holiday holidays closed",
    "buy purchase order orders",
    "day days din",
    "month monthly months mahina mahine",
    "year yearly annual annually saal",
    "free muft",
    "dollar dollars usd $",
    "rupee rupees rs inr ₹",
]
_MONEY = set("₹ $ € £ rs inr usd eur rupee rupees dollar dollars free".split())
PHONE_PART = 5  # digits written together in a phone or account number
_GROUP = {word: n for n, line in enumerate(_SAME) for word in line.split()}


def same_word(a: str, b: str) -> bool:
    """ "plan" and "plans", "price" and "cost"; not "sales" and "salesforce"."""
    if a == b:
        return True
    group = _GROUP.get(a)
    if group is not None and group == _GROUP.get(b):
        return True
    if (group == 0 and b in _MONEY) or (_GROUP.get(b) == 0 and a in _MONEY):
        return True  # "Gold plan: ₹499" says the price without the word
    if a in ("number", "numbers") and b.isdigit() and len(b) >= PHONE_PART:
        return True  # "Support phone: 98765 43210" has the number they ask for
    if any(c.isdigit() for c in a + b):
        return False
    start = 0
    while start < min(len(a), len(b)) and a[start] == b[start]:
        start += 1
    endings = _ENDINGS if start > 3 else _SHORT_ENDINGS  # "pay" and "paying"; not "car", "card"
    return start >= 3 and a[start:] in endings and b[start:] in endings


def asked_about(text: str) -> list[str]:
    """The words that say what a question is about: "price", "delhi"; not "how", "do", "you"."""
    words = [w for w in _words(text) if w not in _FILLER and w not in _ASKING]
    return list(dict.fromkeys(w for w in words if w not in _VAGUE))


def adds_nothing_to(text: str, known: str) -> bool:
    """Is every word of `text` that matters in `known` too? If not, it may ask something else."""
    have = set(_words(known))
    asked = {w for w in _words(text) if w not in _FILLER and w not in _ASKING}
    return all(w in have or any(same_word(w, k) for k in have) for w in asked)


def has_other_number(text: str, known: str) -> bool:
    """Does `text` name a number that `known` doesn't?"""
    have = set(_words(known))
    return any(w not in have for w in _words(text) if any(c.isdigit() for c in w))


_BACK = set(
    "it that this them those these there same uska uske uski iska iske iski isko usko ye yeh woh "
    "wahi".split()
)


def refers_back(text: str) -> bool:
    """ "how do I set that up?" is about something said before."""
    return any(w in _BACK for w in _words(text))


def misses_the_count(text: str, reply: str) -> bool:
    """ "How many funnels can I make?" isn't answered by words without a number of funnels."""
    words = _words(text)
    counted = [
        b for a, b in zip(words, words[1:], strict=False)
        if a in ("many", "kitne", "kitni") and b not in _FILLER
    ]
    if not counted:
        return False
    said = _words(reply)
    return not any(
        any(c.isdigit() for c in word) and any(same_word(counted[0], w) for w in said[i : i + 5])
        for i, word in enumerate(said)
    )


def asks_nothing(text: str) -> bool:
    """ "raise a ticket", "I have a question", "talk to a human": there is nothing to answer."""
    words = _words(text)
    if not words or words[0] in ("do", "does", "is", "are", "did", "was"):
        return False
    left = [w for w in words if w not in _FILLER]
    left = [w[:-1] if w.endswith("s") and w[:-1] in _PERSON else w for w in left]
    return any(w in _PERSON for w in left) and all(w in _PERSON or w in _REACHING for w in left)
