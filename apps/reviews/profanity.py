"""
Offensive-language check for user-written text (App Store Guideline 1.2).

Matches whole words (EN exact set), word stems (EN prefixes), and Russian mat
roots with their common verb prefixes (за-, вы-, по-, на-, о- ...), so
"заебал", "охуел", "нахуй" are caught while "страхуй", "небо", "сукно" are not.
Kazakh users mostly swear with Russian mat; a few Kazakh roots are added too.

# ponytail: static word list, no obfuscation handling (f*ck, f.u.c.k).
# Swap for a moderation API if moderators see too much slipping through.
"""

import re

_EN_EXACT = frozenset(
    {
        "dick",
        "dicks",
        "cock",
        "cocks",
        "pussy",
        "pussies",
        "bastard",
        "bastards",
        "fag",
        "fags",
        "faggot",
        "faggots",
        "nigga",
        "niggas",
        "retard",
        "retards",
        "retarded",
        "twat",
        "twats",
        "wanker",
        "wankers",
        "prick",
        "pricks",
        # transliterated Russian / Kazakh
        "suka",
        "suki",
        "blya",
        "blyat",
        "blyad",
        "nahui",
        "nahuy",
        "pohui",
        "pohuy",
        "huy",
        "hui",
        "eblan",
        "sik",
        "kotak",
        # Russian whole words where a stem would hit innocent words (сукно, бляха)
        "сука",
        "суки",
        "суку",
        "сукой",
        "сучка",
        "сучки",
        "сучара",
        "сучий",
        "бля",
    }
)

# Listed above, but also real given names or surnames.
_NAMES = frozenset(
    {"dick", "dicks", "cock", "cocks", "hui", "huy", "sik", "suki", "kotak"}
)

_STEMS = re.compile(
    r"^(?:"
    # English
    r"fuck|motherfuck|shit|bullshit|cunt|bitch|whore|slut|asshole|dickhead|nigger"
    r"|pizd|ebat|ebal"
    # Russian mat roots, optionally behind a verb prefix
    r"|(?:за|вы|у|от|отъ|до|на|по|о|об|под|раз|рас|съ|въ|долбо)?"
    r"(?:еб|хуй|хуе|хуя|хую|хуи|пизд|бляд|блят)"
    r"|муда|муди|пидор|пидар|залуп|гандон|шлюх"
    # Kazakh
    r"|қотақ|котак|сігей|сігем|сікей|сиктир|сіктір|жалап|шешеңді"
    r")"
)

# Stems that also start real names (Shital, Slutsky, Мудассир, Ебру, Ебенезер). In a
# name they only count as one of the whole words below.
_NAME_LIKE_STEMS = re.compile(r"shit|slut|ebat|ebal|муда|муди|еб")
_OFFENSIVE_IN_NAMES = re.compile(
    r"shit(?:s|ty|ter|ters|head|heads|hole|holes|face|bag)?|slut(?:s|ty)?|ebat|ebal"
    r"|муда(?:к|ч)\w*|муди(?:ла|ло|лы)"
    r"|еб|еб(?:а|л)\w*|ебу|ебу(?:н|ч|т)\w*|еби(?:сь|те|тесь)"
)

_WORD = re.compile(r"\w+")


def contains_profanity(text: str, *, is_name: bool = False) -> bool:
    for word in _WORD.findall(text.lower().replace("ё", "е")):
        if is_name:
            if word in _NAMES:
                continue
            if _NAME_LIKE_STEMS.match(word) and not _OFFENSIVE_IN_NAMES.fullmatch(word):
                continue
        if word in _EN_EXACT or _STEMS.match(word):
            return True
    return False
