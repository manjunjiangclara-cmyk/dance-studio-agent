"""Mandatory read-only makeup verification, candidate checks, and approval revalidation.

The model extracts a request; it cannot skip these checks or grant entitlement.
Verification and candidate results are retained as evidence in existing run/checkpoint storage.
"""

import hashlib
import re
from datetime import UTC, date, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from studio_copilot.administration.service import conflict, require
from studio_copilot.agent.tools import execute_tool
from studio_copilot.persistence.models import (
    AgentRun,
    ClassSession,
    Conversation,
    Enrolment,
    Message,
    SessionAction,
    SessionAttendance,
    Student,
    StudioClass,
)


def evidence_result(evidence: list[dict], name: str) -> dict:
    return next((e["result"] for e in evidence if e.get("tool") == name), {})


def validated_candidate_ids(evidence: list[dict]) -> set[UUID]:
    if not evidence_result(evidence, "verify_makeup_request").get("verified"):
        return set()
    validation = evidence_result(evidence, "validate_makeup_candidates")
    if validation.get("ambiguous") or validation.get("search_incomplete"):
        return set()
    ids = validation.get("valid_session_ids", [])
    searched = {
        s.get("id")
        for e in evidence
        if e.get("tool") == "search_sessions"
        for s in e.get("result", {}).get("items", [])
    }
    validated = set()
    for value in ids:
        if value not in searched:
            continue
        try:
            validated.add(UUID(value))
        except (TypeError, ValueError):
            continue
    return validated


