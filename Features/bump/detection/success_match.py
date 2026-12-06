"""Does this text read as a successful bump from THIS bump bot?

A plain module (no ``setup()``), so the cog loader leaves it alone. The phrases live in
``storage/sub_systems/bump_config.SUCCESS_PHRASES``, one list per bump bot. The caller
has already resolved WHICH bot sent the message from its author or webhook id
(``BumpHandler._resolve_bot_info``); this only decides whether that bot's message says
the bump worked. Text arrives already normalized by ``BumpHandler.extract_all_text``
(lowercase, zero-width characters removed, whitespace collapsed within each line, one
newline kept between the parts of the message: embed title, description, fields, ...).

A phrase counts only:
- for the bot it belongs to - one bot's wording never matches another bot's message;
- as whole words - "successful bump" is not found inside "unsuccessful bump", and a
  hyphen or apostrophe joined to it makes it part of a longer word;
- when it is not negated - "not", "no", "never", "without", "cannot" or a "...n't" word
  among the three words just before it, in the same clause, cancels it. A clause ends at
  punctuation, at a line break (so an embed title "No Cooldown" never cancels the
  description "Bump done!" under it) and at a dash with spaces around it ("Not a
  drill - Bump done!").
"""

import re

from storage.sub_systems.bump_config import SUCCESS_PHRASES

# Words that turn the phrase after them into its opposite ("not successful bump").
_NEGATORS = frozenset({"not", "no", "never", "without", "cannot", "nor"})
# How many words before a phrase are checked for a negator.
_NEGATION_WINDOW = 3
# What ends a clause: a negator on the other side of it belongs to something else
# ("Don't forget: bump done!"). Punctuation, a line break (a part boundary kept by
# the normalizer), and a hyphen, en dash or em dash with whitespace on both sides.
_CLAUSE_BREAK = re.compile(r"[.!?;:,()\[\]\n]|\s[-\u2013\u2014]+\s")
_WORD = re.compile(r"[\w'’]+")


def _compile(phrase: str) -> re.Pattern:
    words = phrase.lower().split()
    body = r"\s+".join(re.escape(word) for word in words)
    return re.compile(rf"(?<![\w'’-]){body}(?![\w'’-])")


_PATTERNS = {
    bot_name: tuple(_compile(phrase) for phrase in phrases)
    for bot_name, phrases in SUCCESS_PHRASES.items()
}


def _is_negated(text: str, start: int) -> bool:
    clause = _CLAUSE_BREAK.split(text[:start])[-1]
    for word in _WORD.findall(clause)[-_NEGATION_WINDOW:]:
        if word in _NEGATORS or word.endswith("n't") or word.endswith("n’t"):
            return True
    return False


def why_not_bump_success(bot_name: str, text: str):
    """None when ``text`` reads as a success from ``bot_name``, else why not.

    The reason is a fixed category, never the text, so it is safe to log:
    "no text", "no success phrase" (none of this bot's phrases as whole words) or
    "success phrase negated". An unknown bot has no phrases, so nothing it posts
    reads as a bump.
    """
    if not text:
        return "no text"
    found = False
    for pattern in _PATTERNS.get(bot_name, ()):
        for match in pattern.finditer(text):
            if not _is_negated(text, match.start()):
                return None
            found = True
    return "success phrase negated" if found else "no success phrase"


def is_bump_success(bot_name: str, text: str) -> bool:
    """True when ``text`` holds one of ``bot_name``'s success phrases, not negated."""
    return why_not_bump_success(bot_name, text) is None
