"""Read-only adapter for the same fictional records shown by Database and Timetable."""

import copy
import json
from contextlib import contextmanager
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from studio_copilot.agent.makeup import (
    _notice_digest,
    _snapshot,
    attended_rank,
    gather_makeup_records,
    registered_notice_matches_records,
)
from studio_copilot.agent.session_actions import (
    _details,
    _offer_text,
    gather_action_from_reader,
    trial_offer_from_records,
)
from studio_copilot.bookings.service import session_booking_issue_for_records

CASES = {
    "booking": "97aa529c-2ca7-5ee9-86c6-0d7c9da03752",
    "document": "3a067002-bcaf-57b7-a336-a1e6dbe29914",
    "noah": "11021b1d-f2c9-5bc0-bed7-01d1418e57bf",
    "riley": "e7006165-a655-507c-815c-2ead33050f7f",
}
POLICY = {
    "version": "demo-1",
    "absence_notice_before_start": True,
    "level_order": ["Level 1", "Level 2", "Level 3"],
}


@lru_cache(maxsize=1)
def example_records():
    module = Path(__file__).resolve()
    bundled = module.with_name("demo_records.json")
    source = module.parents[4] / "frontend/src/data/examples.v1.json"
    return json.loads((bundled if bundled.is_file() else source).read_text(encoding="utf-8"))


def related_makeup_runs(records, student_id, absence_session_id):
    conversation_ids = {
        row["id"] for row in records["conversations"] if row["student_id"] == str(student_id)
    }
    return [
        run
        for run in records["agent_runs"]
        if run["conversation_id"] in conversation_ids
        and run["interpretation"].get("flow") == "makeup"
        and any(
            item["tool"] == "verify_makeup_request"
            and item["result"].get("absence_session_id") == str(absence_session_id)
            for item in run["evidence"]
        )
    ]


def model_context(context):
    """Remove ledger adapter metadata from the shared model's context."""
    return {
        key: value
        for key, value in context.items()
        if key
        not in {
            "walkthrough",
            "simulated_actions",
            "previous_trial_offer",
            "demo_now",
            "_demo_raw_messages",
        }
    }


