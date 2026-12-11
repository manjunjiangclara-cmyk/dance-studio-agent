"""Exercise the owner action nodes against isolated public records and ledger."""

from copy import deepcopy
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException

from studio_copilot.agent.contracts import MakeupInterpretation, Routing, TrialInterpretation
from studio_copilot.public_demo.records import FictionalRecords
from studio_copilot.public_demo.service import PublicDemo
from tests.integration.agent.helpers import FakeModel


class ActionModel(FakeModel):
    def route(self, context):
        self.routing_contexts.append(context)
        return Routing(
            intents=["absence"] if self.kind == "absence_notice" else ["new_student_enquiry"],
            action=self.kind,
            request_summary="Review the requested class action.",
            needs_clarification=False,
            reason="A clear action request.",
        )

    def interpret_makeup(self, context):
        return MakeupInterpretation(
            request_summary="Absence on Thursday.",
            absence_date="2027-02-11",
            preferred_date=None,
            preferred_weekday=None,
            location_preference=None,
            absence_message_id=context["source"]["id"],
            missing_details=[],
            enduring_preferences=[],
        )

    def interpret_trial(self, context):
        return TrialInterpretation(
            request_summary="Book a trial.",
            class_name="Level 1",
            local_date="2027-02-13",
            local_time="16:00",
            location_name="Brunswick",
            request_quote=context["source"]["body"],
            accepts_offer=False,
            missing_details=[],
            enduring_preferences=[],
        )


def test_absence_approval_is_reviewed_and_persisted_for_followup(tmp_path):
    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    original = deepcopy(records.data)
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(x["id"] for x in records.students.values() if x["display_name"] == "Alex Morgan")
    run = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")
    assert "automatic_approval" not in ledger.execute(run["token"], "evidence")
    draft = ledger.execute(run["token"], "draft")
    assert draft["action_proposal"]["kind"] == "absence_notice"
    assert draft["action_proposal"]["releases_seat"]
    with pytest.raises(HTTPException):
        ledger.execute(run["token"], "approve", revision=draft["revision"], body="Changed")
    approved = ledger.execute(run["token"], "approve", revision=draft["revision"])
    assert approved["action"]["releases_seat"]
    assert ledger.execute(run["token"], "approve", revision=draft["revision"]) == approved
    # A previously confirmed booking must disappear from later context when its seat is released.
    import json

    with ledger.db() as db:
        row = db.execute("SELECT request_id, context FROM walkthrough_inputs").fetchone()
        previous = json.loads(row["context"])
        previous["confirmed_bookings"] = [{"session_id": draft["action_proposal"]["session"]["id"]}]
        db.execute(
            "UPDATE walkthrough_inputs SET context = ? WHERE request_id = ?",
            (json.dumps(previous), row["request_id"]),
        )
    followup = ledger.create_walkthrough(
        str(uuid4()), student, "Could I make it up on Saturday?", run["token"]
    )
    with ledger.db() as db:
        import json

        context = json.loads(
            db.execute(
                "SELECT context FROM walkthrough_inputs WHERE request_id = "
                "(SELECT request_id FROM graph_runs WHERE token = ?)",
                (followup["token"],),
            ).fetchone()[0]
        )
    assert context["confirmed_bookings"] == []
    memory = context["student"]["context"]["_agent_memory"]
    assert memory["requests"][context["conversation_id"]]["kind"] == "teacher_reviewed"
    assert context["approved_replies"][-1]["id"] in memory["approved_responses"]
    assert "Teacher response approved" in context["student"]["ai_summary"]
    session = records.for_context(context).session(draft["action_proposal"]["session"]["id"])
    assert student not in {str(item) for item in session.students}
    assert records.data == original

    model.kind = "makeup_booking"
    model.route = lambda context: Routing(
        intents=["makeup", "absence"],
        action="makeup_booking",
        request_summary="Make up the missed class.",
        needs_clarification=False,
        reason="A makeup request.",
    )
    model.interpret_makeup = lambda context: MakeupInterpretation(
        request_summary="Makeup on Saturday.",
        absence_date="2027-02-11",
        preferred_date="2027-02-13",
        preferred_weekday="Saturday",
        location_preference=None,
        absence_message_id=None,
        missing_details=[],
        enduring_preferences=[],
    )
    ledger.execute(followup["token"], "evidence")
    with ledger.db() as db:
        from studio_copilot.agent.makeup import evidence_result

        evidence = json.loads(
            db.execute(
                "SELECT evidence FROM graph_runs WHERE token = ?", (followup["token"],)
            ).fetchone()[0]
        )
    verified = evidence_result(evidence, "verify_makeup_request")
    assert verified["verified"]
    assert verified["registered_notice"]
    assert verified["released_roster_seat"]


