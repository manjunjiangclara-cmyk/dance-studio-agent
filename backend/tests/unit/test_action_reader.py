from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from studio_copilot.agent.session_actions import _trial_candidate


def test_prior_offer_adapter_requires_unconditional_acceptance():
    session = object()
    calls = []
    reader = SimpleNamespace()
    source = SimpleNamespace(id=uuid4(), body="Yes please", occurred_at=datetime.now(UTC))
    parsed = {"request_quote": "Yes please", "accepts_offer": True}

    def previous_offer(message):
        calls.append(message.id)
        return session

    assert _trial_candidate(reader, source, parsed, previous_offer) is session
    assert calls == [source.id]
    source.body = "Yes please, if it is free"
    assert _trial_candidate(reader, source, parsed, previous_offer) is None
    assert calls == [source.id]
