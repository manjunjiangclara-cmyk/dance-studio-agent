"""Read and validate teacher-reviewable absence notices and one-off trials."""

import re
from calendar import month_name
from datetime import UTC, date, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from studio_copilot.administration.service import conflict, require
from studio_copilot.agent.contracts import Draft
from studio_copilot.agent.draft_voice import student_greeting
from studio_copilot.agent.makeup import (
    WorkspaceMakeupReader,
    _date,
    _local_time,
    _notice_digest,
    _snapshot,
    approved_absence,
    evidence_result,
    match_original_session,
)
from studio_copilot.agent.proposals import confirmation_body, session_description
from studio_copilot.agent.tools import enrolments
from studio_copilot.agent.trial_language import (
    ACCEPT,
    BOOK_REQUEST,
    CONDITIONAL,
    TRIAL,
    latest_text,
)
from studio_copilot.bookings.service import add_session_member, session_booking_issue
from studio_copilot.persistence.models import (
    AgentRun,
    ClassSession,
    Conversation,
    Location,
    Message,
    SessionAction,
    Student,
    StudioClass,
)

ACTION_FLOWS = {"absence_notice", "trial_booking"}
MONTHS = "|".join(month_name[1:])
WEEKDAYS = "monday|tuesday|wednesday|thursday|friday|saturday|sunday"
POLITE_LINE = re.compile(
    r"(?:(?:hi|hello|dear)(?: [a-z'-]+){0,4},|(?:hi|hello|thanks|thank you)[ ,.!]*)",
    re.IGNORECASE,
)


def _details(session):
    location = session.regular_class.location
    return {
        **_snapshot(session),
        "location_name": location.name,
        "prerequisites": session.regular_class.prerequisites,
    }


def _local_start(session):
    return session.starts_at.astimezone(ZoneInfo(session.regular_class.location.timezone))


def _labels(session):
    return session.regular_class.name, session.regular_class.location.name, _local_start(session)


def _absence(reader, source, parsed):
    day = _date(parsed.get("absence_date"))
    items = reader.tool("get_enrolments", {"on_date": day.isoformat()})["items"] if day else []
    session, issue = match_original_session(
        reader, reader.student_id, day, items, parsed, notice=source
    )
    if issue:
        return None, issue
    return session, None


def _fold(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


CLOCK = re.compile(
    r"(?<![\d:])(?:(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*([ap])\.?m\.?\b"
    r"|([01]\d|2[0-3]):([0-5]\d)(?![\d:]))",
    re.IGNORECASE,
)


def _time_was_stated(text, start):
    clocks = set()
    for hour, minute, period, hour24, minute24 in CLOCK.findall(text):
        if period:
            clocks.add((int(hour) % 12 + (12 if period.lower() == "p" else 0), int(minute or 0)))
        else:
            clocks.add((int(hour24), int(minute24)))
    return clocks == {(start.hour, start.minute)}


def _named_in_request(session, text, reference_at):
    start = _local_start(session)
    local_reference = reference_at.astimezone(start.tzinfo).date()
    days_ahead = (start.date() - local_reference).days
    explicit_dates = set(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text))
    written_dates = re.findall(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + MONTHS + r")(?:(?:,\s*|\s+)(\d{4}))?\b",
        text,
        re.IGNORECASE,
    )
    if any(
        int(day) != start.day
        or month.casefold() != start.strftime("%B").casefold()
        or (year and int(year) != start.year)
        for day, month, year in written_dates
    ):
        return False
    weekdays = {value.casefold() for value in re.findall(rf"\b({WEEKDAYS})\b", text, re.I)}
    if weekdays and weekdays != {start.strftime("%A").casefold()}:
        return False
    if not (explicit_dates or written_dates) and re.search(r"\bnext\s+", text, re.I):
        return False
    if explicit_dates and explicit_dates != {start.date().isoformat()}:
        return False
    dated = (
        bool(explicit_dates)
        or bool(written_dates)
        or (days_ahead == 0 and re.search(r"\btoday\b", text, re.I))
        or (days_ahead == 1 and re.search(r"\btomorrow\b", text, re.I))
        or (0 <= days_ahead < 7 and re.search(rf"\b{start:%A}\b", text, re.I))
    )
    name = session.regular_class.name
    levels = set(re.findall(r"\blevel\s*([0-9]+)\b", text, re.IGNORECASE))
    class_stated = len(levels) <= 1 and any(
        f" {_fold(label)} " in f" {_fold(text)} "
        for label in (name, name.split(" · ")[0], session.regular_class.level)
    )
    return dated and _time_was_stated(text, start) and class_stated


