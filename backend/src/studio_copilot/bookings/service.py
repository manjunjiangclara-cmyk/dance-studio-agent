"""Add an approved student to the session inside the caller's transaction."""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.orm import Session

from studio_copilot.administration.service import conflict, require
from studio_copilot.agent.makeup import overlapping_session, revalidate_makeup
from studio_copilot.persistence.models import AgentRun, ClassSession, Conversation, StudioClass


def session_booking_issue(db, student_id, session, now):
    return session_booking_issue_for_records(
        student_id, session, now, lambda: overlapping_session(db, student_id, session)
    )


def session_booking_issue_for_records(student_id, session, now, overlaps):
    """Evaluate the same booking rules against a supplied records adapter."""
    if session.starts_at <= now:
        return "Only a future dated session can be booked."
    if student_id in session.students:
        return "The student is already in this session's student list."
    if len(session.students) >= session.capacity:
        return "The selected session has no remaining capacity."
    if overlaps():
        return "The student is already assigned to an overlapping session."
    return None


def add_session_member(db, student_id, session):
    """Run with the student, class and dated session already locked."""
    if issue := session_booking_issue(db, student_id, session, datetime.now(UTC)):
        conflict(issue)
    session.students.append(student_id)
    db.flush()


def create_booking(db: Session, run: AgentRun, session_id: UUID) -> ClassSession:
    revalidate_makeup(db, run, session_id)
    target = require(db, ClassSession, session_id)
    require(db, StudioClass, target.class_id, lock=True)
    target = require(db, ClassSession, session_id, lock=True)
    conversation = require(db, Conversation, run.conversation_id)
    add_session_member(db, conversation.student_id, target)
    return target