class FictionalRecords:
    def __init__(self, records=None):
        self.data = records if records is not None else copy.deepcopy(example_records())
        self.classes = {row["id"]: row for row in self.data["classes"]}
        self.terms = {row["id"]: row for row in self.data["terms"]}
        self.locations = {row["id"]: row for row in self.data["locations"]}
        self.session_rows = {row["id"]: row for row in self.data["class_sessions"]}
        self.messages = {row["id"]: row for row in self.data["messages"]}
        self.conversations = {row["id"]: row for row in self.data["conversations"]}
        self.students = {row["id"]: row for row in self.data["students"]}
        self.now = datetime.combine(
            date.fromisoformat(self.data["as_of"]), time.min, ZoneInfo("Australia/Melbourne")
        ).astimezone(UTC)

    def for_context(self, context):
        records = FictionalRecords(copy.deepcopy(self.data))
        records.now = (
            datetime.fromisoformat(context["demo_now"]) if context.get("demo_now") else self.now
        )
        for action in context.get("simulated_actions", []):
            row = records.session_rows.get(action["session"]["id"])
            if row is None:
                continue
            student = context["student"]["id"]
            if action["kind"] == "absence_notice" and action.get("releases_seat"):
                row["students"] = [value for value in row["students"] if value != student]
            elif action["kind"] in {"trial_booking", "makeup_booking"}:
                if student not in row["students"]:
                    row["students"].append(student)
        return records

    def context(self, scenario):
        return self.context_for_message(CASES[scenario])

    def context_for_message(self, message_id):
        source = self.messages[message_id]
        conversation = self.conversations[source["conversation_id"]]
        student = self.students[conversation["student_id"]]
        related = sorted(
            (
                item
                for item in self.messages.values()
                if item["conversation_id"] == conversation["id"]
                and self._order(item) <= self._order(source)
            ),
            key=self._order,
        )
        return {
            "source": self._message_data(source),
            "conversation_id": conversation["id"],
            "student": {
                "id": student["id"],
                "name": student["display_name"],
                "email": student["email"],
                "highest_level": student["highest_level"],
                "context": student["context"],
                "ai_summary": student["ai_summary"],
            },
            "history": [
                self._message_data(row) for row in related if row["kind"] == "student_email"
            ],
            "approved_replies": [
                {**self._message_data(row), "delivery": "unconfirmed"}
                for row in related
                if row["kind"] == "teacher_response"
            ],
            "confirmed_bookings": self._confirmed_bookings(
                student["id"], conversation["id"], related
            ),
            "enrolments": self.enrolments(student["id"]),
            "policy": POLICY,
            "intake": {},
        }

    def walkthrough_context(
        self, student_id, request_id, body, *, prior=None, reply=None, reply_id=None, now=None
    ):
        if prior is not None:
            context = prior
            previous = context["source"]
            occurred_at = max(
                datetime.fromisoformat(previous["occurred_at"]) + timedelta(microseconds=1),
                now or self.now,
            )
            if reply is not None:
                approved_reply = {
                    "id": reply_id,
                    "kind": "teacher_response",
                    "body": reply,
                    "occurred_at": occurred_at.isoformat(),
                    "delivery": "unconfirmed",
                }
                context["approved_replies"].append(approved_reply)
                occurred_at += timedelta(microseconds=1)
        else:
            occurred_at = now or self.now
            last_message = max(
                (
                    row
                    for row in self.messages.values()
                    if self.conversations[row["conversation_id"]]["student_id"] == student_id
                    and datetime.fromisoformat(row["occurred_at"]) <= self.now
                ),
                key=self._order,
                default=None,
            )
            student = self.students.get(student_id)
            if last_message is not None:
                context = self.context_for_message(last_message["id"])
            else:
                context = {
                    "conversation_id": request_id,
                    "student": {
                        "id": student["id"] if student else request_id,
                        "name": student["display_name"] if student else "New enquirer",
                        "email": student["email"] if student else "enquirer@example.test",
                        "highest_level": student["highest_level"] if student else None,
                        "context": student["context"] if student else None,
                        "ai_summary": student["ai_summary"] if student else None,
                    },
                    "history": [],
                    "approved_replies": [],
                    "confirmed_bookings": [],
                    "enrolments": self.enrolments(student_id),
                    "policy": POLICY,
                    "intake": {},
                }
        source = {
            "id": str(uuid5(UUID(request_id), "demo-student-email")),
            "kind": "student_email",
            "body": body,
            "occurred_at": occurred_at.isoformat(),
        }
        context["source"] = source
        context["history"] = [*context["history"], source]
        context["walkthrough"] = True
        return context

    @staticmethod
    def _message_data(message):
        return {key: message[key] for key in ("id", "kind", "body", "occurred_at")}

    @staticmethod
    def _order(message):
        return (
            datetime.fromisoformat(message["occurred_at"]),
            datetime.fromisoformat(message["created_at"]),
            message["id"],
        )

    def _confirmed_bookings(self, student_id, conversation_id, related):
        responses = {row["id"] for row in related if row["kind"] == "teacher_response"}
        bookings = []
        for run in self.data["agent_runs"]:
            if (
                run["conversation_id"] != conversation_id
                or run["status"] != "approved"
                or run["approved_response_id"] not in responses
            ):
                continue
            target = self.session_rows.get(run["draft_details"].get("booking_session_id"))
            if target and student_id in target["students"]:
                session = self.session(UUID(target["id"]))
                bookings.append(
                    {
                        "session_id": target["id"],
                        "class_name": session.regular_class.name,
                        "starts_at": target["starts_at"],
                        "location_name": session.regular_class.location.name,
                        "status": "confirmed",
                        "approved_response_id": run["approved_response_id"],
                    }
                )
        return bookings

    def enrolments(self, student_id, on_date=None):
        items = []
        for row in self.data["enrolments"]:
            if row["student_id"] != str(student_id):
                continue
            group = self.classes[row["class_id"]]
            term = self.terms[group["term_id"]]
            if on_date is not None and not (
                row["status"] in {"active", "ended"}
                and row["starts_on"] <= on_date
                and (row["ends_on"] is None or row["ends_on"] >= on_date)
                and term["starts_on"] <= on_date <= term["ends_on"]
            ):
                continue
            items.append(
                {
                    "id": row["id"],
                    "class_id": row["class_id"],
                    "class_name": group["name"],
                    "level": group["level"],
                    "term": self.terms[group["term_id"]]["name"],
                    "location_id": group["location_id"],
                    "starts_on": row["starts_on"],
                    "ends_on": row["ends_on"],
                    "status": row["status"],
                }
            )
        return items

    def session(self, session_id):
        row = self.session_rows[str(session_id)]
        group = self.classes[row["class_id"]]
        return SimpleNamespace(
            id=UUID(row["id"]),
            class_id=UUID(row["class_id"]),
            starts_at=datetime.fromisoformat(row["starts_at"]),
            ends_at=datetime.fromisoformat(row["ends_at"]),
            students={UUID(item) for item in row["students"]},
            capacity=row["capacity"],
            regular_class=SimpleNamespace(
                name=group["name"],
                level=group["level"],
                prerequisites=group.get("prerequisites"),
                location_id=UUID(group["location_id"]),
                location=SimpleNamespace(**self.locations[group["location_id"]]),
            ),
        )

    def makeup(self, state):
        records = self.for_context(state["context"])
        reader = FictionalMakeupReader(records, state["context"])
        return gather_makeup_records(reader, state, records.now)

    def session_action(self, state):
        context = state["context"]
        records = self.for_context(context)
        reader = FictionalMakeupReader(records, context)
        return gather_action_from_reader(
            reader,
            state,
            now=records.now,
            booking_issue=lambda session, now: records.booking_issue(reader, session, now),
            prior_trial=lambda: any(
                a["kind"] == "trial_booking" for a in context.get("simulated_actions", [])
            ),
            student=lambda: SimpleNamespace(highest_level=context["student"].get("highest_level")),
            absence_recorded=lambda session: any(
                a["kind"] == "absence_notice" and a["session"]["id"] == str(session.id)
                for a in context.get("simulated_actions", [])
            ),
            previous_offer=lambda source: records.previous_offer(context, source),
            previous_reply=lambda source: records.previous_reply(context),
        )

    def booking_issue(self, reader, session, now):
        return session_booking_issue_for_records(
            reader.student_id, session, now, lambda: reader.overlaps(reader.student_id, session)
        )

    def trial_offer(self, state, draft):
        context = state["context"]
        records = self.for_context(context)
        reader = FictionalMakeupReader(records, context)
        return trial_offer_from_records(
            state,
            draft,
            lambda session_id: records.session(session_id),
            lambda session: records.booking_issue(reader, session, records.now),
        )

    def previous_offer(self, context, source):
        offer = context.get("previous_trial_offer")
        reply = self.previous_reply(context)
        if not offer or not reply or offer.get("body") != reply.body:
            return None
        try:
            session = self.session(offer["session"]["id"])
        except (KeyError, ValueError):
            return None
        if _details(session) != offer["session"] or _offer_text(session) not in offer["body"]:
            return None
        return session

    def previous_reply(self, context):
        messages = context.get("_demo_raw_messages")
        if messages is None:
            messages = [*context.get("history", []), *context.get("approved_replies", [])]
        source = context["source"]
        source_time = datetime.fromisoformat(source["occurred_at"])
        preceding = [
            item
            for item in messages
            if item.get("kind") in {"student_email", "teacher_response"}
            and item.get("id") != source.get("id")
            and datetime.fromisoformat(item["occurred_at"]) < source_time
        ]
        if not preceding:
            return None
        reply = max(preceding, key=lambda item: datetime.fromisoformat(item["occurred_at"]))
        if reply.get("kind") != "teacher_response":
            return None
        return SimpleNamespace(
            body=reply["body"], occurred_at=datetime.fromisoformat(reply["occurred_at"])
        )

    @contextmanager
    def tools(self, context):
        yield FictionalMakeupReader(self.for_context(context), context).tool

    def documents(self, state):
        """Run owner document retrieval against the isolated fictional corpus."""
        from studio_copilot.documents import online
        from studio_copilot.public_demo import document_index

        engine = None
        clean_state = {**state, "context": model_context(state["context"])}
        try:
            try:
                engine = document_index.engine_from_env()
                config = document_index.configuration(engine)
            except Exception:
                # Match the owner's failed-configuration evidence without reading owner data.
                config = False
            return online.gather(engine, clean_state, config=config)
        finally:
            if engine is not None:
                engine.dispose()