def _date(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _local_time(value):
    try:
        result = time.fromisoformat(value)
        return result if result.tzinfo is None else None
    except (TypeError, ValueError):
        return None


def _notice_digest(message: Message) -> str:
    return hashlib.sha256(
        (message.body + "\n" + message.occurred_at.isoformat()).encode()
    ).hexdigest()


def _explicit_absence_notice(message: Message, day: date) -> bool:
    """Accept only bounded statements; unfamiliar or conflicting text needs review."""
    date_text = re.escape(day.isoformat())
    weekday = day.strftime("%A")
    statement = (
        r"i\s+(?:will\s+miss|missed|cannot\s+attend|can't\s+attend)\s+"
        rf"(?:my\s+(?:{weekday}\s+)?class\s+on\s+{date_text}|{weekday}\s+{date_text})"
    )
    question = (
        r"(?:can|could)\s+i\s+(?:make\s+it\s+up"
        r"(?:\s+(?:(?:on|in)\s+)?(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
        r"(?:\s+level\s+\d+\s+on)?(?:\s+\d{4}-\d{2}-\d{2})?"
        r"(?:\s+at\s+\d{1,2}(?::\d{2})?\s*(?:am|pm))?"
        r"|\s+on\s+\d{4}-\d{2}-\d{2})?"
        r"|attend\s+\d{4}-\d{2}-\d{2}(?:\s+instead)?)"
    )
    return (
        re.fullmatch(
            rf"\s*{statement}\s*[.!]?(?:\s+{question}\s*[?]?)?\s*",
            message.body,
            flags=re.IGNORECASE,
        )
        is not None
    )


def _next_class_notice(message):
    return bool(
        re.fullmatch(
            r"\s*(?:(?:hi|hello)(?:\s+there)?[,!.]?\s+)?"
            r"i(?:\s+(?:am going to|am gonna|will)\s+miss|"
            r"'m going to\s+miss|'ll\s+miss|\s+(?:cannot|can't)\s+(?:attend|make))\s+"
            r"(?:(?:my|the)\s+)?next\s+class\s*[.!]?"
            r"(?:\s+(?:can|could)\s+i\s+(?:book\s+a\s+makeup|make\s+it\s+up)\s*\?)?"
            r"(?:\s+(?:thanks|thank you)[.!]?)?\s*",
            message.body,
            re.IGNORECASE,
        )
    )


def _next_enrolled_session(reader, student_id, notice):
    candidates = []
    enrolments_by_day = {}
    sessions = sorted(
        reader.upcoming_sessions(student_id, notice.occurred_at), key=lambda item: item.starts_at
    )
    for session in sessions:
        if candidates and session.starts_at > candidates[0].starts_at:
            break
        day = session.starts_at.astimezone(ZoneInfo(session.regular_class.location.timezone)).date()
        if day not in enrolments_by_day:
            enrolments_by_day[day] = reader.tool("get_enrolments", {"on_date": day.isoformat()})[
                "items"
            ]
        enrolments = enrolments_by_day[day]
        if any(e["class_id"] == str(session.class_id) for e in enrolments):
            candidates.append(session)
    if not candidates or (
        len(candidates) > 1 and candidates[0].starts_at == candidates[1].starts_at
    ):
        return None
    return candidates[0]


_MAKEUP_DATE_CHANGE = re.compile(
    r"\s*(?:actually,?\s+)?(?P<weekday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"(?:\s+(?P<date>\d{4}-\d{2}-\d{2}))?"
    r"(?:\s+at\s+(?P<time>\d{1,2}(?::[0-5]\d)?\s*[ap]m))?\s+"
    r"(?:instead(?:,?\s+please)?[.!]?|works after all[.!]\s+could I switch back to that one\?)"
    r"\s*",
    re.IGNORECASE,
)


def _makeup_date_change(body: str, absence_date: date) -> re.Match[str] | None:
    match = _MAKEUP_DATE_CHANGE.fullmatch(body)
    if not match:
        return None
    weekday = match["weekday"].casefold()
    if match["date"] is None:
        return match if weekday != absence_date.strftime("%A").casefold() else None
    target = _date(match["date"])
    if (
        target is not None
        and target != absence_date
        and weekday == target.strftime("%A").casefold()
    ):
        return match
    return None


def _matches_date_change(
    match: re.Match[str], target: date | None, weekday: str | None = None
) -> bool:
    if target is None:
        return match["date"] is None and (weekday or "").casefold() == match["weekday"].casefold()
    return target.strftime("%A").casefold() == match["weekday"].casefold() and (
        match["date"] is None or target.isoformat() == match["date"]
    )


def _notice_context_unambiguous(db: Session, notice: Message, source: Message, day: date) -> bool:
    followups = _notice_followups(db, notice)
    return _notice_matches(notice, source, day, followups)


def _notice_followups(db, notice):
    return db.scalars(
        select(Message).where(
            Message.conversation_id == notice.conversation_id,
            Message.kind == "student_email",
            Message.created_at >= notice.created_at,
            Message.id != notice.id,
        )
    )


def _notice_matches(notice, source, day, followups):
    if not _explicit_absence_notice(notice, day):
        return False
    if notice.id != source.id and notice.created_at >= source.created_at:
        return False
    return all(
        message.created_at <= source.created_at
        and (_makeup_date_change(message.body, day) or _explicit_absence_notice(message, day))
        for message in followups
    )


def _relative_notice_matches(reader, student_id, notice, source, session, day):
    if not _next_class_notice(notice):
        return False
    resolved = _next_enrolled_session(reader, student_id, notice)
    if not resolved or resolved.id != session.id:
        return False
    if notice.id != source.id and notice.created_at >= source.created_at:
        return False
    return all(
        message.created_at <= source.created_at
        and (_makeup_date_change(message.body, day) or _explicit_absence_notice(message, day))
        for message in reader.notice_followups(notice)
    )


_REGISTERED_MAKEUP_REQUEST = re.compile(
    r"\s*(?:(?:can|could|would) (?:i|you)|please)\s+"
    r"(?:make it up|book (?:me )?(?:a |my )?makeup)\s+(?:for|on)\s+"
    r"(?:(?P<weekday>monday|tuesday|wednesday|thursday|friday|saturday|sunday)\s*)?"
    r"(?P<date>\d{4}-\d{2}-\d{2})?"
    r"(?:\s+at\s+(?P<time>(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*[ap]m))?[.!?]?\s*",
    re.IGNORECASE,
)


def _registered_request(body):
    match = _REGISTERED_MAKEUP_REQUEST.fullmatch(body)
    return match if match and (match["date"] or match["weekday"]) else None


def _registered_target_matches(request, source, target):
    target_start = target.starts_at.astimezone(ZoneInfo(target.regular_class.location.timezone))
    if (
        request["weekday"]
        and target_start.strftime("%A").casefold() != request["weekday"].casefold()
    ):
        return False
    if request["date"]:
        if target_start.date() != _date(request["date"]):
            return False
    else:
        received = source.occurred_at.astimezone(target_start.tzinfo).date()
        if not 0 <= (target_start.date() - received).days < 7:
            return False
    if request["time"]:
        requested = re.sub(r"\s+", "", request["time"]).casefold()
        fmt = "%I:%M%p" if ":" in requested else "%I%p"
        try:
            if target_start.time() != datetime.strptime(requested, fmt).time():
                return False
        except ValueError:
            return False
    return True


def registered_notice_matches(db, notice, source, session):
    return registered_notice_matches_records(notice, source, session, _notice_followups(db, notice))


def registered_notice_matches_records(notice, source, session, followups):
    if notice.conversation_id != source.conversation_id or not reports_absence(notice, session):
        return False
    if notice.id == source.id:
        return True
    day = session.starts_at.astimezone(ZoneInfo(session.regular_class.location.timezone)).date()
    return all(
        message.created_at <= source.created_at
        and (
            _makeup_date_change(message.body, day)
            or reports_absence(message, session)
            or _registered_request(message.body)
        )
        for message in followups
    )


def _existing_makeup(db: Session, student_id: UUID, missed_id: UUID) -> ClassSession | None:
    approved = db.scalars(
        select(AgentRun)
        .join(Conversation)
        .where(
            Conversation.student_id == student_id,
            AgentRun.approved_response_id.is_not(None),
            AgentRun.draft_details["booking_session_id"].astext.is_not(None),
        )
    )
    for run in approved:
        if evidence_result(run.evidence, "verify_makeup_request").get("absence_session_id") != str(
            missed_id
        ):
            continue
        booked = db.get(ClassSession, UUID(run.draft_details["booking_session_id"]))
        if booked is not None and student_id in booked.students:
            return booked
    return None


def _snapshot(session: ClassSession) -> dict:
    return {
        "id": str(session.id),
        "class_id": str(session.class_id),
        "starts_at": session.starts_at.isoformat(),
        "ends_at": session.ends_at.isoformat(),
        "class_name": session.regular_class.name,
        "level": session.regular_class.level,
        "location_id": str(session.regular_class.location_id),
        "timezone": session.regular_class.location.timezone,
    }


def attendance_status(db, student_id, session_id):
    row = db.scalar(
        select(SessionAttendance).where(
            SessionAttendance.student_id == student_id, SessionAttendance.session_id == session_id
        )
    )
    return row.status if row else "unknown"


def attended_level(db, student_id, policy, reference_at):
    """Return the highest recorded attended level, failing closed on unknown labels."""
    levels = list(
        db.scalars(
            select(SessionAttendance.level_at_attendance)
            .join(ClassSession, ClassSession.id == SessionAttendance.session_id)
            .where(
                SessionAttendance.student_id == student_id,
                SessionAttendance.status == "attended",
                ClassSession.ends_at <= reference_at,
            )
        )
    )
    return attended_rank(policy, levels)


def attended_rank(policy, levels):
    ranks = {name.casefold(): index for index, name in enumerate(policy.get("level_order", []))}
    if not ranks or not levels or any(level.casefold() not in ranks for level in levels):
        return None
    return max(ranks[level.casefold()] for level in levels)


def overlapping_session(db, student_id, target):
    return (
        db.scalar(
            select(ClassSession.id)
            .where(
                ClassSession.id != target.id,
                ClassSession.students.any(student_id),
                ClassSession.starts_at < target.ends_at,
                ClassSession.ends_at > target.starts_at,
            )
            .limit(1)
        )
        is not None
    )


class WorkspaceMakeupReader:
    def __init__(self, db, student_id, source_id, policy):
        self.db = db
        self.student_id = student_id
        self.source_id = source_id
        self.policy = policy

    def tool(self, name, arguments, *, session_cursor=None):
        return execute_tool(
            self.db,
            self.student_id,
            self.source_id,
            self.policy,
            name,
            arguments,
            session_cursor=session_cursor,
        )

    def source(self, source_id):
        require(self.db, Student, self.student_id)
        return require(self.db, Message, source_id)

    def notice(self, notice_id):
        return self.db.get(Message, notice_id)

    def notice_followups(self, notice):
        return _notice_followups(self.db, notice)

    def upcoming_sessions(self, student_id, after):
        return self.db.scalars(
            select(ClassSession).where(
                ClassSession.starts_at > after, ClassSession.students.any(student_id)
            )
        )

    def sessions_on(self, student_id, absence_date, *, include_released=False):
        membership = ClassSession.students.any(student_id)
        if include_released:
            released = select(SessionAction.session_id).where(
                SessionAction.student_id == student_id,
                SessionAction.released_roster_seat.is_(True),
            )
            membership = or_(membership, ClassSession.id.in_(released))
        lower = datetime.combine(absence_date - timedelta(days=1), time.min, UTC)
        upper = datetime.combine(absence_date + timedelta(days=2), time.min, UTC)
        return self.db.scalars(
            select(ClassSession).where(
                ClassSession.starts_at >= lower,
                ClassSession.starts_at < upper,
                membership,
            )
        )

    def session(self, session_id):
        return require(self.db, ClassSession, session_id)

    def registered_notice(self, session, source):
        if session is None:
            return None
        record = approved_absence(self.db, self.student_id, session.id)
        notice = self.notice(record.source_message_id) if record else None
        if (
            notice is None
            or notice.occurred_at != record.received_at
            or _notice_digest(notice) != record.source_digest
            or not registered_notice_matches(self.db, notice, source, session)
        ):
            return None
        if self.student_id in session.students:
            return notice, False
        if record.released_roster_seat:
            run = require(self.db, AgentRun, record.approved_run_id)
            original = evidence_result(run.evidence, "verify_session_action").get("session") or {}
            if run.approved_response_id and all(
                original.get(field) == value for field, value in _snapshot(session).items()
            ):
                return notice, True
        return None

    def existing_makeup(self, student_id, missed_id):
        return _existing_makeup(self.db, student_id, missed_id)

    def pending_makeups(self, student_id, missed_id, run_id):
        pending = self.db.scalars(
            select(AgentRun)
            .join(Conversation)
            .where(
                Conversation.student_id == student_id,
                AgentRun.status == "awaiting_review",
                AgentRun.approved_response_id.is_(None),
            )
        )
        return {
            run.draft_details["booking_session_id"]
            for run in pending
            if str(run.id) != run_id
            and run.draft_details.get("booking_session_id")
            and evidence_result(run.evidence, "verify_makeup_request").get("absence_session_id")
            == str(missed_id)
        }

    def attendance_status(self, student_id, session_id):
        return attendance_status(self.db, student_id, session_id)

    def attended_level(self, student_id, policy, now):
        return attended_level(self.db, student_id, policy, now)

    def overlaps(self, student_id, session):
        return overlapping_session(self.db, student_id, session)


def original_sessions(reader, student_id, day, enrolments, *, include_released=False):
    if day is None:
        return []
    active_classes = {item["class_id"] for item in enrolments}
    sessions = (
        reader.sessions_on(student_id, day, include_released=True)
        if include_released
        else reader.sessions_on(student_id, day)
    )
    return [
        session
        for session in sessions
        if str(session.class_id) in active_classes
        and session.starts_at.astimezone(ZoneInfo(session.regular_class.location.timezone)).date()
        == day
    ]


def match_original_session(reader, student_id, day, enrolments, parsed, notice=None):
    if day is None:
        return None, "Confirm the missed class and its date."
    matches = original_sessions(reader, student_id, day, enrolments)
    if notice is not None:
        matches = [session for session in matches if reports_absence(notice, session)]
    if len(matches) != 1:
        return None, "The missed class/date must match one enrolled session in your student list."
    if parsed.get("absence_class_id") and str(matches[0].class_id) != str(
        parsed["absence_class_id"]
    ):
        return None, "The selected class does not match the missed session."
    return matches[0], None


def approved_absence(db, student_id, session_id):
    return db.scalar(
        select(SessionAction).where(
            SessionAction.student_id == student_id,
            SessionAction.session_id == session_id,
            SessionAction.kind == "absence_notice",
        )
    )


def reports_absence(notice, session):
    zone = ZoneInfo(session.regular_class.location.timezone)
    day = session.starts_at.astimezone(zone).date()
    if _explicit_absence_notice(notice, day):
        return True
    received = notice.occurred_at.astimezone(zone).date()
    weekday = day.strftime("%A")
    cancel_booking = r"please cancel my (?:booking|place) (?:for|on)"
    if re.fullmatch(
        rf"{cancel_booking}\s+(?:{weekday}\s+)?{day.isoformat()}[.!]?",
        notice.body.strip(),
        re.IGNORECASE,
    ):
        return True
    class_name = re.escape(session.regular_class.name)
    clock = session.starts_at.astimezone(zone).strftime("%I:%M").lstrip("0")
    clocks = (clock, clock.split(":")[0]) if clock.endswith(":00") else (clock,)
    clock_pattern = "|".join(map(re.escape, clocks))
    period = session.starts_at.astimezone(zone).strftime("%p")
    level = re.escape(session.regular_class.level)
    named_statement = (
        r"\s*(?:(?:sorry,?\s+)?i\s+(?:will miss|missed|cannot attend|can't attend|"
        rf"can't come to|won't be able to attend)\s+(?:my |the )?{class_name}"
        rf"|{cancel_booking}\s+(?:the )?{class_name}"
        rf"|please cancel my\s+(?:{class_name}|{level})\s+(?:booking|place))"
        rf"(?:\s+at\s+(?:{clock_pattern})\s*{period})?"
        rf"\s+on\s+(?:{weekday}\s+)?{day.isoformat()}[.!]?\s*"
    )
    if re.fullmatch(named_statement, notice.body, re.IGNORECASE):
        return True
    statement = (
        r"(?:sorry[,]?\s+)?(?:i\s+(?:will miss|cannot attend|can't attend|can't come|"
        rf"won't be able to attend|won't be able to make)|{cancel_booking})"
        rf"\s+(?:(?:my |the )?class (?:this |on )?|this )?{weekday}[.!]?"
    )
    return (
        0 <= (day - received).days < 7
        and re.fullmatch(statement, notice.body.strip(), re.IGNORECASE) is not None
    )


def gather_makeup(engine, state: dict) -> dict:
    context = state["context"]
    with Session(engine) as db:
        reader = WorkspaceMakeupReader(
            db, UUID(context["student"]["id"]), UUID(context["source"]["id"]), context["policy"]
        )
        result = gather_makeup_records(reader, state, datetime.now(UTC))
        db.rollback()
        return result


def gather_makeup_records(reader, state: dict, now: datetime) -> dict:
    """Verify absence, notice, level and candidate policies on either records adapter."""
    context, parsed = state["context"], state["interpretation"]
    student_id, source_id = UUID(context["student"]["id"]), UUID(context["source"]["id"])
    evidence, warnings = [], list(parsed.get("missing_details", []))

    def record(name, arguments, result):
        evidence.append({"tool": name, "arguments": arguments, "result": result})
        return result

    def tool(name, arguments, *, session_cursor=None):
        return record(name, arguments, reader.tool(name, arguments, session_cursor=session_cursor))

    source = reader.source(source_id)
    absence_date = _date(parsed.get("absence_date"))
    try:
        interpreted_notice = reader.notice(UUID(str(parsed.get("absence_message_id"))))
    except (TypeError, ValueError):
        interpreted_notice = None
    relative_notice = source if _next_class_notice(source) else interpreted_notice
    is_relative = relative_notice is not None and _next_class_notice(relative_notice)
    relative_session = (
        _next_enrolled_session(reader, student_id, relative_notice) if is_relative else None
    )
    if is_relative:
        absence_date = (
            relative_session.starts_at.astimezone(
                ZoneInfo(relative_session.regular_class.location.timezone)
            ).date()
            if relative_session
            else None
        )
        parsed = {
            **parsed,
            "absence_date": absence_date.isoformat() if absence_date else None,
            "absence_class_id": str(relative_session.class_id) if relative_session else None,
            "absence_message_id": str(relative_notice.id),
        }
    verification = {
        "verified": False,
        "absence_session_id": None,
        "absence_message_id": None,
        "notice_acceptable": False,
        "issues": [],
        "references": [],
    }
    issues = verification["issues"]
    enrolments = (
        tool("get_enrolments", {"on_date": absence_date.isoformat()})["items"]
        if absence_date is not None
        else []
    )
    missed, issue = match_original_session(reader, student_id, absence_date, enrolments, parsed)
    if relative_session is not None:
        missed, issue = relative_session, None
    registered = None
    released_seat = False
    if hasattr(reader, "registered_notice"):
        # Also consider original seats released by an approved notice in this thread.
        originals = original_sessions(
            reader, student_id, absence_date, enrolments, include_released=True
        )
        pairs = [
            (session, registration)
            for session in originals
            if (
                not parsed.get("absence_class_id")
                or str(session.class_id) == str(parsed["absence_class_id"])
            )
            and (registration := reader.registered_notice(session, source)) is not None
        ]
        if len(pairs) == 1:
            missed, (registered, released_seat) = pairs[0]
            issue = None
        elif len(pairs) > 1:
            issue = "More than one approved absence matches the missed date."
    if issue:
        issues.append(issue)
    try:
        notice_id = UUID(str(parsed.get("absence_message_id")))
    except (TypeError, ValueError):
        notice_id = None
    notice = registered or (reader.notice(notice_id) if notice_id else None)
    visible_ids = {
        m["id"] for m in context.get("history", []) if m.get("kind") == "student_email"
    } | {str(source_id)}
    if (
        notice is None
        or str(notice.id) not in visible_ids
        or notice.kind != "student_email"
        or notice.conversation_id != source.conversation_id
        or source.conversation.student_id != student_id
        or notice.occurred_at > source.occurred_at
        or notice.created_at > source.created_at
    ):
        issues.append("Confirm the student email that reported this absence.")
    elif (
        missed is not None
        and registered is None
        and not _relative_notice_matches(reader, student_id, notice, source, missed, absence_date)
        and not _notice_matches(notice, source, absence_date, reader.notice_followups(notice))
    ):
        issues.append("Staff must confirm that the selected email reports this absence.")
    elif missed is not None:
        result = tool(
            "check_absence_notice",
            {"session_id": str(missed.id), "absence_message_id": str(notice.id)},
        )
        if result.get("absence_message_id") != str(notice.id):
            issues.append("Absence notice provenance could not be verified.")
        else:
            verification["notice_before_start"] = result.get("notice_before_start")
            verification["notice_acceptable"] = (
                not result.get("rule_enabled") or result.get("notice_before_start") is True
            )
            if not verification["notice_acceptable"]:
                warnings.append("The absence notice was late; teacher review is needed.")
    if missed is not None:
        booked = reader.existing_makeup(student_id, missed.id)
        if booked is not None:
            verification["existing_makeup_session_id"] = str(booked.id)
            verification["existing_makeup"] = _snapshot(booked)
            verification["references"].append("session:" + str(booked.id))
            issues.append("A makeup is already booked for this absence. Staff must review changes.")
        status = reader.attendance_status(student_id, missed.id)
        verification["attendance_status"] = status
        if status == "attended":
            issues.append(
                "The attendance record says the student attended this session; "
                "staff review is needed."
            )
        elif status == "unknown" and missed.ends_at <= now and not released_seat:
            issues.append(
                "Attendance for the missed session is not recorded; staff review is needed."
            )
    if missed is not None and not issues:
        enrolment = next(e for e in enrolments if e["class_id"] == str(missed.class_id))
        verification.update(
            verified=True,
            absence_session_id=str(missed.id),
            absence_message_id=str(notice.id),
            source_message_id=str(source_id),
            enrolment_id=enrolment["id"],
            absence_date=absence_date.isoformat(),
            missed_session=_snapshot(missed),
            notice_digest=_notice_digest(notice),
            registered_notice=registered is not None,
            released_roster_seat=released_seat,
            references=[
                "session:" + str(missed.id),
                "enrolment:" + enrolment["id"],
                "message:" + str(notice.id),
            ],
        )
    record("verify_makeup_request", {"absence_date": parsed.get("absence_date")}, verification)
    warnings.extend(issues)
    # Timetable facts can still help a clarification; this never grants a booking.
    tool("get_timetable", {})
    preferred = _date(parsed.get("preferred_date"))
    change = _makeup_date_change(source.body, absence_date) if absence_date is not None else None
    weekday = parsed.get("preferred_weekday")
    date_conflict = change is not None and not _matches_date_change(change, preferred, weekday)
    if date_conflict:
        warnings.append("The interpreted makeup date differs from the latest email.")
    registered_request = (_registered_request(source.body) or change) if registered else None
    requested_class = parsed.get("preferred_class_name")
    requested_time_text = parsed.get("preferred_time")
    requested_time = _local_time(requested_time_text)
    if change and change["time"]:
        hours, minutes, period = re.fullmatch(
            r"(\d{1,2})(?::([0-5]\d))?\s*([ap]m)", change["time"], re.IGNORECASE
        ).groups()
        if 1 <= int(hours) <= 12:
            exact_time = time(
                int(hours) % 12 + (12 if period.lower() == "pm" else 0), int(minutes or 0)
            )
            if requested_time and requested_time != exact_time:
                warnings.append("The interpreted makeup time differs from the latest email.")
                date_conflict = True
            requested_time = exact_time
            requested_time_text = exact_time.isoformat(timespec="minutes")
    validated = {
        "valid_session_ids": [],
        "excluded": [],
        "references": [],
        "requested_class_name": requested_class,
        "requested_time": requested_time_text,
        "invalid_requested_time": bool(requested_time_text and requested_time is None),
        "request_date_conflict": date_conflict,
    }
    max_level = reader.attended_level(student_id, context["policy"], now)
    level_order = context["policy"].get("level_order", [])
    validated["max_attended_level"] = level_order[max_level] if max_level is not None else None
    validated["options_requested"] = preferred is None
    if verification["verified"] and max_level is None:
        warnings.append(
            "Record attended class levels and configure the studio level order "
            "before offering a makeup."
        )
    if validation_time_invalid := validated["invalid_requested_time"]:
        warnings.append("Confirm the requested makeup start time.")
    if (
        verification["verified"]
        and verification["notice_acceptable"]
        and max_level is not None
        and not validation_time_invalid
        and not date_conflict
    ):
        location_id = None
        preference = parsed.get("location_preference")
        if preference:
            locations = tool("get_locations", {"location_id": None})["items"]
            options = [
                location
                for location in locations
                if preference.casefold() in location["name"].casefold()
                or preference == location["id"]
            ]
            if len(options) == 1:
                location_id = options[0]["id"]
            else:
                warnings.append("Confirm which studio location you prefer.")
        weekdays = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]
        inconsistent_day = (
            preferred is not None
            and weekday
            and weekday.casefold() != weekdays[preferred.weekday()]
        )
        if weekday and weekday.casefold() not in weekdays:
            inconsistent_day = True
        if inconsistent_day:
            warnings.append("Confirm the preferred date and weekday; they do not match.")
        elif not preference or location_id:
            search_args = {
                "from_date": (preferred or now.date()).isoformat(),
                "to_date": (preferred or (now.date() + timedelta(days=60))).isoformat(),
                "weekday": preferred.weekday()
                if preferred
                else weekdays.index(weekday.casefold())
                if weekday
                else None,
                "level": None,
                "location_id": location_id,
            }
            cursor = None
            pending = reader.pending_makeups(student_id, missed.id, state["run_id"])
            for _ in range(20):
                result = tool("search_sessions", search_args, session_cursor=cursor)
                for item in result["items"]:
                    session = reader.session(UUID(item["id"]))
                    item["student_already_in_session"] = student_id in session.students
                    item["location_name"] = session.regular_class.location.name
                    if item["id"] in pending:
                        item["makeup_status"] = "awaiting_review"
                    reason = None
                    if registered_request and not _registered_target_matches(
                        registered_request, source, session
                    ):
                        reason = "requested_date_mismatch"
                    elif requested_class and (
                        " ".join(requested_class.casefold().split())
                        != " ".join(session.regular_class.name.casefold().split())
                    ):
                        reason = "requested_class_mismatch"
                    elif requested_time is not None and (
                        session.starts_at.astimezone(
                            ZoneInfo(session.regular_class.location.timezone)
                        ).time()
                        != requested_time
                    ):
                        reason = "requested_time_mismatch"
                    elif session.starts_at <= now:
                        reason = "past"
                    elif item["student_already_in_session"]:
                        reason = "already_in_session"
                    elif session.id == missed.id:
                        reason = "original_session"
                    elif len(session.students) >= session.capacity:
                        reason = "full"
                    elif reader.overlaps(student_id, session):
                        reason = "overlapping_session"
                    elif session.regular_class.level.casefold() not in [
                        x.casefold() for x in level_order
                    ]:
                        reason = "unknown_level"
                    elif [x.casefold() for x in level_order].index(
                        session.regular_class.level.casefold()
                    ) > max_level:
                        reason = "above_attended_level"
                    if reason:
                        validated["excluded"].append({"session_id": item["id"], "reason": reason})
                    else:
                        validated["valid_session_ids"].append(item["id"])
                        validated["references"].append("session:" + item["id"])
                next_cursor = result.get("next_cursor")
                if not next_cursor or len(validated["valid_session_ids"]) >= 30:
                    break
                cursor = (datetime.fromisoformat(next_cursor[0]), UUID(next_cursor[1]))
            else:
                validated["search_incomplete"] = True
                warnings.append("The session search was incomplete; please review further options.")
            if not validated["valid_session_ids"] and not validated.get("search_incomplete"):
                warnings.append("No available replacement session matches the verified request.")
    if len(validated["valid_session_ids"]) > 1:
        validated["ambiguous"] = True
        warnings.append(
            "More than one eligible session matches; confirm the intended class or time."
        )
    record("validate_makeup_candidates", {}, validated)
    return {"evidence": evidence, "warnings": warnings}


