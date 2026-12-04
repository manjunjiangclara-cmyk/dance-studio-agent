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


@pytest.mark.parametrize("reply", ["Second option.", "Option 2."])
def test_ordinal_only_followup_recovers_earlier_offer(reply):
    messages = [
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("filler", "Filler " * 6500),
        message("source", reply),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["status"] == "summarized"
    assert context["thread_context"]["option_source_message_id"] == "offer"


@pytest.mark.parametrize(
    "reply",
    [
        "Option 1: Thursday at 6 pm. Option 1: Saturday at 4 pm.",
        "1) Bring shoes. 2) Read the studio policy. Available Thursday at 6 pm.",
        "You will miss Monday. Thursday at 6 pm is available.",
    ],
)
def test_multiple_markers_or_days_do_not_establish_a_second_option(reply):
    messages = [
        message("offer", reply, "teacher_response"),
        message("source", "Option 2."),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["warning"] == thread_context.CONTEXT_WARNING


def test_original_notice_for_earlier_offer_survives_newer_absences():
    messages = [
        message("original", "I will miss my Monday class on 2026-11-23."),
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("next-week", "I will miss my Monday class on 2026-11-30."),
        message("unrelated", "I'll miss your recital; good luck! " + "Filler " * 6500),
        message("source", "I prefer the second option from your first email."),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["recovered_message_ids"] == [
        "offer",
        "original",
        "next-week",
    ]


def test_first_email_without_options_does_not_redirect_to_later_offer():
    messages = [
        message("welcome", "Thanks for getting in touch.", "teacher_response"),
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("source", "Could I book the second option from your first email?"),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["warning"] == thread_context.CONTEXT_WARNING


def test_information_request_about_an_option_does_not_pause_drafting():
    messages = [
        message("source", "Could you please explain the second option for tuition payments?")
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["status"] == "complete"


def test_recent_original_takes_priority_over_unused_excerpt_budget():
    messages = [
        message("older", "word " * 400),
        message("recent", "word " * 700),
        message("source", "word " * 5000),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["source_message_ids"] == ["recent", "source"]
    assert context["thread_context"]["summary_source_message_ids"] == ["older"]


def test_packed_bodies_fit_the_pinned_tokenizer_budget(monkeypatch):
    tokenizer = thread_context.Tokenizer()
    monkeypatch.setattr(thread_context, "_tokenizer", lambda *_: tokenizer)
    messages = [
        message("older", "學期課程和排班。" * 1500),
        message("recent", "Thursday at 6 pm is available.", "teacher_response"),
        message("latest", "Thanks, is that at the city studio?"),
    ]
    context = thread_context.prepare_thread_context(messages, "latest")
    bodies = [
        *(item["body"] for item in context["history"]),
        *(item["body"] for item in context["approved_replies"]),
        *(item["excerpt"] for item in context["thread_summary"]),
    ]
    assert context["thread_context"]["status"] == "summarized"
    assert context["thread_context"]["source_message_ids"] == ["recent", "latest"]
    assert sum(tokenizer.count(body) for body in bodies) <= thread_context.BODY_BUDGET


@pytest.mark.parametrize("reply", ["Thanks, option 2.", "Option 2 from your first email."])
def test_brief_ordinal_with_greeting_or_reference_recovers_the_offer(reply):
    messages = [
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("filler", "Filler " * 6500),
        message("source", reply),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["option_source_message_id"] == "offer"


def test_several_ordinals_in_the_same_request_require_confirmation():
    messages = [
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("source", "Can I book the first or second option?"),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["warning"] == thread_context.CONTEXT_WARNING


def test_quote_only_reply_does_not_restore_duplicate_body():
    messages = [
        message("offer", "Thursday at 6 pm is available.", "teacher_response"),
        message("source", "> Thursday at 6 pm is available.\nSent from my iPhone"),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["source"]["body"] == ""
    assert context["thread_context"]["warning"] == thread_context.EMPTY_WARNING


@pytest.mark.parametrize(
    "body",
    [
        "I want to book a trial class for the first time. What should I bring?",
        "I'd like to book a trial for the first time, please.",
    ],
)
def test_first_time_trial_is_not_an_ordinal_offer_reply(body):
    context = thread_context.prepare_thread_context([message("source", body)], "source")
    assert context["thread_context"]["status"] == "complete"


def test_second_time_slot_still_recovers_the_offer():
    messages = [
        message("offer", "1) Thursday at 6 pm. 2) Saturday at 4 pm.", "teacher_response"),
        message("source", "I can do the second time slot."),
    ]
    context = thread_context.prepare_thread_context(messages, "source")
    assert context["thread_context"]["option_source_message_id"] == "offer"
