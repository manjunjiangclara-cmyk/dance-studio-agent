"""Only evidenced makeup candidates may become explicit approval side effects."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from pydantic import ValidationError

from studio_copilot.agent.contracts import Draft, Review, Routing
from studio_copilot.agent.makeup import (
    _explicit_absence_notice,
    _next_class_notice,
    _next_enrolled_session,
    _relative_notice_matches,
)
from studio_copilot.agent.workflow.nodes import _validate_booking_proposal, select_flow


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("I will miss my Monday class on 2027-02-08.", True),
        ("I missed my class on 2027-02-08. Can I make it up?", True),
        ("What should I wear on 2027-02-08?", False),
        ("I will not miss my class on 2027-02-08.", False),
        ("I will miss my class on 2027-02-08 if I am ill.", False),
        ("I will miss my class on 2027-02-09.", False),
        ("I might miss my class on 2027-02-08.", False),
        ("I will miss my class on 2027-02-08. Actually I will attend.", False),
        ("This is only an example: I will miss my class on 2027-02-08.", False),
        ("I will miss my Tuesday class on 2027-02-08.", False),
    ],
)
def test_notice_recognizer_requires_an_explicit_matching_statement(text, expected):
    assert _explicit_absence_notice(SimpleNamespace(body=text), date(2027, 2, 8)) is expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("I am going to miss the next class", True),
        ("I'll miss my next class.", True),
        ("I'm going to miss next class", True),
        ("I can't attend my next class", True),
        ("Hi, I'm going to miss the next class. Can I book a makeup? Thanks!", True),
        ("I'll miss the next class. Can I make it up?", True),
        ("I might miss the next class", False),
        ("I am not going to miss the next class", False),
        ("I am going to miss the next class if I am ill", False),
    ],
)
def test_next_class_notice_requires_an_unconditional_absence(text, expected):
    assert _next_class_notice(SimpleNamespace(body=text)) is expected


def test_next_class_resolution_requires_a_unique_next_enrolled_session():
    now = datetime(2027, 2, 1, tzinfo=UTC)
    student = uuid4()
    class_id = uuid4()

    def session(hours, enrolled=True):
        return SimpleNamespace(
            starts_at=now + timedelta(hours=hours),
            class_id=class_id if enrolled else uuid4(),
            regular_class=SimpleNamespace(location=SimpleNamespace(timezone="Australia/Melbourne")),
        )

    first, later, unrelated = session(24), session(48), session(1, False)

    class Reader:
        sessions = [later, unrelated, first]

        def upcoming_sessions(self, student_id, after):
            return [s for s in self.sessions if s.starts_at > after]

        def tool(self, name, arguments):
            assert name == "get_enrolments"
            return {"items": [{"class_id": str(class_id)}]}

    reader = Reader()
    notice = SimpleNamespace(occurred_at=now)
    assert _next_enrolled_session(reader, student, notice) is first
    reader.sessions.append(session(24))
    assert _next_enrolled_session(reader, student, notice) is None
    reader.sessions = [unrelated]
    assert _next_enrolled_session(reader, student, notice) is None


def test_relative_notice_rechecks_followups_and_the_resolved_session():
    now = datetime(2027, 2, 1, tzinfo=UTC)
    student, class_id = uuid4(), uuid4()
    session = SimpleNamespace(
        id=uuid4(),
        starts_at=now + timedelta(days=1),
        class_id=class_id,
        regular_class=SimpleNamespace(location=SimpleNamespace(timezone="Australia/Melbourne")),
    )
    notice = SimpleNamespace(
        id=uuid4(), body="I am going to miss the next class", occurred_at=now, created_at=now
    )
    source = SimpleNamespace(
        id=uuid4(), body="Thursday instead, please.", created_at=now + timedelta(minutes=1)
    )

    class Reader:
        sessions = [session]
        followups = [source]

        def upcoming_sessions(self, student_id, after):
            return self.sessions

        def tool(self, name, arguments):
            return {"items": [{"class_id": str(class_id)}]}

        def notice_followups(self, message):
            return self.followups

    reader = Reader()
    day = date(2027, 2, 2)
    assert _relative_notice_matches(reader, student, notice, source, session, day)
    source.body = "Actually, I will attend."
    assert not _relative_notice_matches(reader, student, notice, source, session, day)
    source.body = "Thursday instead, please."
    reader.sessions = []
    assert not _relative_notice_matches(reader, student, notice, source, session, day)


def proposal(session_id):
    return Draft(
        body="I have booked the Thursday place for you.",
        rationale="A candidate was found.",
        questions=[],
        references=[],
        booking_session_id=session_id,
    )


def state(session_id, *, flow="makeup", tool="search_sessions"):
    return {
        "flow": flow,
        "context": {"flow": flow},
        "evidence": [
            {"tool": "verify_makeup_request", "result": {"verified": True}},
            {
                "tool": "validate_makeup_candidates",
                "result": {"valid_session_ids": [str(session_id)]},
            },
            {
                "tool": tool,
                "arguments": {},
                "result": {
                    "items": [
                        {
                            "id": str(session_id),
                            "class_name": "Thursday Level 2",
                            "location_name": "Studio A",
                            "starts_at": "2027-02-11T18:00:00+11:00",
                        }
                    ],
                    "references": ["session:" + str(session_id)],
                },
            },
        ],
        "warnings": [],
    }


def test_evidenced_makeup_proposal_retains_selected_session():
    session_id = uuid4()
    draft = proposal(session_id)
    verified = state(session_id)
    verified["context"]["student"] = {"name": "Alex Morgan"}
    verified["evidence"][-1]["result"]["items"][0]["class_name"] = (
        "Adult Ballet · Level 2 · Thursday"
    )
    result = _validate_booking_proposal(draft, verified)
    assert result.booking_session_id == session_id
    assert result.body == (
        "Hi Alex,\n\nThanks for letting me know. I've booked you into Adult Ballet Level 2 "
        "at Studio A on Thursday 11 February 2027 at 6 pm.\n\nSee you then!"
    )


@pytest.mark.parametrize("unsupported", ["different_id", "wrong_tool", "handoff", "reference_only"])
def test_unsupported_proposal_clears_action_and_replaces_unsupported_body(unsupported):
    session_id = uuid4()
    draft = proposal(session_id)
    original_body = draft.body
    evidence = state(session_id)
    if unsupported == "different_id":
        evidence = state(uuid4())
    elif unsupported == "wrong_tool":
        evidence = state(session_id, tool="get_enrolments")
    elif unsupported == "handoff":
        evidence = state(session_id, flow="teacher_handoff")
    else:
        evidence["evidence"][-1]["result"]["items"] = []
    result = _validate_booking_proposal(draft, evidence)
    assert result.booking_session_id is None
    assert result.body != original_body
    assert result.rationale != "A candidate was found."


def test_draft_without_proposal_remains_ordinary_review():
    draft = Draft(
        body="Could you confirm the date?", rationale="Need a date.", questions=[], references=[]
    )
    result = _validate_booking_proposal(draft, {"flow": "teacher_handoff", "evidence": []})
    assert result == draft
    assert result.booking_session_id is None


def test_booking_proposal_requires_uuid_and_review_cannot_replace_the_proposal():
    with pytest.raises(ValidationError):
        proposal("not-a-session-id")
    with pytest.raises(ValidationError):
        Review(action="approve", expected_revision=1, booking_session_id=uuid4())


def test_corrupt_candidate_evidence_cannot_authorize_a_proposal():
    session_id = uuid4()
    evidence = state(session_id)
    evidence["evidence"][1]["result"]["valid_session_ids"] = ["invalid"]
    evidence["evidence"][-1]["result"]["items"] = [{"id": "invalid"}]
    assert _validate_booking_proposal(proposal(session_id), evidence).booking_session_id is None


@pytest.mark.parametrize("intents", [["makeup"], ["makeup", "absence"]])
def test_missing_dates_do_not_bypass_makeup_verification(intents):
    routing = Routing(
        intents=intents,
        action="makeup_booking",
        request_summary="Could I do a makeup?",
        needs_clarification=True,
        reason="Missing class dates",
    )
    assert select_flow(routing) == "makeup"