def clarification_body(evidence: list[dict]) -> str:
    verified = evidence_result(evidence, "verify_makeup_request").get("verified")
    excluded = evidence_result(evidence, "validate_makeup_candidates").get("excluded", [])
    verification = evidence_result(evidence, "verify_makeup_request")
    if verification.get("existing_makeup_session_id"):
        if booking := verification.get("existing_makeup"):
            starts = datetime.fromisoformat(booking["starts_at"]).astimezone(
                ZoneInfo(booking["timezone"])
            )
            return (
                f"Our records show your makeup for that absence is already booked in "
                f"{booking['class_name']} on {starts:%A %d %B at %I:%M %p}. "
                "We can review your request to change it."
            )
        return (
            "Our records show a makeup is already booked for that absence. "
            "We can review your request to change it."
        )
    if verification.get("attendance_status") == "attended":
        return (
            "Our attendance record shows you attended that session. "
            "We'll review the records before arranging a makeup."
        )
    if verification.get("attendance_status") == "unknown" and any(
        "Attendance" in x for x in verification.get("issues", [])
    ):
        return "We need to check the attendance record for that session before arranging a makeup."
    if any("selected email reports this absence" in x for x in verification.get("issues", [])):
        return "We need to review the absence notice for that class before arranging a makeup."
    if not verified:
        return (
            "Thanks for your message. Could you confirm which class you missed and its date? "
            "I need to check these against your class records before arranging a makeup."
        )
    if verification.get("notice_acceptable") is False:
        return (
            "The absence notice was received after the class started. "
            "We'll review your request and let you know."
        )
    validation = evidence_result(evidence, "validate_makeup_candidates")
    if validation.get("search_incomplete") and not validation.get("valid_session_ids"):
        return "We need to review more sessions before we can confirm the available options."
    if validation.get("request_date_conflict"):
        return "Could you confirm the date you would like for your makeup?"
    if validation.get("invalid_requested_time"):
        return "Could you confirm the requested makeup start time?"
    if validation.get("max_attended_level") is None:
        return "We need to review your attendance and class levels before suggesting a makeup."
    if (validation.get("options_requested") or validation.get("ambiguous")) and validation.get(
        "valid_session_ids"
    ):
        valid = set(validation["valid_session_ids"])
        items = [
            item
            for e in evidence
            if e.get("tool") == "search_sessions"
            for item in e.get("result", {}).get("items", [])
            if item["id"] in valid
        ]
        options = "; ".join(
            f"{item['class_name']} ({item['level']}) at {item['starts_at']}, "
            f"{item['location_name']}"
            for item in items
        )
        return (
            "Available options over the next 60 days include: "
            + options
            + ". Please tell us which session you prefer; availability will be checked again."
        )
    if (
        validation.get("requested_class_name")
        and not validation.get("valid_session_ids")
        and all(
            item.get("reason") in {"requested_class_mismatch", "requested_time_mismatch"}
            for item in excluded
        )
    ):
        return (
            "I couldn't find an available session matching the requested class. "
            "Could you confirm the class name, date and time?"
        )
    if (
        validation.get("requested_time")
        and not validation.get("valid_session_ids")
        and all(item.get("reason") == "requested_time_mismatch" for item in excluded)
    ):
        return "I couldn't find a session at the requested time. Could you confirm the time?"
    if validation.get("options_requested"):
        return (
            "We could not find a suitable available makeup session in the next 60 days. "
            "We'll review the options with you."
        )
    if any(e["reason"] == "above_attended_level" for e in excluded):
        return (
            "The requested class is above the level shown in your attendance records. "
            "We'll review other makeup options with you."
        )
    if any(e["reason"] == "overlapping_session" for e in excluded):
        return (
            "Our records show another class at that time. "
            "Could you choose a different makeup session?"
        )
    if any(e["reason"] == "already_in_session" for e in excluded):
        return (
            "Our records already list you in the requested session. "
            "Could you confirm which makeup session you mean?"
        )
    if any(e["reason"] == "full" for e in excluded):
        return (
            "The requested session currently has no places available. "
            "Could you suggest another makeup date?"
        )
    return (
        "Thanks for your message. Could you confirm your preferred makeup date and location "
        "so I can check the available options?"
    )