def test_trial_requires_visitor_approval_and_does_not_modify_fixtures(tmp_path):
    model = ActionModel()
    model.kind = "trial_booking"
    records = FictionalRecords()
    original = deepcopy(records.data)
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    text = "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
    run = ledger.create_walkthrough(str(uuid4()), "new", text)
    assert "automatic_approval" not in ledger.execute(run["token"], "evidence")
    draft = ledger.execute(run["token"], "draft")
    assert draft["action_proposal"] is None
    assert "Trial placement confirmed:" in draft["revision_guidance"]
    draft = ledger.execute(
        run["token"],
        "revise",
        revision=draft["revision"],
        feedback="Trial placement confirmed: Adult Ballet · Level 1 · Saturday",
    )
    assert draft["action_proposal"]["kind"] == "trial_booking"
    with ledger.db() as db:
        assert db.execute("SELECT approval FROM graph_runs").fetchone()[0] is None
    approval = ledger.execute(run["token"], "approve", revision=draft["revision"])
    assert approval["booking_kind"] == "trial"
    assert records.data == original
    followup = ledger.create_walkthrough(str(uuid4()), "new", text, run["token"])
    ledger.execute(followup["token"], "evidence")
    assert ledger.execute(followup["token"], "draft")["action_proposal"] is None
    assert "simulated_actions" not in model.routing_contexts[-1]
    assert "previous_trial_offer" not in model.routing_contexts[-1]
    assert "Teacher response approved" in model.routing_contexts[-1]["student"]["ai_summary"]


def test_trial_rechecks_capacity_before_approval(tmp_path):
    model = ActionModel()
    model.kind = "trial_booking"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    text = "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
    token = ledger.create_walkthrough(str(uuid4()), "new", text)["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    draft = ledger.execute(
        token,
        "revise",
        revision=draft["revision"],
        feedback="Trial placement confirmed: Adult Ballet · Level 1 · Saturday",
    )
    session_id = draft["action_proposal"]["session"]["id"]
    records.session_rows[session_id]["capacity"] = 0
    with pytest.raises(HTTPException) as stale:
        ledger.execute(token, "approve", revision=draft["revision"])
    assert stale.value.status_code == 409
    with ledger.db() as db:
        assert db.execute("SELECT approval FROM graph_runs").fetchone()[0] is None


def test_fictional_offer_acceptance_uses_the_shared_consent_checks():
    from studio_copilot.agent.session_actions import _details, _offer_text, _trial_candidate
    from studio_copilot.public_demo.records import FictionalMakeupReader

    records = FictionalRecords()
    session = next(
        records.session(row["id"])
        for row in records.session_rows.values()
        if row["starts_at"].startswith("2027-02-13T16:")
    )
    context = records.walkthrough_context("new", str(uuid4()), "Yes, please book it.")
    reply = _offer_text(session)
    earlier = datetime.fromisoformat(context["source"]["occurred_at"]) - timedelta(seconds=1)
    context["approved_replies"] = [
        {"kind": "teacher_response", "body": reply, "occurred_at": earlier.isoformat()}
    ]
    context["previous_trial_offer"] = {"body": reply, "session": _details(session)}
    reader = FictionalMakeupReader(records, context)
    source = reader.source(context["source"]["id"])
    parsed = {"request_quote": source.body, "accepts_offer": True}
    assert (
        _trial_candidate(
            reader, source, parsed, lambda src: records.previous_offer(context, src)
        ).id
        == session.id
    )
    context["approved_replies"][-1]["body"] = "Edited: " + reply
    assert (
        _trial_candidate(reader, source, parsed, lambda src: records.previous_offer(context, src))
        is None
    )


