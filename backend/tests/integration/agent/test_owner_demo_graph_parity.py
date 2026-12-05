"""Run both persistence adapters through the same graph with matching fixture records."""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.orm import Session

from studio_copilot.administration.service import AdministrationError
from studio_copilot.agent import makeup, session_actions
from studio_copilot.agent.contracts import (
    EnquiryInterpretation,
    MakeupInterpretation,
    Routing,
    TrialInterpretation,
)
from studio_copilot.agent.makeup import evidence_result, validated_candidate_ids
from studio_copilot.agent.workflow.graph import Workflow
from studio_copilot.agent.workflow.queries import WorkspaceReads
from studio_copilot.bookings import service as bookings
from studio_copilot.persistence.models import AgentRun
from studio_copilot.public_demo.records import CASES, POLICY, FictionalRecords, example_records
from studio_copilot.public_demo.service import DemoStore, PublicDemo
from tests.integration.agent.helpers import FakeModel
from tests.integration.agent.test_shared_demo_makeup import _materialize

pytestmark = pytest.mark.integration


class ScriptedModel(FakeModel):
    def __init__(self, flow):
        super().__init__()
        self.flow = flow

    def route(self, context):
        action, intents = {
            "enquiry": ("information_only", ["general_enquiry"]),
            "makeup": ("makeup_booking", ["makeup", "absence"]),
            "absence_notice": ("absence_notice", ["absence"]),
            "trial_booking": ("trial_booking", ["new_student_enquiry"]),
        }[self.flow]
        return Routing(
            action=action,
            intents=intents,
            request_summary="A scripted request.",
            needs_clarification=False,
            reason="Controlled parity case.",
        )

    def interpret_makeup(self, context):
        if self.flow == "makeup":
            return super().interpret_makeup(context)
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
            request_summary="Book the trial.",
            class_name="Level 1",
            local_date="2027-02-13",
            local_time="16:00",
            location_name="Brunswick",
            request_quote=context["source"]["body"],
            accepts_offer=False,
            missing_details=[],
            enduring_preferences=[],
        )

    def interpret_enquiry(self, context):
        return EnquiryInterpretation(
            request_summary="A scripted request.",
            questions=[],
            requested_actions=[],
            missing_details=[],
            enduring_preferences=[],
        )


