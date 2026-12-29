"""Everyday Hinglish words in English, to find knowledge that is written in English.

"dukaan raat ko kitne baje band hoti hai" shares no word with "We close at 9 PM", so the search
puts it far down. Only used to give Gemini more to read: Gemini decides what answers."""

import re

# Longest first: "kitne baje" (what time) must win over "kitne" (how much).
_PHRASES = {
    "kitne baje": "what time",
    "kitna time": "how long",
    "kitna samay": "how long",
    "kitne din": "how many days",
    "kitne log": "how many people",
    "bhool gaya": "forgot",
    "bhool gayi": "forgot",
    "bhul gaya": "forgot",
    "bhul gayi": "forgot",
    "nahi aaya": "did not receive",
    "nahi aayi": "did not receive",
    "nahi mila": "did not receive",
    "nahi mili": "did not receive",
    "kaam nahi": "not working",
    "chal nahi": "not working",
    "nahi chal": "not working",
    "nahi ho": "not working",
    "wapas": "return refund",
    "vapas": "return refund",
    "ghar pe": "home",
}
_WORDS = {
    "how": "kaise kese kaisay",
    "how much": "kitna kitne kitni",
    "when": "kab",
    "where": "kahan kaha kidhar",
    "who": "kaun kon",
    "why": "kyun kyu kyon",
    "what": "kya",
    "which": "kaunsa kaunsi konsa konsi",
    "shop store": "dukaan dukan",
    "open": "khula khuli khulta khulti khulte khulega khulegi kholte",
    "closed close": "band bandh",
    "morning": "subah",
    "night evening": "raat shaam sham",
    "today": "aaj",
    "price cost": "paisa paise daam keemat kimat kharcha bhav rupaye rupay",
    "charge": "lagega lagta lagte lagenge",
    "month monthly": "mahina mahine mahina mahinay",
    "year yearly": "saal salana",
    "day": "din",
    "week": "hafta hafte",
    "free": "muft",
    "cheap discount": "sasta saste chhoot",
    "send": "bhejna bheje bhejo bhejen bhejein bhejte bhej",
    "receive": "milega milegi milta milti milenge",
    "make create": "banana banane banate banaye banaen banaye banau banani",
    "change": "badle badalna badalne badlo badlu",
    "add connect": "jode jodna jodne jodo lagaye lagana lagane",
    "remove delete": "hatana hatane hataye hatao mitana",
    "export get out": "nikale nikalna nikalne nikalo",
    "see view": "dekhe dekhna dekhne dekhu dekh dikhega",
    "buy order": "kharidna kharide kharidne lena mangwana",
    "address location": "pata jagah",
    "deliver delivery": "pahunchega pahuchega pahunchte",
    "help": "madad sahayata",
    "talk contact": "baat sampark",
    "name": "naam",
    "own": "apna apni apne khud",
    "new": "naya nayi naye",
    "food": "khana khaana",
    "room": "kamra kamre",
    "problem": "dikkat pareshani samasya",
}
_ENGLISH = {hindi: english for english, row in _WORDS.items() for hindi in row.split()}
# Said in most sentences and says nothing about the subject.
_FILLER = frozenset(
    """hai hain ho hoti hota hote hoga hogi tha thi the ka ki ke ko se mein me par pe to toh bhi hi
    na ji aap aapka aapki aapke mera meri mere mujhe hum hame humein kar kare karen karein karna
    karne karte karta karti karo sakte sakta sakti hu hoon raha rahi rahe chahiye batao bataiye
    bata dijiye do de gaya gayi aur ya wala wali wale""".split()
)
_PHRASE_RE = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _PHRASES), key=len, reverse=True)) + r")\b"
)


def in_english(text: str) -> str:
    """The message's subject in English words, or "" when no word here is known."""
    said = " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())
    swapped, known = _PHRASE_RE.subn(lambda m: _PHRASES[m.group(1)], said)
    out = []
    for word in swapped.split():
        if word in _ENGLISH:
            known += 1
            out.append(_ENGLISH[word])
        elif word not in _FILLER:
            out.append(word)
    return " ".join(out) if known else ""
