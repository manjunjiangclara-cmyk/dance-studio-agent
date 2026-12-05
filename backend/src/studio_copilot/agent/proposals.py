"""Booking proposals must point to an actual session retrieved as evidence."""

from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from studio_copilot.administration.service import conflict
from studio_copilot.agent.draft_voice import student_greeting


def session_description(class_name: str, location_name: str, start: datetime) -> str:
    if start.utcoffset() is None or not class_name or not location_name:
        raise ValueError("Incomplete session details")
    label, _, suffix = class_name.rpartition(" · ")
    if suffix.casefold() == start.strftime("%A").casefold() and label:
        class_name = label
    class_label = class_name.replace(" · ", " ")
    location_label = location_name.replace(" · ", ", ")
    date_label = f"{start:%A} {start.day} {start:%B %Y}"
    clock = start.strftime("%I:%M").lstrip("0").removesuffix(":00")
    meridiem = start.strftime("%p").lower()
    return f"{class_label} at {location_label} on {date_label} at {clock} {meridiem}"


def confirmation_body(
    class_name: str, location_name: str, start: datetime, student_name: str | None
) -> str:
    description = session_description(class_name, location_name, start)
    return (
        f"{student_greeting(student_name)}\n\n"
        f"Thanks for letting me know. I've booked you into {description}.\n\nSee you then!"
    )


def legacy_confirmation_body(class_name: str, location_name: str, start: datetime) -> str:
    """Match booking drafts that were already in the review queue before the copy change."""
    if start.utcoffset() is None or not class_name or not location_name:
        raise ValueError("Incomplete session details")
    return (
        f"Your makeup is confirmed for {class_name} on "
        f"{start.strftime('%A, %d %B %Y at %I:%M %p')} at {location_name}."
    )


def candidate_session_ids(evidence: list[dict]) -> set[UUID]:
    result = set()
    for item in evidence:
        if item.get("tool") != "search_sessions":
            continue
        for session in item.get("result", {}).get("items", []):
            try:
                result.add(UUID(str(session["id"])))
            except (KeyError, ValueError, TypeError):
                continue
    return result


def validate_booking_snapshot(target, location, student_name, body, evidence):
    """Verify the reviewed confirmation and session snapshot against current records."""
    local_start = target.starts_at.astimezone(ZoneInfo(location.timezone))
    session_details = target.regular_class.name, location.name, local_start
    if body not in (
        confirmation_body(*session_details, student_name),
        legacy_confirmation_body(*session_details),
    ):
        conflict("Session details changed. Request a new draft before booking.")
    snapshots = [
        item
        for entry in evidence
        if entry.get("tool") == "search_sessions"
        for item in entry.get("result", {}).get("items", [])
        if str(item.get("id")) == str(target.id)
    ]
    if not snapshots:
        return
    snapshot = snapshots[-1]
    for field in ("starts_at", "ends_at"):
        if field in snapshot and datetime.fromisoformat(snapshot[field]) != getattr(target, field):
            conflict("The session time changed. Request a new draft before booking.")
    if snapshot.get("class_id") and str(target.class_id) != str(snapshot["class_id"]):
        conflict("The session class changed. Request a new draft before booking.")
    for field, value in (("location_id", str(location.id)), ("location_name", location.name)):
        if field in snapshot and snapshot[field] != value:
            conflict("The session location changed. Request a new draft first.")
    for field, attribute in (
        ("class_name", "name"),
        ("level", "level"),
        ("prerequisites", "prerequisites"),
    ):
        if field in snapshot and snapshot[field] != getattr(target.regular_class, attribute):
            conflict("The class details changed. Request a new draft first.")


def confirmed_booking_snapshot(session, location):
    """Represent a confirmed roster entry in the shared conversation context."""
    return {
        "session_id": str(session.id),
        "class_name": session.regular_class.name,
        "starts_at": session.starts_at.astimezone(ZoneInfo(location.timezone)).isoformat(),
        "location_name": location.name,
        "status": "confirmed",
    }
