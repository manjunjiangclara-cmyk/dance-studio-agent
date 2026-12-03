"""Conservative language checks for single-session trial consent."""

import re

TRIAL = re.compile(r"\btrial\b", re.IGNORECASE)
BOOK_REQUEST = re.compile(
    r"(?:^|[.!?\n]\s+)(?:(?:yes|hi|hello)[, ]+)?"
    r"(?:please\s+(?:book|reserve)|(?:can|could|would) you\s+(?:book|reserve)|"
    r"(?:book|reserve)\s+(?:me|my place|my trial)|"
    r"i(?:['’]d like| would like| want) to (?:book|reserve))\b",
    re.IGNORECASE,
)
CONDITIONAL = re.compile(
    r"\b(?:no|not|don['’]t|do not|cannot|can['’]t|if|unless|but|instead|or|might|"
    r"before|maybe|how much|price|cost|fees?|whenever|ongoing|full term)\b",
    re.IGNORECASE,
)
ACCEPT = re.compile(
    r"(?:yes[,\s]+)?(?:please\s+)?(?:book (?:it|me in)|go ahead|please)"
    r"(?:[.! ]+thank(?:s| you))?[.! ]*",
    re.IGNORECASE,
)
OFFER = re.compile(
    r"\b(?:would you like|if you(?:['’]d| would) like|shall i)\b"
    r"[^.!?\n]{0,85}\b(?:book|reserve|join|try)\b",
    re.IGNORECASE,
)


def latest_text(body):
    lines = []
    for line in body.splitlines():
        if re.fullmatch(r"\s*On .+ wrote:\s*", line, re.I) or re.match(
            r"\s*(?:From:|--+\s*(?:Original Message|Forwarded message))", line, re.I
        ):
            break
        if not line.lstrip().startswith(">"):
            lines.append(line)
    return "\n".join(lines).strip()