def _previous_reply(db, source):
    reply = db.scalar(
        select(Message)
        .where(
            Message.conversation_id == source.conversation_id,
            Message.kind == "teacher_response",
            Message.created_at < source.created_at,
            Message.occurred_at <= source.occurred_at,
        )
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
    )
    if reply is None:
        return None
    earlier_student = db.scalar(
        select(Message.id)
        .where(
            Message.conversation_id == source.conversation_id,
            Message.kind == "student_email",
            Message.created_at > reply.created_at,
            Message.created_at < source.created_at,
        )
        .limit(1)
    )
    if earlier_student is not None:
        return None
    run = db.scalar(select(AgentRun).where(AgentRun.approved_response_id == reply.id))
    return reply if run else None


def _previous_offer(db, source):
    reply = _previous_reply(db, source)
    if reply is None:
        return None
    run = db.scalar(select(AgentRun).where(AgentRun.approved_response_id == reply.id))
    offer = run.draft_details.get("trial_offer") if run else None
    if not offer or run.draft_details.get("body") != reply.body:
        return None
    session = db.get(ClassSession, UUID(offer["id"]))
    if session is None or offer != _details(session) or _offer_text(session) not in reply.body:
        return None
    return session


def _booking_clause(text, quote):
    statements = [
        part.strip()
        for part in re.split(r"(?<![ap]\.m\.)(?<=[.!?])\s+|[;\n]+", text, flags=re.IGNORECASE)
        if part.strip() and not POLITE_LINE.fullmatch(part.strip())
    ]
    if len(statements) != 1:
        return None
    clause = statements[0]
    if quote.casefold() not in clause.casefold() or not BOOK_REQUEST.search(clause):
        return None
    if re.search(r"\b(?:and|instead of)\b", clause, re.IGNORECASE):
        return None
    return clause


def _venue_matches(session, clause, class_name):
    venue = session.regular_class.location.name
    names = {_fold(venue), _fold(venue.split(" · ")[-1])}
    mentions = re.findall(
        r"\b(?:at|in)\s+(.+?)(?=\s+\b(?:on|at|in|for)\b|[,;!?]|$)",
        clause,
        re.IGNORECASE,
    )
    for clock in CLOCK.finditer(clause):
        suffix = re.match(r"\s*,\s*(?:at\s+|in\s+)?([^;!?]+)", clause[clock.end() :], re.I)
        if suffix:
            qualifier = _fold(suffix[1]).removesuffix(" please")
            if qualifier and qualifier != "please" and qualifier not in names:
                return False
    class_labels = {
        _fold(class_name),
        _fold(session.regular_class.name),
        _fold(session.regular_class.level),
    }
    for mention in mentions:
        plain = re.sub(r"\s+please[.!]?$", "", mention, flags=re.IGNORECASE)
        if CLOCK.fullmatch(plain.rstrip(". ")) or _fold(plain) in class_labels:
            continue
        if _fold(plain) not in names:
            return False
    return True


def _prior_trial(db, student_id):
    return db.scalar(
        select(SessionAction.id)
        .where(
            SessionAction.student_id == student_id,
            SessionAction.kind == "trial_booking",
        )
        .limit(1)
    )


