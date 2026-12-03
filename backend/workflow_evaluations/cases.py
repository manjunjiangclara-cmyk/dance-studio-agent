"""Validated, editable email scenarios and their measurable expectations."""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from studio_copilot.agent.contracts import Intent

DATASET = Path(__file__).with_name("scenarios.json")


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    flow: (
        Literal["makeup", "enquiry", "teacher_handoff", "absence_notice", "trial_booking"] | None
    ) = None
    intents: list[Intent] = Field(default_factory=list)
    fields: dict[
        Literal["absence_date", "preferred_date", "preferred_weekday", "preferred_class_name"],
        str | None,
    ] = {}
    missing_details: bool | None = None
    proposal: Literal["thursday", "saturday", "none"] = "none"
    action_proposal: Literal["absence_notice", "trial_booking"] | None = None
    releases_seat: bool | None = None
    required_tools: list[
        Literal[
            "get_timetable",
            "get_enrolments",
            "search_sessions",
            "get_locations",
            "check_absence_notice",
        ]
    ] = []
    notice_before_start: bool | None = None
    forbidden_text: list[str] = []
    contradictory_text: list[str] = []
    required_any_text: list[str] = []
    forbid_specific_amounts: bool = False
    absence_verified: bool | None = None
    original_absence_notice: bool = False
    existing_makeup: Literal["thursday", "saturday"] | None = None
    attendance_status: Literal["attended", "absent", "unknown"] | None = None
    option_contains: list[Literal["thursday", "saturday"]] = []
    option_excludes: list[Literal["thursday", "saturday"]] = []
    verification_before_search: bool = False
    excluded_candidates: dict[
        Literal["thursday", "saturday"],
        Literal[
            "full",
            "already_in_session",
            "original_session",
            "past",
            "above_attended_level",
            "unknown_level",
            "overlapping_session",
            "requested_class_mismatch",
            "requested_time_mismatch",
        ],
    ] = {}


class StudentSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    highest_level: str = "Level 2"


class EnrolmentSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_key: Literal["monday_level_2", "thursday_level_2", "saturday_level_2"]
    status: Literal["active"] = "active"


class ConflictingBooking(BaseModel):
    model_config = ConfigDict(extra="forbid")

    class_name: str = Field(min_length=1, max_length=200)
    start_offset_minutes: int = Field(ge=-180, le=180)
    duration_minutes: int = Field(gt=0, le=240)


class ScenarioSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")

    student: StudentSetup
    enrolments: list[EnrolmentSetup]
    level_order: list[str] = ["Level 1", "Level 2", "Level 3"]
    attended_level: str | None = "Level 2"
    absence_attendance: Literal["attended", "absent", "unknown"] = "unknown"
    thursday_level: str = "Level 2"
    saturday_level: str = "Level 2"
    conflicting_booking: ConflictingBooking | None = None
    session_rosters: dict[
        Literal["absence", "thursday", "saturday"], list[Literal["student", "other_student"]]
    ]


class EmailStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1)
    expect: Expectation
    received_before_absence: bool = False
    thread: str = Field(default="main", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    approve_after: bool = False
    thread_context_status: Literal["summarized", "needs_confirmation"] | None = None
    recovered_history: list[int] = Field(default_factory=list)


class HistoricalMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["student_email", "teacher_response"]
    body: str = Field(min_length=1)
    repeat: int = Field(default=1, ge=1, le=2000)


class ChecklistAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_contains: str = Field(min_length=1, max_length=200)
    answer: str = Field(min_length=1, max_length=4000)
    required_terms: list[str] = Field(min_length=1)
    forbidden_terms: list[str] = Field(default_factory=list)


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z][a-z0-9_]+$")
    description: str
    sender: Literal["known", "new"] = "known"
    fixture: Literal[
        "normal", "no_sessions", "no_enrolments", "late_notice", "full", "past_absence"
    ] = "normal"
    setup: ScenarioSetup
    history: list[HistoricalMessage] = Field(default_factory=list)
    emails: list[EmailStep] = Field(min_length=1, max_length=5)
    review: Literal[
        "none",
        "approve",
        "approve_twice",
        "reject",
        "revise",
        "answer_checklist",
        "restart_approve",
        "capacity_conflict",
    ] = "none"
    review_body: str | None = Field(default=None, min_length=1)
    feedback: str = "Please ask which location I prefer before proposing a booking."
    rubric: list[str] = Field(min_length=1)
    checklist_answer: ChecklistAnswer | None = None

    @model_validator(mode="after")
    def validate_checklist_review(self):
        if (self.review == "answer_checklist") != (self.checklist_answer is not None):
            raise ValueError("answer_checklist requires checklist_answer, and vice versa")
        if self.emails[-1].approve_after:
            raise ValueError("Use the scenario review for the final email")
        if self.history and self.sender != "known":
            raise ValueError("Seeded thread history requires a known sender")
        for step in self.emails:
            if step.recovered_history and (
                step.thread != "main"
                or step.thread_context_status is None
                or any(
                    not 1 <= position <= len(self.history) for position in step.recovered_history
                )
            ):
                raise ValueError("Recovered history must reference 1-based main thread messages")
        return self


def load_scenarios(path: Path = DATASET) -> list[Scenario]:
    scenarios = [Scenario.model_validate(item) for item in json.loads(path.read_text())]
    if not scenarios or len({item.id for item in scenarios}) != len(scenarios):
        raise ValueError("The dataset must contain scenarios with unique IDs.")
    return scenarios
