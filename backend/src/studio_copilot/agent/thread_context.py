"""Bound the model's view of one email thread while retaining source provenance."""

import os
import re
from functools import lru_cache
from pathlib import Path

from studio_copilot.documents.chunking.tokenizer import Tokenizer, default_cache

BODY_BUDGET = 6000
SUMMARY_BUDGET = 900
EXCERPT_BUDGET = 150

DEVICE_FOOTER = re.compile(r"^Sent from my (?:iPhone|iPad|Android)[.!]?$", re.I | re.M)
QUOTE_HEADER = re.compile(r"^On .+ wrote:$|^-{2,}\s*Original Message\s*-{2,}$", re.I)
CHOICE_REQUEST = re.compile(
    r"\b(?:take|choose|select|pick|prefer|go with|can do|book|works|from your"
    r"|offered|mentioned|please)\b"
    r"|我選|我选|可以|想要|你提|你說|你说",
    re.I,
)
FOLLOWUP_CHOICE = re.compile(
    r"\b(first|second|third|last)\s+(?:option|slot|time|session|one)\b"
    r"|(?:option|slot)\s*([123])\b|第\s*([一二三123])\s*(?:個|个|項|项|堂|場|场|時段|时段)",
    re.I,
)
FIRST_OFFER = re.compile(r"\b(?:first|initially|originally|original)\b|第一次|最初|原先", re.I)
LATEST_OFFER = re.compile(
    r"\b(?:latest|most recent|last) (?:set|list|email|message|offer)\b|最近|最新", re.I
)
OPTION_SLOT = re.compile(
    r"\b(?:mon(?:day)?|tue(?:sday)?|wed(?:nesday)?|thu(?:rsday)?|fri(?:day)?|sat(?:urday)?|"
    r"sun(?:day)?)\b|(?:週|周|星期)[一二三四五六日天]",
    re.I,
)
CALENDAR_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
OPTION_MARKER = re.compile(r"(?im)^\s*(?:option\s*)?[1-9][.)\]:-]\s+|\boption\s+[1-9]\b")
CLOCK_TIME = re.compile(r"\b(?:[01]?\d|2[0-3]):[0-5]\d\b|\b\d{1,2}\s*(?:am|pm)\b", re.I)
ABSENCE = re.compile(
    r"\b(?:miss(?:ed|ing)?|absen(?:t|ce)|can't attend|cannot attend|won't (?:be able to )?attend)\b"
    r"|缺席|請假|请假|不能上課|不能上课",
    re.I,
)
REQUEST_DETAIL = re.compile(
    r"\b(?:instead|actually|change|confirm|prefer|available|option|make[- ]?up)\b|"
    r"[?？]|改成|改為|改为|確認|确认|補課|补课",
    re.I,
)
CONTEXT_WARNING = "Confirm the earlier email or option before proposing a booking."
OVERSIZED_WARNING = (
    "The latest email exceeds the drafting limit. Read the full email before replying."
)


@lru_cache(maxsize=4)
def _tokenizer(cache: str | None, fallback: Path):
    for path in dict.fromkeys([Path(cache) if cache else fallback, fallback]):
        try:
            return Tokenizer(path)
        except (OSError, ValueError):
            continue
    return None


def _normalize(text: str) -> str:
    return " ".join(text.split()).casefold()


def _without_repeated_quotes(body: str, earlier: list[str]) -> str:
    retained = []
    in_quote = False
    for line in DEVICE_FOOTER.sub("", body).splitlines():
        if QUOTE_HEADER.fullmatch(line.strip()):
            in_quote = True
            retained.append(line)
            continue
        quoted = line.lstrip().startswith(">")
        candidate = _normalize(line.lstrip().lstrip("> ")) if quoted or in_quote else ""
        if candidate and any(candidate in old for old in earlier):
            if retained and QUOTE_HEADER.fullmatch(retained[-1].strip()):
                retained.pop()
            continue
        if in_quote and not quoted and candidate:
            in_quote = False
        retained.append(line)
    return "\n".join(retained).strip()


def _option_count(body: str) -> int:
    if markers := OPTION_MARKER.findall(body):
        return len(markers)
    if not REQUEST_DETAIL.search(body):
        return 0
    return max(
        len({value.casefold() for value in pattern.findall(body)})
        for pattern in (OPTION_SLOT, CLOCK_TIME, CALENDAR_DATE)
    )


def _excerpt(message: dict, prefix) -> str:
    parts = re.split(r"\n+|(?<=[.!?。！？])\s+", message["body"])
    details = [
        part.strip()
        for part in parts
        if ABSENCE.search(part) or REQUEST_DETAIL.search(part) or OPTION_SLOT.search(part)
    ]
    return prefix(" … ".join(details) if details else message["body"], EXCERPT_BUDGET)