def _accepted_reply_candidate(reader, source, parsed, reply):
    """Resolve a single explicit offer in an approved reply against the timetable."""
    if not reply:
        return None
    body = reply.body.strip()
    parts = [part.strip() for part in re.split(r"(?<=[.!?])\s+", body) if part.strip()]
    if len(parts) < 2 or not re.fullmatch(
        r"Would you like me to book (?:that|this) class\?", parts[-1], re.I
    ):
        return None
    offered = parts[-2].rstrip(".")
    if ";" in offered:
        return None
    if re.search(
        r"\b(?:not|isn't|isn’t|no|if|unless|maybe|or|instead|cancelled|canceled|full|"
        r"fully booked|unavailable)\b",
        offered,
        re.I,
    ):
        return None
    levels = set(re.findall(r"\blevel\s*(\d+)\b", body, re.I))
    name = parsed.get("class_name") or ""
    parsed_levels = set(re.findall(r"\blevel\s*(\d+)\b", name, re.I))
    if len(levels) != 1 or parsed_levels != levels:
        return None
    level = next(iter(levels))
    date_start = rf"(?:on\s+)?(?:{WEEKDAYS}|\d{{1,2}}\b|\d{{4}}-)"
    if re.match(
        rf"level\s*{re.escape(level)}(?: class)? (?:is|meets|runs)\s+{date_start}",
        offered,
        re.I,
    ):
        if any(re.search(rf"\blevel\s*{re.escape(level)}\b", part, re.I) for part in parts[:-2]):
            return None
    else:
        # Only resolve this specific reference to the immediately preceding
        # no-class-next-week statement; never attach an unrelated earlier level.
        if (
            len(parts) < 3
            or not re.fullmatch(rf"the next listed class is\s+{date_start}.+", offered, re.I)
            or not re.fullmatch(
                rf"there (?:isn't|isn’t|is not) a level\s*{re.escape(level)} class listed "
                r"next week(?:\s*\([^()]+\))?\.",
                parts[-3],
                re.I,
            )
        ):
            return None
    day, clock = _date(parsed.get("local_date")), _local_time(parsed.get("local_time"))
    location = parsed.get("location_name")
    if not day or not clock or not location:
        return None
    # An abbreviated range such as 4–5 pm states the start as well as the end.
    offered = re.sub(
        r"\b(\d{1,2})(?::([0-5]\d))?\s*[–-]\s*\d{1,2}(?::[0-5]\d)?\s*([ap])\.?m\.?\b",
        lambda m: f"{m[1]}{':' + m[2] if m[2] else ''} {m[3]}m",
        offered,
        flags=re.I,
    )
    clause = f"Level {level} {offered}"
    result = reader.tool(
        "search_sessions",
        {
            "from_date": day.isoformat(),
            "to_date": day.isoformat(),
            "weekday": None,
            "level": None,
            "location_id": None,
        },
    )
    if result.get("next_cursor") or result.get("error"):
        return None
    matches = []
    for item in result.get("items", []):
        session = reader.session(UUID(item["id"]))
        if (
            _local_start(session).time() == clock
            and _fold(location)
            in {
                _fold(session.regular_class.location.name),
                _fold(session.regular_class.location.name.split(" · ")[-1]),
            }
            and _named_in_request(session, clause, reply.occurred_at)
            and _venue_matches(session, clause, name)
            and any(
                _fold(offered).endswith(f" {_fold(label)}")
                for label in (
                    session.regular_class.location.name,
                    session.regular_class.location.name.split(" · ")[-1],
                )
            )
        ):
            matches.append(session)
    if len(matches) != 1:
        return None
    session = matches[0]
    if _fold(name) not in {_fold(session.regular_class.level), _fold(session.regular_class.name)}:
        return None
    return session


