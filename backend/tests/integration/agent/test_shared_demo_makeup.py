"""Compare the same deterministic rules with PostgreSQL and fictional records."""

from copy import deepcopy
from datetime import date, datetime
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Uuid
from sqlalchemy.orm import Session

from studio_copilot.agent.makeup import (
    WorkspaceMakeupReader,
    evidence_result,
    gather_makeup_records,
    validated_candidate_ids,
)
from studio_copilot.persistence.models import (
    AgentRun,
    ClassSession,
    Conversation,
    Enrolment,
    Location,
    Message,
    SessionAttendance,
    Student,
    StudioClass,
    Term,
)
from studio_copilot.public_demo.records import FictionalRecords, example_records

pytestmark = pytest.mark.integration


def _materialize(db, data):
    for table, model in (
        ("terms", Term),
        ("locations", Location),
        ("classes", StudioClass),
        ("students", Student),
        ("class_sessions", ClassSession),
        ("enrolments", Enrolment),
        ("session_attendance", SessionAttendance),
        ("conversations", Conversation),
        ("messages", Message),
        ("agent_runs", AgentRun),
    ):
        for row in data[table]:
            native = dict(row)
            for column in model.__table__.columns:
                key = column.name
                if native.get(key) is None:
                    continue
                if isinstance(column.type, Uuid):
                    native[key] = UUID(native[key])
                elif key in {"created_at", "updated_at", "occurred_at", "starts_at", "ends_at"}:
                    native[key] = datetime.fromisoformat(native[key])
                elif key in {"starts_on", "ends_on"}:
                    native[key] = date.fromisoformat(native[key])
                elif key == "students":
                    native[key] = [UUID(value) for value in native[key]]
            db.add(model(**native))
        db.flush()


@pytest.mark.parametrize("case", ["pending", "booked", "full", "above_level", "ambiguous"])
def test_owner_and_demo_apply_the_same_makeup_rules(db_engine, case):
    data = deepcopy(example_records())
    alex = "97aa529c-2ca7-5ee9-86c6-0d7c9da03752"
    maya = "5032d2ca-83cc-546f-9f4f-e46202247081"
    saturday = "df96032d-5ce8-561e-948f-bda79b05887e"
    slot = next(row for row in data["class_sessions"] if row["id"] == saturday)
    source = next(row for row in data["messages"] if row["id"] == alex)
    desired_time = "18:00"
    if case == "full":
        slot["capacity"] = len(slot["students"])
    elif case == "above_level":
        source["body"] = "Saturday 2027-02-13 at 7:30 pm instead, please."
        desired_time = "19:30"
    elif case == "ambiguous":
        source["body"] = "Saturday 2027-02-13 instead, please."
        desired_time = None
    fiction = FictionalRecords(data)
    context = fiction.context_for_message(maya if case == "booked" else alex)
    state = {
        "run_id": str(uuid4()),
        "flow": "makeup",
        "context": context,
        "interpretation": {
            "absence_date": "2027-02-08",
            "absence_message_id": context["history"][0]["id"],
            "preferred_date": "2027-02-13",
            "preferred_time": desired_time,
            "missing_details": [],
        },
    }
    demo = fiction.makeup(state)["evidence"]
    with Session(db_engine) as db:
        _materialize(db, data)
        owner_reader = WorkspaceMakeupReader(
            db, UUID(context["student"]["id"]), UUID(context["source"]["id"]), context["policy"]
        )
        owner = gather_makeup_records(owner_reader, state, fiction.now)["evidence"]

    assert [item["tool"] for item in owner] == [item["tool"] for item in demo]
    for key in ("verified", "attendance_status", "existing_makeup_session_id", "issues"):
        assert evidence_result(owner, "verify_makeup_request").get(key) == evidence_result(
            demo, "verify_makeup_request"
        ).get(key)
    assert validated_candidate_ids(owner) == validated_candidate_ids(demo)
    assert evidence_result(owner, "validate_makeup_candidates") == evidence_result(
        demo, "validate_makeup_candidates"
    )
    if case == "pending":
        assert validated_candidate_ids(demo) == {UUID(saturday)}
        for result in (owner, demo):
            slot = next(
                row
                for row in evidence_result(result, "search_sessions")["items"]
                if row["id"] == saturday
            )
            assert (slot["remaining_places"], slot["makeup_status"]) == (10, "awaiting_review")
    else:
        assert not validated_candidate_ids(demo)
    if case == "booked":
        assert (
            evidence_result(demo, "verify_makeup_request")["existing_makeup_session_id"] == saturday
        )