@pytest.mark.parametrize("flow", ["enquiry", "makeup", "absence_notice", "trial_booking"])
def test_complete_owner_and_demo_graphs_share_routing_review_and_draft(
    flow, db_engine, tmp_path, monkeypatch
):
    data = deepcopy(example_records())
    scenario = {
        "enquiry": "document",
        "makeup": "booking",
        "absence_notice": "booking",
        "trial_booking": "riley",
    }[flow]
    original = next(row for row in data["messages"] if row["id"] == CASES[scenario])
    source_id = str(uuid4())
    body = {
        "enquiry": "Hello, can you help me?",
        "makeup": "Saturday 2027-02-13 at 6 pm instead, please.",
        "absence_notice": "I can't come this Thursday.",
        "trial_booking": (
            "Please book me into the Level 1 trial on Saturday 13 February at 4 pm in Brunswick."
        ),
    }[flow]
    source = {
        **original,
        "id": source_id,
        "body": body,
        "created_at": "2027-02-10T13:00:00Z",
        "updated_at": "2027-02-10T13:00:00Z",
        "occurred_at": "2027-02-11T00:00:00+11:00",
        "review_managed": False,
    }
    data["messages"].append(source)
    if flow == "trial_booking":
        group = next(
            row for row in data["classes"] if row["name"] == "Adult Ballet · Level 1 · Saturday"
        )
        group["prerequisites"] = ""
    records = FictionalRecords(data)
    monkeypatch.setitem(CASES, scenario, source_id)
    monkeypatch.setattr(WorkspaceReads, "documents", lambda self, state: None)
    monkeypatch.setattr(FictionalRecords, "documents", lambda self, state: None)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return records.now.astimezone(tz or UTC)

    for module in (makeup, session_actions, bookings):
        monkeypatch.setattr(module, "datetime", FrozenDatetime)
    with Session(db_engine) as db, db.begin():
        _materialize(db, data)
        owner_run = AgentRun(
            conversation_id=UUID(source["conversation_id"]),
            source_message_id=UUID(source_id),
            status="running",
            interpretation={},
            policy_snapshot=POLICY,
        )
        db.add(owner_run)
        db.flush()
        owner_id = str(owner_run.id)

    owner_model, demo_model = ScriptedModel(flow), ScriptedModel(flow)
    owner_saver = InMemorySaver()
    owner_graph = Workflow(db_engine, owner_model).compile(checkpointer=owner_saver)
    owner_config = {"configurable": {"thread_id": owner_id}, "recursion_limit": 30}
    owner_graph.invoke({"run_id": owner_id}, owner_config)
    owner_snapshot = owner_graph.get_state(owner_config)

    demo = PublicDemo(tmp_path / "demo.db", factory=lambda: demo_model, records=records)
    request_id = str(uuid4())
    token = demo.create(scenario, request_id)["token"]
    demo.execute(token, "evidence")
    demo_draft = demo.execute(token, "draft")
    with demo.db() as db:
        row = db.execute("SELECT * FROM graph_runs WHERE request_id = ?", (request_id,)).fetchone()
    with demo.checkpoints() as saver:
        demo_graph = Workflow(
            None, demo_model, store=DemoStore(demo, row), records=records
        ).compile(saver)
        demo_snapshot = demo_graph.get_state({"configurable": {"thread_id": request_id}})
    owner_state, demo_state = owner_snapshot.values, demo_snapshot.values
    assert owner_state["flow"] == demo_state["flow"] == flow
    assert owner_state["routing"] == demo_state["routing"]
    assert [item["tool"] for item in owner_state["evidence"]] == [
        item["tool"] for item in demo_state["evidence"]
    ]
    assert owner_state["draft"]["body"] == demo_state["draft"]["body"] == demo_draft["body"]
    assert bool(owner_state["draft"].get("action_proposal")) == bool(
        demo_draft.get("action_proposal")
    )
    if flow in {"absence_notice", "trial_booking"}:
        owner_check = evidence_result(owner_state["evidence"], "verify_session_action")
        demo_check = evidence_result(demo_state["evidence"], "verify_session_action")
        for key in ("kind", "issue", "needs_placement", "releases_seat", "already_recorded"):
            assert owner_check.get(key) == demo_check.get(key)
        assert owner_check["session"]["id"] == demo_check["session"]["id"]
    if flow == "makeup":
        assert validated_candidate_ids(owner_state["evidence"]) == validated_candidate_ids(
            demo_state["evidence"]
        )
    assert any(task.interrupts for task in owner_snapshot.tasks)
    assert any(task.interrupts for task in demo_snapshot.tasks)
    assert owner_state.get("response_id") is None
    with demo.db() as db:
        assert (
            db.execute(
                "SELECT approval FROM graph_runs WHERE request_id = ?", (request_id,)
            ).fetchone()[0]
            is None
        )

    decision = Command(
        resume={
            "action": "approve",
            "expected_revision": owner_state["attempt"],
            "body": owner_state["draft"]["body"],
        }
    )
    if flow == "enquiry":
        # The scripted enquiry leaves a question for staff; neither adapter may approve it.
        with pytest.raises(AdministrationError) as owner_error:
            owner_graph.invoke(decision, owner_config)
        with pytest.raises(HTTPException) as demo_error:
            demo.execute(token, "approve", revision=demo_draft["revision"], body=demo_draft["body"])
        assert str(owner_error.value) == demo_error.value.detail
        return

    owner_graph.invoke(
        decision,
        owner_config,
    )
    approved = demo.execute(
        token, "approve", revision=demo_draft["revision"], body=demo_draft["body"]
    )
    assert owner_graph.get_state(owner_config).values["decision"]["action"] == "approve"
    assert approved["status"] == "approved_mock"
    assert approved["body"] == owner_state["draft"]["body"]