def _trial_candidate(reader, source, parsed, previous_offer=None, previous_reply=None):
    text = latest_text(source.body)
    quote = parsed.get("request_quote")
    if not quote or quote.casefold() not in text.casefold() or CONDITIONAL.search(text):
        return None
    if parsed.get("accepts_offer"):
        if not ACCEPT.fullmatch(text):
            return None
        verified = (
            previous_offer(source)
            if previous_offer is not None
            else _previous_offer(reader.db, source)
        )
        if verified:
            return verified
        if not all(
            parsed.get(key) for key in ("class_name", "local_date", "local_time", "location_name")
        ):
            return None
        reply = (
            previous_reply(source)
            if previous_reply is not None
            else _previous_reply(reader.db, source)
        )
        return _accepted_reply_candidate(reader, source, parsed, reply)
    clause = _booking_clause(text, quote)
    if clause is None:
        return None
    day, clock = _date(parsed.get("local_date")), _local_time(parsed.get("local_time"))
    name = parsed.get("class_name")
    if day is None or clock is None or not name or not date.min.year < day.year < date.max.year:
        return None
    location = parsed.get("location_name")
    normalized = f" {_fold(clause)} "
    if f" {_fold(name)} " not in normalized or (
        location and f" {_fold(location)} " not in normalized
    ):
        return None
    result = reader.tool(
        "search_sessions",
        {
            "from_date": day.isoformat(),
            "to_date": day.isoformat(),
            "weekday": None,
            "level": None,
            "location_id": None,
        },
    )
    if result.get("next_cursor"):
        return None
    matches = []
    for item in result["items"]:
        session = reader.session(UUID(item["id"]))
        if (
            _local_start(session).time() == clock
            and _fold(name)
            in {
                _fold(session.regular_class.name),
                _fold(session.regular_class.name.split(" · ")[0]),
                _fold(session.regular_class.level),
            }
            and (
                not location
                or _fold(location)
                in {
                    _fold(session.regular_class.location.name),
                    _fold(session.regular_class.location.name.split(" · ")[-1]),
                }
            )
            and _named_in_request(session, clause, source.occurred_at)
            and _venue_matches(session, clause, name)
        ):
            matches.append(session)
    return matches[0] if len(matches) == 1 else None


def _placement_allowed(student, session, policy, feedback):
    cls = session.regular_class
    order = [level.casefold() for level in policy.get("level_order", [])]
    level = cls.level.casefold()
    recorded = (student.highest_level or "").casefold()
    beginner = bool(order and level == order[0])
    recorded_placement = (
        level in order and recorded in order and order.index(recorded) >= order.index(level)
    )
    if not cls.prerequisites and (beginner or recorded_placement):
        return True
    last_line = feedback.strip().splitlines()[-1] if feedback.strip() else ""
    return last_line.casefold() == f"Trial placement confirmed: {cls.name}".casefold()


def gather_action(engine, state):
    context = state["context"]
    student_id, source_id = UUID(context["student"]["id"]), UUID(context["source"]["id"])
    with Session(engine) as db:
        reader = WorkspaceMakeupReader(db, student_id, source_id, context["policy"])
        return gather_action_from_reader(
            reader,
            state,
            now=datetime.now(UTC),
            booking_issue=lambda session, now: session_booking_issue(db, student_id, session, now),
            prior_trial=lambda: bool(_prior_trial(db, student_id)),
            student=lambda: require(db, Student, student_id),
            absence_recorded=lambda session: (
                approved_absence(db, student_id, session.id) is not None
            ),
        )


