"""Verify new owner workflows through intake, revision and atomic review."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from studio_copilot.agent import makeup, session_actions
from studio_copilot.agent.contracts import Draft, Routing, TrialInterpretation
from studio_copilot.agent.session_actions import _details, _offer_text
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

from .helpers import review, start

pytestmark = pytest.mark.integration


def route(kind, intent):
    return Routing(
        action=kind,
        intents=[intent],
        request_summary="Student request",
        needs_clarification=False,
        reason="Scripted for this scenario.",
    )


def test_absence_releases_one_place_and_supports_makeup_after_class(
    rig, scenario, db_engine, trial_request, monkeypatch
):
    model = rig[1]
    model.routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        source = db.get(Message, scenario["source"])
        source.body = "I can't come this Monday."
        db.get(ClassSession, scenario["session"]).capacity = 1
        enrolment_id = db.scalar(
            select(Enrolment.id).where(Enrolment.student_id == scenario["student"])
        )
        attendance_count = db.scalar(select(func.count()).select_from(SessionAttendance))
    run = start(rig, scenario)
    assert run["draft_details"]["action_proposal"]["kind"] == "absence_notice"
    assert run["draft_details"]["action_proposal"]["releases_seat"] is True
    with Session(db_engine) as db:
        assert db.get(ClassSession, scenario["session"]).students == [scenario["student"]]
        assert db.scalar(select(SessionAction)) is None
    result = review(rig[0], run, "approve")
    assert result.status_code == 200, result.text
    repeat = review(rig[0], run, "approve")
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["approved_response_id"] == result.json()["approved_response_id"]
    with Session(db_engine) as db, db.begin():
        record = db.scalars(select(SessionAction)).one()
        assert record.source_message_id == scenario["source"]
        assert record.received_at == db.get(Message, scenario["source"]).occurred_at
        assert record.released_roster_seat
        assert db.get(ClassSession, scenario["session"]).students == []
        assert db.get(Enrolment, enrolment_id).status == "active"
        assert db.scalar(select(func.count()).select_from(SessionAttendance)) == attendance_count
        followup = Message(
            conversation_id=scenario["conversation"],
            kind="student_email",
            body="Could I make it up on Thursday?",
            occurred_at=datetime.fromisoformat("2027-02-09T10:00:00+11:00"),
        )
        db.add(followup)
        db.flush()
        next_scenario = {**scenario, "source": followup.id}

    class AfterOriginalClass(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat("2027-02-09T10:00:00+11:00").astimezone(tz)

    monkeypatch.setattr(makeup, "datetime", AfterOriginalClass)
    model.routing = None
    model.draft = lambda context: Draft(
        body="Verified makeup.",
        rationale="Verified session.",
        questions=[],
        references=["session:" + str(trial_request["session"])],
        booking_session_id=trial_request["session"],
    )
    followup_run = start(rig, next_scenario)
    verified = next(
        item["result"]
        for item in followup_run["evidence"]
        if item["tool"] == "verify_makeup_request"
    )
    assert verified["verified"]
    assert verified["registered_notice"]
    assert verified["released_roster_seat"]
    assert verified["attendance_status"] == "unknown"
    assert verified["absence_message_id"] == str(scenario["source"])
    assert followup_run["draft_details"]["booking_session_id"] == str(trial_request["session"])
    approved = review(rig[0], followup_run, "approve")
    assert approved.status_code == 200, approved.text
    with Session(db_engine) as db:
        assert db.get(ClassSession, trial_request["session"]).students == [scenario["student"]]
        assert db.get(ClassSession, scenario["session"]).students == []


def test_late_notice_records_the_notification(rig, scenario, db_engine):
    rig[1].routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        source = db.get(Message, scenario["source"])
        source.body = "I missed my class on 2027-02-08."
        source.occurred_at = db.get(ClassSession, scenario["session"]).ends_at + timedelta(hours=1)
    run = start(rig, scenario)
    assert run["draft_details"]["action_proposal"]["releases_seat"] is False
    result = review(rig[0], run, "approve")
    assert result.status_code == 200, result.text
    with Session(db_engine) as db:
        record = db.scalars(select(SessionAction)).one()
        original = db.get(ClassSession, scenario["session"])
        assert record.received_at > original.starts_at
        assert not record.released_roster_seat
        assert original.students == [scenario["student"]]


@pytest.fixture
def trial_request(db_engine, scenario):
    with Session(db_engine) as db, db.begin():
        original = db.get(ClassSession, scenario["session"])
        cls = StudioClass(
            name="Thursday Level 2",
            level="Level 2",
            term_id=original.regular_class.term_id,
            location_id=original.regular_class.location_id,
        )
        start_at = datetime.fromisoformat("2027-02-11T18:00:00+11:00")
        session = ClassSession(
            regular_class=cls,
            starts_at=start_at,
            ends_at=start_at + timedelta(hours=1),
            capacity=1,
        )
        student = Student(
            display_name="New Student", email="trial@example.test", highest_level="Level 2"
        )
        conversation = Conversation(student=student, subject="Trial")
        message = Message(
            conversation=conversation,
            kind="student_email",
            body="Please book my first trial in Level 2 on 2027-02-11 at 6 pm.",
            occurred_at=datetime.fromisoformat("2027-02-07T10:00:00+11:00"),
        )
        db.add_all([session, message])
        db.flush()
        return {
            "conversation": conversation.id,
            "source": message.id,
            "session": session.id,
            "student": student.id,
        }


def configure_trial(model):
    model.routing = route("trial_booking", "new_student_enquiry")
    model.interpret_trial = lambda context: TrialInterpretation(
        request_summary="Book one trial",
        missing_details=[],
        enduring_preferences=[],
        class_name="Level 2",
        local_date="2027-02-11",
        local_time="18:00",
        location_name=None,
        accepts_offer=False,
        request_quote=context["source"]["body"],
    )


@pytest.mark.parametrize(
    "request_wording",
    [
        "first trial",
        "first session",
        "very first session",
        "first one-off class",
        "first one‑off class",
    ],
)
def test_trial_approval_adds_only_one_dated_membership(
    rig, trial_request, db_engine, request_wording
):
    with Session(db_engine) as db, db.begin():
        source = db.get(Message, trial_request["source"])
        source.body = source.body.replace("first trial", request_wording)
    configure_trial(rig[1])
    run = start(rig, trial_request)
    assert run["draft_details"]["action_proposal"]["kind"] == "trial_booking"
    with Session(db_engine) as db:
        assert not db.get(ClassSession, trial_request["session"]).students
    first = review(rig[0], run, "approve")
    assert first.status_code == 200, first.text
    repeated = review(rig[0], run, "approve")
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["approved_response_id"] == first.json()["approved_response_id"]
    with Session(db_engine) as db:
        assert db.get(ClassSession, trial_request["session"]).students == [trial_request["student"]]
        assert db.scalars(select(SessionAction)).one().kind == "trial_booking"
        assert (
            db.scalar(select(Enrolment).where(Enrolment.student_id == trial_request["student"]))
            is None
        )


def test_ambiguous_thread_clarification_approval_finishes_without_booking(
    rig, trial_request, db_engine
):
    with Session(db_engine) as db, db.begin():
        db.get(Message, trial_request["source"]).body = "Please book the second option."
        original_context = dict(db.get(Student, trial_request["student"]).context)
    rig[1].fail_reconcile = True
    run = start(rig, trial_request)
    assert run["draft_details"]["thread_context"]["status"] == "needs_confirmation"
    assert not run["draft_details"].get("action_proposal")
    assert not run["draft_details"].get("booking_session_id")

    first = review(rig[0], run, "approve")
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "approved"
    repeated = review(rig[0], run, "approve")
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["approved_response_id"] == first.json()["approved_response_id"]
    with Session(db_engine) as db:
        assert not db.get(ClassSession, trial_request["session"]).students
        assert db.scalar(select(func.count()).select_from(SessionAction)) == 0
        assert db.get(Student, trial_request["student"]).context == original_context


@pytest.mark.parametrize(
    "body",
    [
        "Is the Level 2 trial on 2027-02-11 at 6 pm available?",
        "Please book my Level 2 trial on 2027-02-11 at 6 pm if it's free.",
        "Please book my Level 2 trial on 2027-02-11 at 6 pm or 7 pm.",
        "Please book my first trial.\n\n> Level 2 on 2027-02-11 at 6 pm.",
        "Please book my Level 1 trial on 2027-02-11 at 6 pm. Is Level 2 available?",
        "Please book my Level 2 trial on 2027-02-11 at 6 pm at Northcote.",
        "Please book my Level 2 trial on 11 February 2028 at 6 pm.",
        "Please book my Level 2 trial on 11 February, 2028 at 6 pm.",
        "Please book my Level 2 trial on Friday 2027-02-11 at 6 pm.",
        "Please book a Level 2 and Tap trial on 2027-02-11 at 6 pm.",
        "Please book my Level 2 trial on 2027-02-11 at 6 pm, Northcote.",
    ],
)
def test_trial_without_single_explicit_consent_has_no_proposal(rig, trial_request, db_engine, body):
    configure_trial(rig[1])
    with Session(db_engine) as db, db.begin():
        db.get(Message, trial_request["source"]).body = body
    run = start(rig, trial_request)
    assert not run["draft_details"].get("action_proposal")


def test_trial_placement_correction_requires_revision(rig, trial_request, db_engine):
    configure_trial(rig[1])
    with Session(db_engine) as db, db.begin():
        db.get(Student, trial_request["student"]).highest_level = ""
    first = start(rig, trial_request)
    assert not first["draft_details"].get("action_proposal")
    revised = review(
        rig[0], first, "revise", feedback="Trial placement confirmed: Thursday Level 2"
    )
    assert revised.status_code == 200, revised.text
    run = revised.json()
    assert run["draft_details"]["action_proposal"]["kind"] == "trial_booking"
    assert review(rig[0], first, "approve").status_code == 409
    assert review(rig[0], run, "approve").status_code == 200


def test_trial_session_change_invalidates_approval(rig, trial_request, db_engine):
    configure_trial(rig[1])
    run = start(rig, trial_request)
    with Session(db_engine) as db, db.begin():
        session = db.get(ClassSession, trial_request["session"])
        session.starts_at += timedelta(minutes=30)
        session.ends_at += timedelta(minutes=30)
    assert review(rig[0], run, "approve").status_code == 409
    with Session(db_engine) as db:
        assert not db.get(ClassSession, trial_request["session"]).students
        assert db.scalar(select(SessionAction)) is None


def test_trial_and_makeup_compete_for_the_last_place(rig, scenario, trial_request, db_engine):
    model = rig[1]
    with Session(db_engine) as db, db.begin():
        db.get(
            Message, scenario["source"]
        ).body = "I will miss my class on 2027-02-08. Could I attend 2027-02-11 instead?"
    model.draft = lambda context: Draft(
        body="Thursday selected.",
        rationale="Verified session.",
        questions=[],
        references=["session:" + str(trial_request["session"])],
        booking_session_id=trial_request["session"],
    )
    makeup = start(rig, scenario)
    assert makeup["draft_details"]["booking_session_id"] == str(trial_request["session"])
    configure_trial(model)
    trial = start(rig, trial_request)
    assert trial["draft_details"]["action_proposal"]["kind"] == "trial_booking"
    barrier = Barrier(2)

    def approve(run):
        barrier.wait(timeout=5)
        return review(rig[0], run, "approve")

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(approve, [makeup, trial]))
    assert sorted(result.status_code for result in results) == [200, 409]
    winner = next(result.json() for result in results if result.status_code == 200)
    with Session(db_engine) as db:
        student = db.get(Conversation, UUID(winner["conversation_id"])).student_id
        assert db.get(ClassSession, trial_request["session"]).students == [student]
        assert db.scalar(select(func.count()).select_from(SessionAction)) == int(
            student == trial_request["student"]
        )


@pytest.mark.parametrize("edited", [False, True])
def test_short_acceptance_reuses_only_an_unedited_verified_trial_offer(
    rig, trial_request, db_engine, edited
):
    configure_trial(rig[1])
    rig[1].interpret_trial = lambda context: TrialInterpretation(
        request_summary="Accept trial",
        missing_details=[],
        enduring_preferences=[],
        class_name=None,
        local_date=None,
        local_time=None,
        location_name=None,
        accepts_offer=True,
        request_quote="Yes, please.",
    )
    with Session(db_engine) as db, db.begin():
        first = db.get(Message, trial_request["source"])
        first.body = "Is a Level 2 trial available?"
        target = db.get(ClassSession, trial_request["session"])
        base = datetime.now(UTC)
        first.created_at = base - timedelta(minutes=3)
        offer = _offer_text(target)
        reply = Message(
            conversation_id=first.conversation_id,
            kind="teacher_response",
            body=offer + "\nThat offer has been withdrawn." if edited else offer,
            created_at=base - timedelta(minutes=2),
            occurred_at=first.occurred_at + timedelta(hours=1),
        )
        db.add(reply)
        db.flush()
        db.add(
            AgentRun(
                conversation_id=first.conversation_id,
                source_message_id=first.id,
                approved_response_id=reply.id,
                status="approved",
                policy_snapshot={},
                draft_details={"trial_offer": _details(target), "body": offer},
            )
        )
        acceptance = Message(
            conversation_id=first.conversation_id,
            kind="student_email",
            body="Yes, please.",
            created_at=base - timedelta(minutes=1),
            occurred_at=first.occurred_at + timedelta(hours=2),
        )
        db.add(acceptance)
        db.flush()
        request = {**trial_request, "source": acceptance.id}
    run = start(rig, request)
    if edited:
        assert not run["draft_details"].get("action_proposal")
        return
    assert run["draft_details"]["action_proposal"]["session"]["id"] == str(trial_request["session"])
    result = review(rig[0], run, "approve")
    assert result.status_code == 200, result.text


def test_acceptance_of_approved_natural_language_offer_is_verified_and_booked(
    rig, trial_request, db_engine
):
    from studio_copilot.agent.session_actions import _local_start

    with Session(db_engine) as db, db.begin():
        first = db.get(Message, trial_request["source"])
        target = db.get(ClassSession, trial_request["session"])
        session_start = _local_start(target)
        level = target.regular_class.level
        location = target.regular_class.location.name
        base = datetime.now(UTC)
        first.created_at = base - timedelta(minutes=3)
        offer = (
            f"{level} is {session_start:%A} {session_start.day} {session_start:%B %Y}, "
            f"{session_start:%H:%M} at {location}. Would you like me to book that class?"
        )
        reply = Message(
            conversation_id=first.conversation_id,
            kind="teacher_response",
            body=offer,
            created_at=base - timedelta(minutes=2),
            occurred_at=first.occurred_at + timedelta(hours=1),
        )
        db.add(reply)
        db.flush()
        db.add(
            AgentRun(
                conversation_id=first.conversation_id,
                source_message_id=first.id,
                approved_response_id=reply.id,
                status="approved",
                policy_snapshot={},
                draft_details={"body": offer},
            )
        )
        acceptance = Message(
            conversation_id=first.conversation_id,
            kind="student_email",
            body="Yes please!",
            created_at=base - timedelta(minutes=1),
            occurred_at=first.occurred_at + timedelta(hours=2),
        )
        db.add(acceptance)
        db.flush()
        request = {**trial_request, "source": acceptance.id}
        day, clock = session_start.date().isoformat(), session_start.time().strftime("%H:%M")
    configure_trial(rig[1])
    rig[1].interpret_trial = lambda context: TrialInterpretation(
        request_summary="Accept trial",
        missing_details=[],
        enduring_preferences=[],
        class_name=level,
        local_date=day,
        local_time=clock,
        location_name=location,
        accepts_offer=True,
        request_quote="Yes please!",
    )
    run = start(rig, request)
    assert run["draft_details"]["action_proposal"]["session"]["id"] == str(trial_request["session"])
    result = review(rig[0], run, "approve")
    assert result.status_code == 200, result.text


def test_prior_trial_remains_recorded_after_roster_removal(rig, trial_request, db_engine):
    configure_trial(rig[1])
    first = start(rig, trial_request)
    assert review(rig[0], first, "approve").status_code == 200
    with Session(db_engine) as db, db.begin():
        source = db.get(Message, trial_request["source"])
        db.get(ClassSession, trial_request["session"]).students = []
        repeated = Message(
            conversation_id=source.conversation_id,
            kind="student_email",
            body=source.body,
            occurred_at=source.occurred_at + timedelta(hours=1),
        )
        db.add(repeated)
        db.flush()
        request = {**trial_request, "source": repeated.id}
    current = start(rig, request)
    assert not current["draft_details"].get("action_proposal")
    assert "already recorded" in current["draft_details"]["rationale"]


def test_named_absence_can_resolve_two_classes_on_the_same_day(rig, scenario, db_engine):
    rig[1].routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        original = db.get(ClassSession, scenario["session"])
        new_class = StudioClass(
            name="Evening Tap",
            level="Level 2",
            term_id=original.regular_class.term_id,
            location_id=original.regular_class.location_id,
        )
        db.add(
            Enrolment(
                student_id=scenario["student"],
                regular_class=new_class,
                starts_on=original.regular_class.term.starts_on,
            )
        )
        db.add(
            ClassSession(
                regular_class=new_class,
                starts_at=original.starts_at + timedelta(hours=2),
                ends_at=original.ends_at + timedelta(hours=2),
                capacity=12,
                students=[scenario["student"]],
            )
        )
        db.get(
            Message, scenario["source"]
        ).body = "I can't attend Monday Level 2 at 6 pm on 2027-02-08."
    run = start(rig, scenario)
    assert run["draft_details"]["action_proposal"]["session"]["id"] == str(scenario["session"])
    result = review(rig[0], run, "approve")
    assert result.status_code == 200, result.text


def test_registered_notice_cannot_book_the_wrong_requested_time(
    rig, scenario, trial_request, db_engine
):
    model = rig[1]
    model.routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        db.get(Message, scenario["source"]).body = "I can't come this Monday."
    notice = start(rig, scenario)
    assert review(rig[0], notice, "approve").status_code == 200
    with Session(db_engine) as db, db.begin():
        original = db.get(Message, scenario["source"])
        followup = Message(
            conversation_id=original.conversation_id,
            kind="student_email",
            body="Could I make it up on Thursday at 7 pm?",
            occurred_at=original.occurred_at + timedelta(hours=2),
        )
        db.add(followup)
        db.flush()
        request = {**scenario, "source": followup.id}
    model.routing = None
    model.draft = lambda context: Draft(
        body="Thursday selected.",
        rationale="Scripted booking.",
        questions=[],
        references=["session:" + str(trial_request["session"])],
        booking_session_id=trial_request["session"],
    )
    run = start(rig, request)
    assert run["draft_details"]["booking_session_id"] is None
    validated = next(
        item["result"] for item in run["evidence"] if item["tool"] == "validate_makeup_candidates"
    )
    assert {
        "session_id": str(trial_request["session"]),
        "reason": "requested_date_mismatch",
    } in validated["excluded"]


def test_cancellation_draft_stale_after_the_class_starts(rig, scenario, db_engine, monkeypatch):
    rig[1].routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        db.get(Message, scenario["source"]).body = "I can't come this Monday."
    run = start(rig, scenario)
    assert run["draft_details"]["action_proposal"]["releases_seat"]

    class AtClassStart(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat("2027-02-08T18:00:00+11:00").astimezone(tz)

    monkeypatch.setattr(session_actions, "datetime", AtClassStart)
    assert review(rig[0], run, "approve").status_code == 409
    with Session(db_engine) as db:
        assert db.get(ClassSession, scenario["session"]).students == [scenario["student"]]
        assert db.scalar(select(SessionAction)) is None
    revised = review(rig[0], run, "revise", regenerate=True)
    assert revised.status_code == 200, revised.text
    assert not revised.json()["draft_details"]["action_proposal"]["releases_seat"]


def test_new_trial_can_book_the_released_place(rig, scenario, trial_request, db_engine):
    model = rig[1]
    with Session(db_engine) as db, db.begin():
        db.get(ClassSession, scenario["session"]).capacity = 1
        db.get(Message, scenario["source"]).body = "Please cancel my Level 2 booking on 2027-02-08."
        db.get(
            Message, trial_request["source"]
        ).body = "Please book a Level 2 trial on 2027-02-08 at 6 pm."
    configure_trial(model)
    extract = model.interpret_trial
    model.interpret_trial = lambda context: extract(context).model_copy(
        update={"local_date": "2027-02-08"}
    )
    full = start(rig, trial_request)
    assert "no remaining capacity" in full["draft_details"]["rationale"]
    assert not full["draft_details"].get("action_proposal")

    model.routing = route("absence_notice", "absence")
    cancellation = start(rig, scenario)
    assert review(rig[0], cancellation, "approve").status_code == 200

    regenerated = review(rig[0], full, "revise", regenerate=True)
    assert regenerated.status_code == 200, regenerated.text
    revised = regenerated.json()
    assert revised["draft_details"]["action_proposal"]["session"]["id"] == str(scenario["session"])
    approved = review(rig[0], revised, "approve")
    assert approved.status_code == 200, approved.text
    with Session(db_engine) as db:
        assert db.get(ClassSession, scenario["session"]).students == [trial_request["student"]]


def test_repeat_notice_does_not_release_a_manually_restored_place(rig, scenario, db_engine):
    rig[1].routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        db.get(Message, scenario["source"]).body = "I can't come this Monday."
    run = start(rig, scenario)
    assert review(rig[0], run, "approve").status_code == 200
    with Session(db_engine) as db, db.begin():
        db.get(ClassSession, scenario["session"]).students = [scenario["student"]]
        source = db.get(Message, scenario["source"])
        repeat = Message(
            conversation_id=source.conversation_id,
            kind="student_email",
            body=source.body,
            occurred_at=source.occurred_at + timedelta(hours=1),
        )
        db.add(repeat)
        db.flush()
        request = {**scenario, "source": repeat.id}
    current = start(rig, request)
    assert not current["draft_details"].get("action_proposal")
    approved = review(rig[0], current, "approve")
    assert approved.status_code == 200, approved.text
    with Session(db_engine) as db:
        assert db.get(ClassSession, scenario["session"]).students == [scenario["student"]]
        assert len(db.scalars(select(SessionAction)).all()) == 1


def test_cancelled_session_is_not_a_makeup_candidate_for_itself(rig, scenario, db_engine):
    model = rig[1]
    model.routing = route("absence_notice", "absence")
    with Session(db_engine) as db, db.begin():
        db.get(Message, scenario["source"]).body = "I can't come this Monday."
    cancellation = start(rig, scenario)
    assert review(rig[0], cancellation, "approve").status_code == 200
    with Session(db_engine) as db, db.begin():
        source = db.get(Message, scenario["source"])
        followup = Message(
            conversation_id=source.conversation_id,
            kind="student_email",
            body="Could I make it up on Monday?",
            occurred_at=source.occurred_at + timedelta(hours=1),
        )
        db.add(followup)
        db.flush()
        request = {**scenario, "source": followup.id}

    model.routing = None
    extract = model.interpret_makeup
    model.interpret_makeup = lambda context: extract(context).model_copy(
        update={"preferred_date": "2027-02-08", "preferred_weekday": "Monday"}
    )
    model.draft = lambda context: Draft(
        body="Proposed makeup.",
        rationale="Scripted proposal.",
        questions=[],
        references=["session:" + str(scenario["session"])],
        booking_session_id=scenario["session"],
    )
    run = start(rig, request)
    assert run["draft_details"]["booking_session_id"] is None
    validation = next(
        item["result"] for item in run["evidence"] if item["tool"] == "validate_makeup_candidates"
    )
    assert {"session_id": str(scenario["session"]), "reason": "original_session"} in validation[
        "excluded"
    ]