@pytest.mark.parametrize(
    "reply,expected",
    [
        (
            "There isn’t a Level 1 class listed next week (15–21 February). "
            "The next listed class is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            True,
        ),
        (
            "Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            True,
        ),
        (
            "Level 1 or Level 2 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is not Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class? The offer is withdrawn.",
            False,
        ),
        (
            "Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Carlton. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is suitable. The tap class meets Saturday 13 February at 4 pm "
            "in Brunswick. Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is fully booked. Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is fully booked. Level 1 is Saturday 13 February, 4–5 pm "
            "at Merri Ballet · Brunswick. Would you like me to book that class?",
            False,
        ),
        (
            "Tap Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is fully booked on Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is cancelled on Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is sold out on Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
            False,
        ),
        (
            "Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick; it is sold out. "
            "Would you like me to book that class?",
            False,
        ),
    ],
)
def test_unstructured_approved_offer_requires_a_unique_matching_session(reply, expected):
    from studio_copilot.agent.session_actions import _trial_candidate
    from studio_copilot.public_demo.records import FictionalMakeupReader

    records = FictionalRecords()
    context = records.walkthrough_context("new", str(uuid4()), "Yes please!")
    earlier = datetime.fromisoformat(context["source"]["occurred_at"]) - timedelta(seconds=1)
    context["approved_replies"] = [
        {"kind": "teacher_response", "body": reply, "occurred_at": earlier.isoformat()}
    ]
    reader = FictionalMakeupReader(records, context)
    source = reader.source(context["source"]["id"])
    parsed = {
        "request_quote": "Yes please!",
        "accepts_offer": True,
        "class_name": "Level 1",
        "local_date": "2027-02-13",
        "local_time": "16:00",
        "location_name": "Merri Ballet · Brunswick",
    }
    candidate = _trial_candidate(
        reader, source, parsed, lambda _: None, lambda _: records.previous_reply(context)
    )
    assert bool(candidate) is expected
    if candidate:
        assert candidate.regular_class.level == "Level 1"
        parsed["class_name"] = candidate.regular_class.name
        assert (
            _trial_candidate(
                reader, source, parsed, lambda _: None, lambda _: records.previous_reply(context)
            ).id
            == candidate.id
        )


def test_public_offer_cannot_skip_intervening_student_message():
    records = FictionalRecords()
    context = records.walkthrough_context("new", str(uuid4()), "Yes please!")
    current = datetime.fromisoformat(context["source"]["occurred_at"])
    context["_demo_raw_messages"] = [
        {
            "id": str(uuid4()),
            "kind": "teacher_response",
            "body": "Old offer",
            "occurred_at": (current - timedelta(minutes=2)).isoformat(),
        },
        {
            "id": str(uuid4()),
            "kind": "student_email",
            "body": "Do not book that class.",
            "occurred_at": (current - timedelta(minutes=1)).isoformat(),
        },
        context["source"],
    ]
    context["previous_trial_offer"] = {"body": "Old offer", "session": {}}
    assert records.previous_reply(context) is None
    assert records.previous_offer(context, None) is None


def test_inferred_class_name_cannot_disambiguate_a_level_only_offer():
    from studio_copilot.agent.session_actions import _trial_candidate
    from studio_copilot.public_demo.records import FictionalMakeupReader

    records = FictionalRecords()
    context = records.walkthrough_context("new", str(uuid4()), "Yes please!")
    earlier = datetime.fromisoformat(context["source"]["occurred_at"]) - timedelta(seconds=1)
    context["approved_replies"] = [
        {
            "kind": "teacher_response",
            "occurred_at": earlier.isoformat(),
            "body": "Level 1 is Saturday 13 February, 4–5 pm at Merri Ballet · Brunswick. "
            "Would you like me to book that class?",
        }
    ]
    reader = FictionalMakeupReader(records, context)
    source = reader.source(context["source"]["id"])
    target = next(
        records.session(row["id"])
        for row in records.session_rows.values()
        if row["starts_at"].startswith("2027-02-13T16:")
    )
    duplicate = deepcopy(target)
    duplicate.id = uuid4()
    duplicate.regular_class.name = "Youth Ballet · Level 1 · Saturday"
    original_tool, original_session = reader.tool, reader.session

    def tool(name, arguments):
        result = original_tool(name, arguments)
        result["items"].append({"id": str(duplicate.id)})
        return result

    reader.tool = tool
    reader.session = lambda key: duplicate if key == duplicate.id else original_session(key)
    parsed = {
        "request_quote": "Yes please!",
        "accepts_offer": True,
        "class_name": target.regular_class.name,
        "local_date": "2027-02-13",
        "local_time": "16:00",
        "location_name": "Merri Ballet · Brunswick",
    }
    assert (
        _trial_candidate(
            reader, source, parsed, lambda _: None, lambda _: records.previous_reply(context)
        )
        is None
    )


