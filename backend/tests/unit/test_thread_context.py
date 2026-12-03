import pytest

from studio_copilot.agent import thread_context


class WordTokenizer:
    def count(self, body):
        return len(body.split())

    def prefix(self, body, limit):
        return " ".join(body.split()[:limit])


@pytest.fixture(autouse=True)
def tokenizer(monkeypatch):
    monkeypatch.setattr(thread_context, "_tokenizer", lambda *_: WordTokenizer())


def message(message_id, body, kind="student_email"):
    data = {"id": message_id, "body": body, "kind": kind, "occurred_at": "2026-11-20T00:00:00Z"}
    if kind == "teacher_response":
        data["delivery"] = "unconfirmed"
    return data


def test_six_thousand_tokens_keeps_the_whole_thread():
    prior = message("older", "word " * 5999)
    source = message("source", "Thanks")
    context = thread_context.prepare_thread_context([prior, source], "source")
    assert context["thread_context"]["status"] == "complete"
    assert context["thread_context"]["source_message_ids"] == ["older", "source"]
    assert not context["thread_summary"]


def test_strips_only_known_quotes_and_device_footer_from_model_input():
    prior = message("older", "Thursday at 6 pm is available.")
    source = message(
        "source",
        "Saturday instead, please.\n\nOn Friday the studio wrote:\n"
        "> Thursday at 6 pm is available.\n> A message we never stored.\nSent from my iPhone",
    )
    context = thread_context.prepare_thread_context([prior, source], "source")
    assert "Thursday at 6 pm" not in context["source"]["body"]
    assert "A message we never stored." in context["source"]["body"]
    assert "Sent from my iPhone" not in context["source"]["body"]
    assert "Thursday at 6 pm" in source["body"]


def test_long_thread_recovers_an_earlier_offer_and_absence_original():
    messages = [
        message("notice", "I will miss class on Monday."),
        message("first-offer", "1. Thursday at 6 pm\n2. Saturday at 4 pm", "teacher_response"),
        message("unrelated", "Filler " * 6500),
        message("later-offer", "1. Tuesday at 8 pm\n2. Friday at 2 pm", "teacher_response"),
        message("latest", "I can do the second option from your first email, please."),
    ]
    context = thread_context.prepare_thread_context(messages, "latest")
    assert context["thread_context"] == {
        "status": "summarized",
        "source_message_ids": ["notice", "first-offer", "later-offer", "latest"],
        "summary_source_message_ids": ["unrelated"],
        "recovered_message_ids": ["first-offer", "notice"],
        "option_source_message_id": "first-offer",
    }
    assert context["approved_replies"][0]["body"] == messages[1]["body"]
    assert context["approved_replies"][0]["delivery"] == "unconfirmed"
    assert context["thread_summary"][0]["message_id"] == "unrelated"


def test_unknown_second_option_requires_confirmation():
    messages = [
        message("offer", "You will miss Monday.\n1. Thursday at 6 pm", "teacher_response"),
        message("filler", "Filler " * 6500),
        message("source", "I can do the second option from your first email, please."),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["status"] == "needs_confirmation"
    assert context["thread_context"]["warning"] == thread_context.CONTEXT_WARNING
    assert context["thread_context"]["recovered_message_ids"] == []


def test_oversized_latest_message_is_bounded_and_marked_for_confirmation():
    source = message("source", "word " * 6001)
    context = thread_context.prepare_thread_context([source], "source")
    assert context["thread_context"]["status"] == "needs_confirmation"
    assert context["thread_context"]["warning"] == thread_context.OVERSIZED_WARNING
    assert len(context["source"]["body"].split()) == 6000
    assert len(source["body"].split()) == 6001


def test_first_offer_missing_second_option_does_not_move_to_a_later_offer():
    messages = [
        message("first", "Thursday 2026-12-10 at 6 pm is available.", "teacher_response"),
        message("next", "1. Tuesday at 8 pm\n2. Friday at 2 pm", "teacher_response"),
        message("source", "I can do the second option from your first email, please."),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["warning"] == thread_context.CONTEXT_WARNING