def gather_action_from_reader(
    reader,
    state,
    *,
    now,
    booking_issue,
    prior_trial,
    student,
    absence_recorded,
    previous_offer=None,
    previous_reply=None,
):
    """Apply the same action checks to a record reader and its persistence adapter."""
    context = state["context"]
    source_id = UUID(context["source"]["id"])
    flow, parsed = state["flow"], state["interpretation"]
    source = reader.source(source_id)
    needs_placement = False
    if flow == "absence_notice":
        session, issue = _absence(reader, source, parsed)
    else:
        session = _trial_candidate(reader, source, parsed, previous_offer, previous_reply)
        issue = "Ask the student to confirm one trial class, date and start time."
        if session:
            issue = booking_issue(session, now)
            if prior_trial():
                issue = "A first trial is already recorded. The teacher can review any changes."
            if not issue and not _placement_allowed(
                student(), session, context["policy"], state.get("feedback", "")
            ):
                needs_placement = True
                issue = (
                    "Confirm the level and prerequisites in revision feedback. Enter "
                    f"Trial placement confirmed: {session.regular_class.name}"
                )
    details = _details(session) if session else None
    result = {
        "kind": flow,
        "session": details,
        "issue": issue,
        "needs_placement": needs_placement,
        "source_id": str(source.id),
        "source_digest": _notice_digest(source),
        "references": ["message:" + str(source.id)]
        + (["session:" + str(session.id)] if session else []),
    }
    if flow == "trial_booking" and session and not issue:
        result["placement_feedback"] = state.get("feedback", "")
    if flow == "absence_notice" and session and not issue:
        result["already_recorded"] = absence_recorded(session)
        result["releases_seat"] = not result["already_recorded"] and _absence_is_future(
            session, source, now
        )
    return {
        "evidence": [{"tool": "verify_session_action", "arguments": {}, "result": result}],
        "warnings": [issue] if issue else [],
        "document_answers_enabled": False,
    }


def _absence_is_future(session, source, now):
    return session.starts_at > max(now, source.occurred_at)


def _action_proposal(result):
    proposal = {"kind": result.get("kind"), "session": result.get("session")}
    if "releases_seat" in result:
        proposal["releases_seat"] = result["releases_seat"]
    return proposal


def _action_body(kind, details, name, *, releases_seat=False):
    start = datetime.fromisoformat(details["starts_at"]).astimezone(ZoneInfo(details["timezone"]))
    labels = details["class_name"], details["location_name"], start
    if kind == "trial_booking":
        return confirmation_body(*labels, name)
    description = session_description(*labels)
    action = "cancelled your booking" if releases_seat else "recorded your absence notice"
    return (
        f"{student_greeting(name)}\n\nThanks for letting me know. I've {action} for {description}."
    )


def action_draft(state):
    result = evidence_result(state["evidence"], "verify_session_action")
    flow = state["flow"]
    name = state["context"]["student"].get("name")
    session = result.get("session")
    issue = result.get("issue")
    if not session or issue:
        if flow == "absence_notice":
            reply = (
                "Thanks for letting me know. Could you confirm which class and date you'll miss?"
            )
        elif session:
            reply = "Thanks for your interest in a trial. I can't confirm that session yet."
        else:
            reply = (
                "Thanks for your interest in a trial. Could you confirm the class, date "
                "and start time you'd like to book?"
            )
        return Draft(
            body=f"{student_greeting(name)}\n\n{reply}",
            rationale=issue or "The request could not be verified.",
            references=result.get("references", []),
            questions=[issue] if issue else [],
            review_concerns=[issue] if result.get("needs_placement") else [],
        ).model_dump(mode="json")
    draft = Draft(
        body=_action_body(flow, session, name, releases_seat=result.get("releases_seat", False)),
        rationale="The class and source request were verified against studio records.",
        questions=[],
        references=result["references"],
    ).model_dump(mode="json")
    if not result.get("already_recorded"):
        draft["action_proposal"] = _action_proposal(result)
    return draft


def _offer_text(session):
    return f"Would you like me to book a trial for {session_description(*_labels(session))}?"


def trial_offer(engine, state, draft):
    student_id = UUID(state["context"]["student"]["id"])
    with Session(engine) as db:
        return trial_offer_from_records(
            state,
            draft,
            lambda session_id: db.get(ClassSession, UUID(session_id)),
            lambda session: session_booking_issue(db, student_id, session, datetime.now(UTC)),
        )