def test_notice_tool_scopes_evidence_and_matches_owner_policy_semantics():
    from studio_copilot.public_demo.records import FictionalMakeupReader

    records = FictionalRecords()
    student = next(x["id"] for x in records.students.values() if x["display_name"] == "Alex Morgan")
    context = records.walkthrough_context(student, str(uuid4()), "I cannot attend.")
    reader = FictionalMakeupReader(records, context)
    enrolled = {e["class_id"] for e in records.enrolments(student)}
    session = next(s for s in records.session_rows.values() if s["class_id"] in enrolled)
    args = {"session_id": session["id"], "absence_message_id": context["source"]["id"]}
    result = reader.tool("check_absence_notice", args)
    assert result["absence_message_id"] == context["source"]["id"]
    assert result["makeup_eligibility"] == "unknown"
    assert result["references"][0].startswith("policy:")
    missing = reader.tool("check_absence_notice", {**args, "absence_message_id": str(uuid4())})
    assert missing["notice_before_start"] is None
    assert missing["timing_unknown_reason"] == "Absence notification could not be established."
    context["policy"] = {**context["policy"], "absence_notice_before_start": False}
    assert reader.tool("check_absence_notice", args)["notice_before_start"] is None
    other = next(s for s in records.session_rows.values() if s["class_id"] not in enrolled)
    assert (
        "not enrolled"
        in reader.tool("check_absence_notice", {**args, "session_id": other["id"]})["error"]
    )


def test_public_api_reviews_trial_and_accepts_revision_feedback(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from studio_copilot.api import public_demo

    model = ActionModel()
    model.kind = "trial_booking"
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model)
    monkeypatch.setattr(public_demo, "service", lambda request: ledger)
    client = TestClient(public_demo.create_public_demo_app())
    created = client.post(
        "/api/public-demo/walkthrough/runs",
        json={
            "request_id": str(uuid4()),
            "student": "new",
            "email_body": (
                "Please book me into the Level 1 trial on Saturday 13 February "
                "at 4 pm in Brunswick."
            ),
        },
    )
    assert created.status_code == 200
    headers = {"Authorization": "Bearer " + created.json()["token"]}
    evidence = client.post("/api/public-demo/evidence", headers=headers, json={})
    assert evidence.status_code == 200 and "automatic_approval" not in evidence.json()
    draft = client.post("/api/public-demo/draft", headers=headers, json={}).json()
    revised = client.post(
        "/api/public-demo/revise",
        headers=headers,
        json={
            "revision": draft["revision"],
            "feedback": "Trial placement confirmed: Adult Ballet · Level 1 · Saturday",
        },
    )
    assert revised.status_code == 200
    assert revised.json()["action_proposal"]["kind"] == "trial_booking"
    stale = client.post(
        "/api/public-demo/approve", headers=headers, json={"revision": draft["revision"]}
    )
    assert stale.status_code == 409
    approved = client.post(
        "/api/public-demo/approve", headers=headers, json={"revision": revised.json()["revision"]}
    )
    assert approved.status_code == 200 and approved.json()["booking_simulated"]


def test_historical_absence_is_recorded_without_releasing_a_seat(tmp_path):
    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    records.now = records.session(
        next(
            row["id"]
            for row in records.session_rows.values()
            if row["starts_at"].startswith("2027-02-11T18:")
        )
    ).ends_at
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(x["id"] for x in records.students.values() if x["display_name"] == "Alex Morgan")
    token = ledger.create_walkthrough(str(uuid4()), student, "I missed my class on 2027-02-11.")[
        "token"
    ]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    assert draft["action_proposal"]["kind"] == "absence_notice"
    assert draft["action_proposal"]["releases_seat"] is False
    approval = ledger.execute(token, "approve", revision=draft["revision"])
    assert not approval["action"]["releases_seat"]