def revalidate_makeup(db: Session, run, target_id: UUID) -> None:
    """Protect approval from old checkpoints, changed source facts, and bypassed model checks."""
    verified = evidence_result(run.evidence, "verify_makeup_request")
    if run.interpretation.get("flow") != "makeup" or target_id not in validated_candidate_ids(
        run.evidence
    ):
        conflict("Regenerate the draft: its makeup request and candidate were not verified.")
    try:
        enrolment_id = UUID(verified["enrolment_id"])
        missed_id = UUID(verified["absence_session_id"])
        notice_id = UUID(verified["absence_message_id"])
    except (KeyError, TypeError, ValueError):
        conflict("Regenerate the draft: its absence verification is incomplete.")
    if target_id == missed_id:
        conflict("A makeup must be a different session from the original class.")
    # Match enrolment edit lock order; then acquire all class locks in stable UUID order.
    conversation = require(db, Conversation, run.conversation_id)
    require(db, Student, conversation.student_id, lock=True)
    if _existing_makeup(db, conversation.student_id, missed_id) is not None:
        conflict("A makeup is already booked for this absence. Review the change manually.")
    enrolment = require(db, Enrolment, enrolment_id, lock=True)
    missed = require(db, ClassSession, missed_id)
    target = require(db, ClassSession, target_id)
    for class_id in sorted({missed.class_id, target.class_id}, key=str):
        require(db, StudioClass, class_id, lock=True)
    missed = require(db, ClassSession, missed_id, lock=True)
    target = require(db, ClassSession, target_id, lock=True)
    notice = require(db, Message, notice_id, lock=True)
    source = require(db, Message, run.source_message_id)
    conversation = require(db, Conversation, run.conversation_id)
    day = _date(verified.get("absence_date"))
    reader = WorkspaceMakeupReader(db, conversation.student_id, source.id, run.policy_snapshot)
    released_seat = False
    relative_notice_valid = False
    if verified.get("registered_notice"):
        registration = reader.registered_notice(missed, source)
        provenance_valid = bool(registration and registration[0].id == notice.id)
        released_seat = bool(provenance_valid and registration[1])
    else:
        relative_notice_valid = bool(day) and _relative_notice_matches(
            reader, conversation.student_id, notice, source, missed, day
        )
        provenance_valid = bool(day) and (
            relative_notice_valid or _notice_context_unambiguous(db, notice, source, day)
        )
    if (
        day is None
        or enrolment.student_id != conversation.student_id
        or enrolment.class_id != missed.class_id
        or not enrolment.is_active_on(day)
        or (conversation.student_id not in missed.students and not released_seat)
        or (verified.get("released_roster_seat") and not released_seat)
        or missed.starts_at.astimezone(ZoneInfo(missed.regular_class.location.timezone)).date()
        != day
        or _snapshot(missed) != verified.get("missed_session")
        or verified.get("source_message_id") != str(source.id)
        or notice.kind != "student_email"
        or notice.conversation_id != conversation.id
        or notice.occurred_at > source.occurred_at
        or notice.created_at > source.created_at
        or _notice_digest(notice) != verified.get("notice_digest")
        or not provenance_valid
    ):
        conflict(
            "The missed-session or absence records changed. Request a new draft before booking."
        )

    change = _makeup_date_change(source.body, day)
    if change is not None and not _matches_date_change(
        change, target.starts_at.astimezone(ZoneInfo(target.regular_class.location.timezone)).date()
    ):
        conflict("The proposed date differs from the latest student email.")

    request = (
        (_registered_request(source.body) or change) if verified.get("registered_notice") else None
    )
    if request and not _registered_target_matches(request, source, target):
        conflict("The proposed date or time differs from the latest student email.")

    if (
        run.policy_snapshot.get("absence_notice_before_start")
        and notice.occurred_at >= missed.starts_at
    ):
        conflict("The absence notice was late. Review the request before arranging a makeup.")
    enrolments = [
        {"class_id": str(row.class_id)}
        for row in db.scalars(
            select(Enrolment).where(Enrolment.student_id == conversation.student_id)
        )
        if row.is_active_on(day)
    ]
    nearby_sessions = original_sessions(
        reader,
        conversation.student_id,
        day,
        enrolments,
        include_released=bool(verified.get("registered_notice")),
    )
    matches = [
        session.id
        for session in nearby_sessions
        if (relative_notice_valid and session.id == missed.id)
        or (not relative_notice_valid and not verified.get("registered_notice"))
        or (
            not relative_notice_valid
            and reports_absence(notice, session)
            and (
                conversation.student_id in session.students
                or reader.registered_notice(session, source) is not None
            )
        )
    ]
    if matches != [missed.id]:
        conflict("The absence notice no longer identifies one session. Request a new draft.")
    status = attendance_status(db, conversation.student_id, missed.id)
    if status == "attended" or (
        status == "unknown" and missed.ends_at <= datetime.now(UTC) and not released_seat
    ):
        conflict("Attendance no longer supports this makeup. Request a new draft before booking.")
    rank = attended_level(db, conversation.student_id, run.policy_snapshot, datetime.now(UTC))
    order = [level.casefold() for level in run.policy_snapshot.get("level_order", [])]
    requested_class = run.interpretation.get("preferred_class_name")
    if requested_class and (
        " ".join(requested_class.casefold().split())
        != " ".join(target.regular_class.name.casefold().split())
    ):
        conflict("The requested class no longer matches this session. Request a new draft.")
    requested_time_text = run.interpretation.get("preferred_time")
    requested_time = _local_time(requested_time_text)
    if requested_time_text and (
        requested_time is None
        or target.starts_at.astimezone(ZoneInfo(target.regular_class.location.timezone)).time()
        != requested_time
    ):
        conflict("The requested start time no longer matches this session. Request a new draft.")
    requested_weekday = run.interpretation.get("preferred_weekday")
    if requested_weekday:
        weekdays = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
        if requested_weekday.casefold() not in weekdays or target.starts_at.astimezone(
            ZoneInfo(target.regular_class.location.timezone)
        ).weekday() != weekdays.index(requested_weekday.casefold()):
            conflict("The requested weekday no longer matches this session. Request a new draft.")
    target_level = target.regular_class.level.casefold()
    if rank is None or target_level not in order or order.index(target_level) > rank:
        conflict("The student's recorded attendance does not support this class level.")
    if overlapping_session(db, conversation.student_id, target):
        conflict("The student is already assigned to an overlapping session.")