def trial_offer_from_records(state, draft, get_session, booking_issue):
    source = latest_text(state["context"]["source"]["body"])
    if (
        state.get("flow") != "enquiry"
        or state.get("routing", {}).get("intents") != ["new_student_enquiry"]
        or not TRIAL.search(source)
        or not re.search(
            r"\b(?:availability|available|spaces?|spots?|places?|room)\b", source, re.I
        )
        or len(draft.answers) != 1
        or draft.answers[0].status != "answered"
    ):
        return None
    searches = [item["result"] for item in state["evidence"] if item["tool"] == "search_sessions"]
    if not searches or any(result.get("next_cursor") or result.get("error") for result in searches):
        return None
    ids = {item["id"] for result in searches for item in result.get("items", [])}
    if len(ids) != 1:
        return None
    session = get_session(next(iter(ids)))
    if not session or booking_issue(session):
        return None
    draft.body = f"{draft.body.rstrip()}\n\n{_offer_text(session)}"
    return _details(session)


def commit_action(db, run, proposal, body):
    verified = evidence_result(run.evidence, "verify_session_action")
    kind = run.interpretation.get("flow")
    expected = _action_proposal(verified)
    releases_seat = expected.get("releases_seat", False)
    if (
        kind not in ACTION_FLOWS
        or verified.get("kind") != kind
        or verified.get("issue")
        or proposal != expected
        or not expected["session"]
        or verified.get("already_recorded")
    ):
        conflict("Regenerate the draft: this action is missing verified evidence.")
    conversation = require(db, Conversation, run.conversation_id)
    student = require(db, Student, conversation.student_id, lock=True)
    source = require(db, Message, run.source_message_id, lock=True)
    if (
        source.kind != "student_email"
        or source.conversation_id != conversation.id
        or verified["source_id"] != str(source.id)
        or verified["source_digest"] != _notice_digest(source)
    ):
        conflict("The source email changed. Regenerate the draft before approval.")
    reader = WorkspaceMakeupReader(db, student.id, source.id, run.policy_snapshot)
    session_id = UUID(proposal["session"]["id"])
    session = db.get(ClassSession, session_id)
    if session is None:
        conflict("The session changed. Regenerate the draft before approval.")
    cls = require(db, StudioClass, session.class_id, lock=True)
    session = require(db, ClassSession, session_id, lock=True)
    require(db, Location, cls.location_id, lock=True)
    if _details(session) != proposal["session"] or body != _action_body(
        kind, proposal["session"], student.display_name, releases_seat=releases_seat
    ):
        conflict("The session or confirmation changed. Regenerate the draft before approval.")
    if kind == "absence_notice":
        day = _date(run.interpretation.get("absence_date"))
        original, issue = match_original_session(
            reader, student.id, day, enrolments(student, day), run.interpretation, notice=source
        )
        if issue or original.id != session.id:
            conflict(
                "The original class or enrolment changed. Regenerate the draft before approval."
            )
        if approved_absence(db, student.id, session.id):
            conflict("An absence notice is already recorded. Regenerate the draft before approval.")
        if releases_seat != _absence_is_future(session, source, datetime.now(UTC)):
            conflict("The cancellation no longer matches this session. Regenerate the draft.")
        if releases_seat:
            session.students.remove(student.id)
    else:
        if _prior_trial(db, student.id):
            conflict("A first trial is already recorded. Ask the teacher to review any changes.")
        candidate = _trial_candidate(reader, source, run.interpretation)
        if (
            candidate is None
            or candidate.id != session.id
            or not _placement_allowed(
                student, session, run.policy_snapshot, verified.get("placement_feedback", "")
            )
        ):
            conflict(
                "The trial request or placement changed. Regenerate the draft before approval."
            )
        add_session_member(db, student.id, session)
    db.add(
        SessionAction(
            kind=kind,
            student_id=student.id,
            session_id=session.id,
            source_message_id=source.id,
            approved_run_id=run.id,
            received_at=source.occurred_at,
            source_digest=_notice_digest(source),
            released_roster_seat=releases_seat,
        )
    )