@pytest.mark.parametrize("problem", ["full", "conditional"])
def test_trial_never_proposes_an_ineligible_action(tmp_path, problem):
    model = ActionModel()
    model.kind = "trial_booking"
    records = FictionalRecords()
    target = next(
        row
        for row in records.session_rows.values()
        if row["starts_at"].startswith("2027-02-13T16:")
    )
    text = "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
    if problem == "full":
        target["capacity"] = len(target["students"])
    else:
        text = text[:-1] + " if it is free."
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    token = ledger.create_walkthrough(str(uuid4()), "new", text)["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    assert draft["action_proposal"] is None
    assert draft["booking_proposed"] is False
    with ledger.db() as db:
        assert db.execute("SELECT approval FROM graph_runs").fetchone()[0] is None


def test_demo_document_configuration_failure_uses_owner_failure_path(monkeypatch):
    from studio_copilot.documents import online
    from studio_copilot.public_demo import document_index

    def unavailable():
        raise RuntimeError("private configuration details")

    monkeypatch.setattr(document_index, "engine_from_env", unavailable)
    calls = []

    def gather(engine, state, *, config):
        calls.append((engine, state, config))
        return {
            "evidence": [{"tool": "document_answer", "result": {"status": "failed"}}],
            "warnings": [],
        }

    monkeypatch.setattr(online, "gather", gather)
    state = {
        "flow": "enquiry",
        "context": {"student": {}, "simulated_actions": [{"kind": "trial_booking"}]},
    }
    result = FictionalRecords().documents(state)
    assert result["evidence"][0]["result"]["status"] == "failed"
    assert calls[0][0] is None and calls[0][2] is False
    assert "simulated_actions" not in calls[0][1]["context"]


def test_approved_verified_offer_can_be_accepted_in_the_next_demo_turn(tmp_path):
    from studio_copilot.agent.contracts import Draft, EnquiryAnswer, EnquiryInterpretation, ToolTurn
    from tests.integration.agent.helpers import turn

    class OfferModel(ActionModel):
        def route(self, context):
            if context["source"]["body"].startswith("Yes"):
                self.kind = "trial_booking"
                return super().route(context)
            return Routing(
                intents=["new_student_enquiry"],
                action="information_only",
                request_summary="Ask about trial availability.",
                needs_clarification=False,
                reason="The student asks for availability.",
            )

        def interpret_enquiry(self, context):
            return EnquiryInterpretation(
                request_summary="Ask about trial availability.",
                questions=["Is the Saturday Level 1 trial available?"],
                requested_actions=[],
                missing_details=[],
                enduring_preferences=[],
            )

        def choose_tools(self, context, transcript):
            if transcript:
                return ToolTurn(calls=[], output=[])
            return turn(
                "search_sessions",
                {
                    "from_date": "2027-02-13",
                    "to_date": "2027-02-13",
                    "weekday": 5,
                    "level": "Level 1",
                    "location_id": None,
                },
            )

        def draft(self, context):
            ref = "session:c3ab8737-7f9b-4dc5-be10-42c1ddb8d95d"
            return Draft(
                body="The Saturday Level 1 trial has availability.",
                rationale="Session records.",
                questions=[],
                references=[ref],
                answers=[
                    EnquiryAnswer(
                        question="Is the Saturday Level 1 trial available?",
                        status="answered",
                        answer="The Saturday Level 1 trial has availability.",
                        references=[ref],
                    )
                ],
            )

        def interpret_trial(self, context):
            return TrialInterpretation(
                request_summary="Accept the offered trial.",
                class_name=None,
                local_date=None,
                local_time=None,
                location_name=None,
                request_quote=context["source"]["body"],
                accepts_offer=True,
                missing_details=[],
                enduring_preferences=[],
            )

    records = FictionalRecords()
    records.documents = lambda state: None
    model = OfferModel()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    token = ledger.create_walkthrough(
        str(uuid4()), "new", "Is the Saturday Level 1 trial available?"
    )["token"]
    ledger.execute(token, "evidence")
    offer = ledger.execute(token, "draft")
    assert "Would you like me to book a trial" in offer["body"]
    ledger.execute(token, "approve", revision=offer["revision"])
    next_token = ledger.create_walkthrough(str(uuid4()), "new", "Yes, please book it.", token)[
        "token"
    ]
    ledger.execute(next_token, "evidence")
    draft = ledger.execute(next_token, "draft")
    assert "Trial placement confirmed:" in draft["revision_guidance"]
    revised = ledger.execute(
        next_token,
        "revise",
        revision=draft["revision"],
        feedback="Trial placement confirmed: Adult Ballet · Level 1 · Saturday",
    )
    assert revised["action_proposal"]["kind"] == "trial_booking"
    assert (
        ledger.execute(next_token, "approve", revision=revised["revision"])["booking_kind"]
        == "trial"
    )


def test_approval_retry_completes_interrupted_memory_reconciliation(tmp_path):
    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(x["id"] for x in records.students.values() if x["display_name"] == "Alex Morgan")
    token = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    reconcile = model.reconcile
    calls = []

    def fail_once(context):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary reconciliation failure")
        return reconcile(context)

    model.reconcile = fail_once
    with pytest.raises(HTTPException) as failure:
        ledger.execute(token, "approve", revision=draft["revision"])
    assert failure.value.status_code == 502
    with pytest.raises(HTTPException) as pending:
        ledger.create_walkthrough(str(uuid4()), student, "Thanks.", token)
    assert pending.value.status_code == 409
    approval = ledger.execute(token, "approve", revision=draft["revision"])
    assert approval["action"]["kind"] == "absence_notice"
    assert len(calls) == 2
    followup = ledger.create_walkthrough(str(uuid4()), student, "Thanks.", token)
    with ledger.db() as db:
        import json

        context = json.loads(
            db.execute(
                "SELECT context FROM walkthrough_inputs WHERE request_id = "
                "(SELECT request_id FROM graph_runs WHERE token = ?)",
                (followup["token"],),
            ).fetchone()[0]
        )
    assert "Teacher response approved" in context["student"]["ai_summary"]


@pytest.mark.parametrize("action", ["trial_booking", "absence_notice"])
def test_action_approval_fails_if_session_starts_after_draft(tmp_path, action):
    from datetime import timedelta

    model = ActionModel()
    model.kind = action
    records = FictionalRecords()
    start = "2027-02-13T16:" if action == "trial_booking" else "2027-02-11T18:"
    target = next(
        records.session(row["id"])
        for row in records.session_rows.values()
        if row["starts_at"].startswith(start)
    )
    records.now = target.starts_at - timedelta(minutes=2)
    clock = [1_000.0]
    ledger = PublicDemo(
        tmp_path / "demo.db", factory=lambda: model, records=records, clock=lambda: clock[0]
    )
    if action == "trial_booking":
        student = "new"
        text = "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
    else:
        student = next(
            x["id"] for x in records.students.values() if x["display_name"] == "Alex Morgan"
        )
        text = "I can't come this Thursday."
    token = ledger.create_walkthrough(str(uuid4()), student, text)["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    if action == "trial_booking":
        draft = ledger.execute(
            token,
            "revise",
            revision=draft["revision"],
            feedback="Trial placement confirmed: Adult Ballet · Level 1 · Saturday",
        )
    assert draft["action_proposal"]["kind"] == action
    clock[0] += 180
    with pytest.raises(HTTPException) as stale:
        ledger.execute(token, "approve", revision=draft["revision"])
    assert stale.value.status_code == 409
    with ledger.db() as db:
        assert db.execute("SELECT approval FROM graph_runs").fetchone()[0] is None


def test_regeneration_uses_review_revision_and_is_retry_safe(tmp_path):
    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(
        row["id"] for row in records.students.values() if row["display_name"] == "Alex Morgan"
    )
    token = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    regenerated = ledger.execute(token, "revise", revision=draft["revision"], regenerate=True)
    assert regenerated["revision"] == draft["revision"] + 1
    assert regenerated["action_proposal"] == draft["action_proposal"]
    assert (
        ledger.execute(token, "revise", revision=draft["revision"], regenerate=True) == regenerated
    )
    with pytest.raises(HTTPException) as stale:
        ledger.execute(token, "approve", revision=draft["revision"])
    assert stale.value.status_code == 409


def test_closed_demo_review_saves_no_reply_and_allows_followup(tmp_path):
    import json

    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(
        row["id"] for row in records.students.values() if row["display_name"] == "Alex Morgan"
    )
    token = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    with pytest.raises(HTTPException):
        ledger.execute(token, "close", revision=draft["revision"] + 1)
    result = ledger.execute(token, "close", revision=draft["revision"])
    assert result == {"status": "closed", "revision": draft["revision"]}
    assert ledger.execute(token, "close", revision=draft["revision"]) == result
    with pytest.raises(HTTPException):
        ledger.execute(token, "approve", revision=draft["revision"])
    with ledger.db() as db:
        row = db.execute("SELECT approval, closed FROM graph_runs").fetchone()
        assert row["approval"] is None and row["closed"] == 1
    following = ledger.create_walkthrough(str(uuid4()), student, "Could I make it up?", token)
    with ledger.db() as db:
        saved = db.execute(
            "SELECT context FROM walkthrough_inputs WHERE request_id = "
            "(SELECT request_id FROM graph_runs WHERE token = ?)",
            (following["token"],),
        ).fetchone()[0]
    context = json.loads(saved)
    assert not context.get("simulated_actions")
    assert all(item["body"] != draft["body"] for item in context["approved_replies"])
    assert context["history"][-2]["body"] == "I can't come this Thursday."
    assert context["history"][-1]["body"] == "Could I make it up?"


def test_public_api_close_and_regenerate_preserve_review_contract(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from studio_copilot.api import public_demo

    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    monkeypatch.setattr(public_demo, "service", lambda request: ledger)
    client = TestClient(public_demo.create_public_demo_app())
    student = next(
        row["id"] for row in records.students.values() if row["display_name"] == "Alex Morgan"
    )
    created = client.post(
        "/api/public-demo/walkthrough/runs",
        json={
            "request_id": str(uuid4()),
            "student": student,
            "email_body": "I can't come this Thursday.",
        },
    )
    headers = {"Authorization": "Bearer " + created.json()["token"]}
    assert client.post("/api/public-demo/evidence", headers=headers, json={}).status_code == 200
    draft = client.post("/api/public-demo/draft", headers=headers, json={}).json()
    regenerated = client.post(
        "/api/public-demo/revise",
        headers=headers,
        json={
            "revision": draft["revision"],
            "regenerate": True,
        },
    )
    assert regenerated.status_code == 200
    assert regenerated.json()["revision"] == draft["revision"] + 1
    assert (
        client.post(
            "/api/public-demo/close", headers=headers, json={"revision": draft["revision"]}
        ).status_code
        == 409
    )
    closed = client.post(
        "/api/public-demo/close", headers=headers, json={"revision": regenerated.json()["revision"]}
    )
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    assert (
        client.post(
            "/api/public-demo/approve",
            headers=headers,
            json={"revision": regenerated.json()["revision"]},
        ).status_code
        == 409
    )


def test_close_cannot_discard_an_in_progress_approval(tmp_path, monkeypatch):
    from studio_copilot.public_demo.service import DemoStore

    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(
        row["id"] for row in records.students.values() if row["display_name"] == "Alex Morgan"
    )
    token = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    original = DemoStore.approve

    def interrupted(self, run_id, body):
        raise RuntimeError("interrupted before commit")

    monkeypatch.setattr(DemoStore, "approve", interrupted)
    with pytest.raises(HTTPException) as failed:
        ledger.execute(token, "approve", revision=draft["revision"])
    assert failed.value.status_code == 502
    with ledger.db() as db:
        row = db.execute("SELECT decision, approval, closed FROM graph_runs").fetchone()
        assert row["decision"] and row["approval"] is None and not row["closed"]
    with pytest.raises(HTTPException) as close:
        ledger.execute(token, "close", revision=draft["revision"])
    assert close.value.status_code == 409
    with pytest.raises(HTTPException) as followup:
        ledger.create_walkthrough(str(uuid4()), student, "Thanks.", token)
    assert followup.value.status_code == 409
    monkeypatch.setattr(DemoStore, "approve", original)
    assert ledger.execute(token, "approve", revision=draft["revision"])["status"] == "approved_mock"


def test_interrupted_revision_resumes_matching_decision_without_repeating_it(tmp_path):
    model = ActionModel()
    model.kind = "trial_booking"
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model)
    token = ledger.create_walkthrough(
        str(uuid4()),
        "new",
        "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick.",
    )["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    interpret = model.interpret_trial
    calls = []

    def fail_once(context):
        calls.append(True)
        if len(calls) == 1:
            raise RuntimeError("temporary revision failure")
        return interpret(context)

    model.interpret_trial = fail_once
    feedback = "Trial placement confirmed: Adult Ballet · Level 1 · Saturday"
    with pytest.raises(HTTPException) as failure:
        ledger.execute(token, "revise", revision=draft["revision"], feedback=feedback)
    assert failure.value.status_code == 502
    with pytest.raises(HTTPException) as changed:
        ledger.execute(token, "revise", revision=draft["revision"], feedback="Different feedback")
    assert changed.value.status_code == 409
    result = ledger.execute(token, "revise", revision=draft["revision"], feedback=feedback)
    assert result["revision"] == draft["revision"] + 1
    assert result["action_proposal"]["kind"] == "trial_booking"
    assert len(calls) == 2
    assert ledger.execute(token, "revise", revision=draft["revision"], feedback=feedback) == result


def test_trial_started_during_interpretation_is_not_proposed(tmp_path):
    from datetime import timedelta

    model = ActionModel()
    model.kind = "trial_booking"
    records = FictionalRecords()
    target = next(
        records.session(row["id"])
        for row in records.session_rows.values()
        if row["starts_at"].startswith("2027-02-13T16:")
    )
    records.now = target.starts_at - timedelta(minutes=1)
    clock = [1_000.0]
    interpret = model.interpret_trial

    def interpret_after_start(context):
        result = interpret(context)
        clock[0] += 120
        return result

    model.interpret_trial = interpret_after_start
    ledger = PublicDemo(
        tmp_path / "demo.db", factory=lambda: model, records=records, clock=lambda: clock[0]
    )
    token = ledger.create_walkthrough(
        str(uuid4()),
        "new",
        "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick.",
    )["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    assert draft["action_proposal"] is None
    assert "Only a future dated session" in draft["revision_guidance"]


def test_demo_uses_shared_thread_warning_for_quote_only_followup(tmp_path):
    from studio_copilot.agent.thread_context import EMPTY_WARNING

    model = ActionModel()
    model.kind = "absence_notice"
    records = FictionalRecords()
    ledger = PublicDemo(tmp_path / "demo.db", factory=lambda: model, records=records)
    student = next(
        row["id"] for row in records.students.values() if row["display_name"] == "Alex Morgan"
    )
    token = ledger.create_walkthrough(str(uuid4()), student, "I can't come this Thursday.")["token"]
    ledger.execute(token, "evidence")
    draft = ledger.execute(token, "draft")
    ledger.execute(token, "approve", revision=draft["revision"])
    calls = len(model.routing_contexts)
    followup = ledger.create_walkthrough(
        str(uuid4()), student, "> I can't come this Thursday.", token
    )
    ledger.execute(followup["token"], "evidence")
    next_draft = ledger.execute(followup["token"], "draft")
    assert "confirm" in next_draft["body"].lower()
    assert len(model.routing_contexts) == calls
    with ledger.db() as db:
        import json

        saved_draft = json.loads(
            db.execute(
                "SELECT draft FROM graph_runs WHERE token = ?", (followup["token"],)
            ).fetchone()[0]
        )
        assert saved_draft["thread_context"]["warning"] == EMPTY_WARNING
        interpretation = db.execute(
            "SELECT interpretation FROM graph_runs WHERE token = ?", (followup["token"],)
        ).fetchone()[0]
    assert '"flow": "teacher_handoff"' in interpretation
    ledger.execute(followup["token"], "approve", revision=next_draft["revision"])
    next_turn = ledger.create_walkthrough(
        str(uuid4()), student, "Could you clarify that?", followup["token"]
    )
    assert next_turn["token"]