class FictionalMakeupReader:
    def __init__(self, records, context):
        self.records, self.context = records, context
        self.student_id = UUID(context["student"]["id"])

    def source(self, source_id):
        return self.notice(source_id)

    def notice(self, notice_id):
        row = self.records.messages.get(str(notice_id))
        if row is not None and row["conversation_id"] != self.context["conversation_id"]:
            return None
        if row is None and self.context.get("walkthrough"):
            row = next(
                (
                    item
                    for item in self.context.get("_demo_raw_messages", self.context["history"])
                    if item["id"] == str(notice_id)
                ),
                None,
            )
        if row is None:
            return None
        return SimpleNamespace(
            id=UUID(row["id"]),
            kind=row["kind"],
            body=row["body"],
            conversation_id=UUID(self.context["conversation_id"]),
            conversation=SimpleNamespace(student_id=UUID(self.context["student"]["id"])),
            occurred_at=datetime.fromisoformat(row["occurred_at"]),
            created_at=datetime.fromisoformat(row.get("created_at", row["occurred_at"])),
        )

    def notice_followups(self, notice):
        return [
            message
            for row in self.context.get("_demo_raw_messages", self.context["history"])
            if row.get("kind") == "student_email"
            and (message := self.notice(row["id"]))
            and message.id != notice.id
            and message.created_at >= notice.created_at
        ]

    def upcoming_sessions(self, student_id, after):
        return [
            session
            for row in self.records.session_rows.values()
            if (session := self.session(UUID(row["id"])))
            and student_id in session.students
            and session.starts_at > after
        ]

    def sessions_on(self, student_id, absence_date, *, include_released=False):
        return [
            session
            for row in self.records.session_rows.values()
            if (session := self.session(UUID(row["id"])))
            and (
                student_id in session.students
                or include_released
                and any(
                    a["kind"] == "absence_notice"
                    and a.get("releases_seat")
                    and a["session"]["id"] == str(session.id)
                    for a in self.context.get("simulated_actions", [])
                )
            )
            and session.starts_at.astimezone(
                ZoneInfo(session.regular_class.location.timezone)
            ).date()
            == absence_date
        ]

    def session(self, session_id):
        return self.records.session(session_id)

    def registered_notice(self, session, source):
        record = next(
            (
                a
                for a in self.context.get("simulated_actions", [])
                if a["kind"] == "absence_notice" and a["session"]["id"] == str(session.id)
            ),
            None,
        )
        if not record:
            return None
        notice = self.notice(record["source_id"])
        if (
            notice is None
            or _notice_digest(notice) != record["source_digest"]
            or not registered_notice_matches_records(
                notice, source, session, self.notice_followups(notice)
            )
        ):
            return None
        if self.student_id in session.students:
            return notice, False
        if record.get("releases_seat") and all(
            record["session"].get(key) == value for key, value in _snapshot(session).items()
        ):
            return notice, True
        return None

    def existing_makeup(self, student_id, missed_id):
        for action in self.context.get("simulated_actions", []):
            if action["kind"] == "makeup_booking" and action.get("absence_session_id") == str(
                missed_id
            ):
                session = self.session(action["session"]["id"])
                if student_id in session.students:
                    return session
        for run in related_makeup_runs(self.records.data, student_id, missed_id):
            target = run["draft_details"].get("booking_session_id")
            if run["status"] == "approved" and run["approved_response_id"] and target:
                session = self.session(target)
                if student_id in session.students:
                    return session
        return None

    def pending_makeups(self, student_id, missed_id, run_id):
        return {
            row["draft_details"]["booking_session_id"]
            for row in related_makeup_runs(self.records.data, student_id, missed_id)
            if row["status"] == "awaiting_review"
            and row["id"] != run_id
            and row["draft_details"].get("booking_session_id")
        }

    def attendance_status(self, student_id, session_id):
        return next(
            (
                row["status"]
                for row in self.records.data["session_attendance"]
                if row["student_id"] == str(student_id) and row["session_id"] == str(session_id)
            ),
            "unknown",
        )

    def attended_level(self, student_id, policy, now):
        levels = [
            row["level_at_attendance"]
            for row in self.records.data["session_attendance"]
            if row["student_id"] == str(student_id)
            and row["status"] == "attended"
            and self.session(row["session_id"]).ends_at <= now
        ]
        return attended_rank(policy, levels)

    def overlaps(self, student_id, target):
        return any(
            session.id != target.id
            and student_id in session.students
            and session.starts_at < target.ends_at
            and session.ends_at > target.starts_at
            for row in self.records.session_rows.values()
            if (session := self.session(row["id"]))
        )

    def tool(self, name, arguments, *, session_cursor=None):
        if name == "get_enrolments":
            items = self.records.enrolments(self.context["student"]["id"], arguments.get("on_date"))
            return {"items": items, "references": ["enrolment:" + row["id"] for row in items]}
        if name == "get_locations":
            items = [
                {key: row[key] for key in ("id", "name", "address", "timezone")}
                for row in sorted(self.records.locations.values(), key=lambda row: row["id"])
                if not arguments.get("location_id") or arguments["location_id"] == row["id"]
            ][:30]
            return {"items": items, "references": ["location:" + row["id"] for row in items]}
        if name == "get_timetable":
            return self._timetable()
        if name == "search_sessions":
            return self._search(arguments, session_cursor)
        if name == "check_absence_notice":
            try:
                session = self.session(arguments["session_id"])
            except (KeyError, ValueError):
                return {"error": "Session not found.", "references": []}
            local_date = session.starts_at.astimezone(
                ZoneInfo(session.regular_class.location.timezone)
            ).date()
            if not any(
                e["class_id"] == str(session.class_id)
                for e in self.records.enrolments(str(self.student_id), local_date.isoformat())
            ):
                return {
                    "error": "Student is not enrolled in this session's class on that date.",
                    "references": [],
                }
            source = self.source(self.context["source"]["id"])
            notice_id = arguments.get("absence_message_id")
            notice = self.notice(notice_id) if notice_id else None
            if not (
                source
                and source.kind == "student_email"
                and notice
                and notice.kind == "student_email"
                and notice.conversation_id == source.conversation_id
                and notice.occurred_at <= source.occurred_at
                and notice.created_at <= source.created_at
            ):
                notice = None
            policy = self.context["policy"]
            references = ["policy:" + policy["version"], "session:" + str(session.id)]
            if notice:
                references.append("message:" + str(notice.id))
            return {
                "rule_enabled": policy["absence_notice_before_start"],
                "notice_before_start": notice.occurred_at < session.starts_at
                if policy["absence_notice_before_start"] and notice
                else None,
                "absence_message_id": str(notice.id) if notice else None,
                "timing_unknown_reason": None
                if notice
                else "Absence notification could not be established.",
                "makeup_eligibility": "unknown",
                **({"explanation": policy["explanation"]} if "explanation" in policy else {}),
                "references": references,
            }
        return {"error": "This lookup is unavailable in the fictional records.", "references": []}

    def _timetable(self):
        reference_at = datetime.fromisoformat(self.context["source"]["occurred_at"])
        candidates = sorted(
            (
                group
                for group in self.records.classes.values()
                if self.records.terms[group["term_id"]]["ends_on"]
                >= (reference_at.date() - timedelta(days=1)).isoformat()
            ),
            key=lambda group: (self.records.terms[group["term_id"]]["starts_on"], group["id"]),
        )[:31]
        items, references = [], []
        for group in candidates[:30]:
            term = self.records.terms[group["term_id"]]
            location = self.records.locations[group["location_id"]]
            zone = ZoneInfo(location["timezone"])
            local_date = reference_at.astimezone(zone).date().isoformat()
            if term["ends_on"] < local_date:
                continue
            sessions = sorted(
                (
                    self.session(row["id"])
                    for row in self.records.session_rows.values()
                    if row["class_id"] == group["id"]
                    and datetime.fromisoformat(row["starts_at"]) >= reference_at
                ),
                key=lambda session: (session.starts_at, session.id),
            )[:9]
            items.append(
                {
                    "id": group["id"],
                    "name": group["name"],
                    "level": group["level"],
                    "prerequisites": group.get("prerequisites"),
                    "term": {
                        "id": term["id"],
                        "name": term["name"],
                        "starts_on": term["starts_on"],
                        "ends_on": term["ends_on"],
                        "current_at_source": term["starts_on"] <= local_date <= term["ends_on"],
                    },
                    "location": {
                        "id": location["id"],
                        "name": location["name"],
                        "timezone": location["timezone"],
                    },
                    "upcoming_sessions": [
                        {
                            "id": str(session.id),
                            "starts_at": session.starts_at.astimezone(zone).isoformat(),
                            "ends_at": session.ends_at.astimezone(zone).isoformat(),
                            "weekday": session.starts_at.astimezone(zone).strftime("%A"),
                        }
                        for session in sessions[:8]
                    ],
                    "sessions_truncated": len(sessions) > 8,
                }
            )
            references.extend(
                ["class:" + group["id"], "term:" + term["id"], "location:" + location["id"]]
            )
            references.extend("session:" + str(session.id) for session in sessions[:8])
        return {
            "items": items,
            "limit": 30,
            "truncated": len(candidates) > 30,
            "reference_at": reference_at.isoformat(),
            "references": list(dict.fromkeys(references)),
        }

    @staticmethod
    def _item(session):
        group = session.regular_class
        zone = ZoneInfo(group.location.timezone)
        return {
            "id": str(session.id),
            "class_id": str(session.class_id),
            "class_name": group.name,
            "level": group.level,
            "prerequisites": group.prerequisites,
            "location_id": str(group.location_id),
            "starts_at": session.starts_at.astimezone(zone).isoformat(),
            "ends_at": session.ends_at.isoformat(),
            "capacity": session.capacity,
            "remaining_places": max(0, session.capacity - len(session.students)),
            "makeup_availability": (
                "eligibility unknown until teacher approval; capacity rechecked on booking"
            ),
            "placement": "requires policy or teacher judgment",
        }

    def _search(self, arguments, cursor):
        lower = datetime.combine(
            date.fromisoformat(arguments["from_date"]) - timedelta(days=1), time.min, UTC
        )
        upper = datetime.combine(
            date.fromisoformat(arguments["to_date"]) + timedelta(days=2), time.min, UTC
        )
        sessions = sorted(
            (
                session
                for value in self.records.session_rows
                if (session := self.session(value))
                and lower <= session.starts_at < upper
                and (cursor is None or (session.starts_at, session.id) > cursor)
                and (
                    not arguments.get("level") or arguments["level"] == session.regular_class.level
                )
                and (
                    not arguments.get("location_id")
                    or arguments["location_id"] == str(session.regular_class.location_id)
                )
            ),
            key=lambda row: (row.starts_at, row.id),
        )[:500]
        items, scanned, last_session = [], 0, None
        for session in sessions:
            scanned += 1
            last_session = session
            local = session.starts_at.astimezone(ZoneInfo(session.regular_class.location.timezone))
            if not arguments["from_date"] <= local.date().isoformat() <= arguments["to_date"]:
                continue
            if arguments.get("weekday") is not None and arguments["weekday"] != local.weekday():
                continue
            items.append(self._item(session))
            if len(items) == 30:
                break
        next_cursor = (
            [last_session.starts_at.isoformat(), str(last_session.id)]
            if last_session and (scanned == 500 or len(items) == 30)
            else None
        )
        return {
            "items": items,
            "limit": 30,
            "next_cursor": next_cursor,
            "references": ["session:" + row["id"] for row in items],
        }