def prepare_thread_context(messages: list[dict], source_id: str) -> dict:
    tokenizer = _tokenizer(os.environ.get("STUDIO_TOKENIZER_CACHE"), default_cache())

    def count(text: str) -> int:
        # A UTF-8 byte count is a conservative bound if a standalone install lacks the vocabulary.
        return tokenizer.count(text) if tokenizer else len(text.encode("utf-8"))

    def prefix(text: str, limit: int) -> str:
        if count(text) <= limit:
            return text
        if tokenizer:
            return tokenizer.prefix(text, limit)
        return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")

    normalized, cleaned = [], []
    for message in messages:
        body = _without_repeated_quotes(message["body"], normalized) or message["body"]
        cleaned.append({**message, "body": body})
        normalized.append(_normalize(body))

    source = next(message for message in cleaned if message["id"] == source_id)
    prior = [message for message in cleaned if message["id"] != source_id]
    sizes = {message["id"]: count(message["body"]) for message in cleaned}
    oversized = sizes[source_id] > BODY_BUDGET
    compact = sum(sizes.values()) > BODY_BUDGET
    warning = OVERSIZED_WARNING if oversized else None
    priority = []
    option_source_id = None
    if (
        not oversized
        and CHOICE_REQUEST.search(source["body"])
        and (choice := FOLLOWUP_CHOICE.search(source["body"]))
    ):
        ordinal = next(value for value in choice.groups() if value).lower()
        required = {"first": 1, "1": 1, "一": 1, "third": 3, "3": 3, "三": 3}.get(ordinal, 2)
        offers = [
            (message, size)
            for message in prior
            if message["kind"] == "teacher_response" and (size := _option_count(message["body"]))
        ]
        # The ordinal itself does not identify the email that supplied the options.
        reference = source["body"][: choice.start()] + source["body"][choice.end() :]
        if offers and (len(offers) == 1 or FIRST_OFFER.search(reference)):
            original, available = offers[0]
        elif offers and LATEST_OFFER.search(reference):
            original, available = offers[-1]
        else:
            original, available = None, 0
        if original is not None and available >= required:
            priority.append(original)
            option_source_id = original["id"]
        else:
            warning = CONTEXT_WARNING

    if compact:
        notices = [
            message
            for message in prior
            if message["kind"] == "student_email" and ABSENCE.search(message["body"])
        ]
        # Keep a likely absence notice available for the existing exact ID and database checks.
        priority.extend(notices[-1:])

    visible, recovered, summary = {source_id}, [], []
    if oversized:
        source = {**source, "body": prefix(source["body"], BODY_BUDGET)}
    elif not compact:
        visible.update(sizes)
    else:
        remaining = BODY_BUDGET - sizes[source_id]
        for message in priority:
            message_id = message["id"]
            if sizes[message_id] <= remaining:
                visible.add(message_id)
                recovered.append(message_id)
                remaining -= sizes[message_id]
            elif message["kind"] == "teacher_response":
                warning = CONTEXT_WARNING
                option_source_id = None

        reserve = min(SUMMARY_BUDGET, remaining)
        for message in reversed(prior):
            message_id = message["id"]
            if message_id not in visible and sizes[message_id] <= remaining - reserve:
                visible.add(message_id)
                remaining -= sizes[message_id]

        for message in reversed(prior):
            if reserve == 0:
                break
            if message["id"] in visible:
                continue
            excerpt = _excerpt(message, prefix)
            size = count(excerpt)
            if not excerpt or size > reserve:
                continue
            entry = {
                "message_id": message["id"],
                "kind": message["kind"],
                "occurred_at": message["occurred_at"],
                "excerpt": excerpt,
            }
            if "delivery" in message:
                entry["delivery"] = message["delivery"]
            summary.append(entry)
            reserve -= size
        summary.reverse()

    selected = [
        source if message["id"] == source_id else message
        for message in cleaned
        if message["id"] in visible
    ]
    return {
        "source": source,
        "history": [message for message in selected if message["kind"] == "student_email"],
        "approved_replies": [
            message for message in selected if message["kind"] == "teacher_response"
        ],
        "thread_summary": summary,
        "thread_context": {
            "status": "needs_confirmation" if warning else "summarized" if compact else "complete",
            "source_message_ids": [message["id"] for message in selected],
            "summary_source_message_ids": [entry["message_id"] for entry in summary],
            "recovered_message_ids": recovered,
            **({"option_source_message_id": option_source_id} if option_source_id else {}),
            **({"warning": warning} if warning else {}),
        },
    }