@pytest.mark.parametrize(
    "case",
    [
        "absence_future",
        "absence_historical",
        "trial",
        "trial_full",
        "trial_conditional",
        "trial_placement",
    ],
)
def test_owner_and_demo_share_action_checks_and_drafts(db_engine, case):
    from datetime import UTC

    from studio_copilot.agent.makeup import approved_absence
    from studio_copilot.agent.session_actions import (
        _prior_trial,
        action_draft,
        gather_action_from_reader,
    )
    from studio_copilot.bookings.service import session_booking_issue
    from studio_copilot.public_demo.records import CASES

    data = deepcopy(example_records())
    absence = case.startswith("absence")
    source_id = "97aa529c-2ca7-5ee9-86c6-0d7c9da03752" if absence else CASES["riley"]
    source = next(row for row in data["messages"] if row["id"] == source_id)
    source["occurred_at"] = (
        "2027-02-12T10:00:00+11:00" if case == "absence_historical" else "2027-02-11T10:00:00+11:00"
    )
    source["body"] = (
        "I can't come this Thursday."
        if absence
        else "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
    )
    if case == "absence_historical":
        source["body"] = "I missed my class on 2027-02-11."
    if case == "trial_conditional":
        source["body"] = source["body"].replace(".", " if it is free.")
    if case == "trial_full":
        target = next(
            row for row in data["class_sessions"] if row["starts_at"].startswith("2027-02-13T16:")
        )
        target["students"] = [data["students"][0]["id"]]
        target["capacity"] = 1
    records = FictionalRecords(data)
    context = records.context_for_message(source_id)
    if absence:
        parsed = {
            "absence_date": "2027-02-11",
            "absence_class_id": None,
            "missing_details": [],
            "enduring_preferences": [],
        }
        flow = "absence_notice"
    else:
        parsed = {
            "class_name": "Level 1",
            "local_date": "2027-02-13",
            "local_time": "16:00",
            "location_name": "Brunswick",
            "request_quote": source["body"],
            "accepts_offer": False,
            "missing_details": [],
            "enduring_preferences": [],
        }
        flow = "trial_booking"
    state = {
        "run_id": str(uuid4()),
        "flow": flow,
        "context": context,
        "interpretation": parsed,
        "feedback": "Trial placement confirmed: Adult Ballet · Level 1 · Saturday"
        if case == "trial"
        else "",
    }
    demo = records.session_action(state)
    with Session(db_engine) as db:
        _materialize(db, data)
        student_id, source_uuid = UUID(context["student"]["id"]), UUID(source_id)
        reader = WorkspaceMakeupReader(db, student_id, source_uuid, context["policy"])
        owner = gather_action_from_reader(
            reader,
            state,
            now=records.now,
            booking_issue=lambda session, now: session_booking_issue(db, student_id, session, now),
            prior_trial=lambda: bool(_prior_trial(db, student_id)),
            student=lambda: db.get(Student, student_id),
            absence_recorded=lambda session: (
                approved_absence(db, student_id, session.id) is not None
            ),
        )
    owner_result = evidence_result(owner["evidence"], "verify_session_action")
    demo_result = evidence_result(demo["evidence"], "verify_session_action")
    for key in ("kind", "issue", "needs_placement", "releases_seat", "already_recorded"):
        assert owner_result.get(key) == demo_result.get(key)
    if owner_result["session"]:
        for key in ("id", "class_id", "class_name", "location_id", "level", "prerequisites"):
            assert owner_result["session"][key] == demo_result["session"][key]
        for key in ("starts_at", "ends_at"):
            assert datetime.fromisoformat(owner_result["session"][key]).astimezone(
                UTC
            ) == datetime.fromisoformat(demo_result["session"][key]).astimezone(UTC)
    owner_draft = action_draft({**state, "evidence": owner["evidence"]})
    demo_draft = action_draft({**state, "evidence": demo["evidence"]})
    assert owner_draft["body"] == demo_draft["body"]
    assert bool(owner_draft.get("action_proposal")) == bool(demo_draft.get("action_proposal"))
