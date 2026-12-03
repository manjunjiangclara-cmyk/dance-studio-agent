# Agent setup and API walkthrough

## Setup

From `backend/`:

```sh
uv sync --frozen
uv run --env-file .env.example alembic upgrade head
uv run --env-file .env.example python -m studio_copilot.agent.persistence.checkpoints
```

The second command creates application tables; the third provisions LangGraph's own checkpoint tables and indexes. Run checkpoint setup before accepting agent requests. Alembic schema comparison excludes those framework-managed tables.

Copy `.env.example` to the ignored `.env` and set `OPENAI_API_KEY` and `OPENAI_MODEL` there, or export them in your shell. Choose a Responses API model that supports function calling and structured outputs in your account. No default model is assumed and no real key belongs in the repository. Optional `STUDIO_POLICY_PATH` overrides `policies/studio.yaml`; commands assume the working directory is `backend/`.

```sh
uv run --env-file .env python -m studio_copilot.demo
uv run --env-file .env uvicorn studio_copilot.api.app:app --host 127.0.0.1 --port 8000
```

The ordinary staff API and agent-result GET work without OpenAI credentials. Agent processing returns 503 if model/key configuration is missing. Calls to the real OpenAI API incur usage charges. There is no fake-model production mode; tests explicitly inject their fake adapter.

## Single email entrance

Use authenticated `POST /api/v1/incoming-emails` to submit an email and generate a draft in one request:

```json
{
  "from": "new.enquirer@example.com",
  "thread_id": "example:ballet-enquiry-1",
  "subject": "First ballet class",
  "body": "I have never done ballet. Which class would suit me?"
}
```

A known sender is matched case-insensitively. Reuse the same optional `thread_id` for every reply in an email thread. The ID is unique across senders in this application. Use a source prefix if IDs come from multiple systems. A matching ID owned by a different sender returns 409. The optional `subject` labels the conversation. With no thread ID, intake reuses the sender's latest unthreaded conversation or creates one. Existing conversations keep their unthreaded status.

An unknown sender gets a minimal profile named `New enquirer`, with unknown level and no enrolments. Staff can update the profile through the existing student APIs. The model receives the full student email history for the conversation and a separate list of teacher-approved replies with unconfirmed delivery. A thread that exceeds the model's context limit is flagged for manual review.

The server sets receipt time and returns the existing agent-run response synchronously: inspect `status`, `draft_details.body`, `interpretation`, `evidence` and `error`. The response includes the app-generated IDs needed for review or recovery. A successful draft is `awaiting_review`; a processing failure returns a retained `failed` run that can be retried through `/agent-runs/{id}/retry` without inserting another email. Approval still requires an explicit review request.

Missing model configuration or invalid policy returns 503 before intake writes. A busy student returns 409 without saving the submission. Validation requires a valid `from` address and nonblank `body`. If supplied, `thread_id` and `subject` must be nonblank and at most 255 and 500 characters respectively. Each POST represents a new received email; repeated bodies are not deduplicated.

Existing future-dated conversation emails also produce 409 without saving the submission, preserving the latest-email rule. Use a fresh fictional address or a student without future-dated history for current-time intake testing. The intake endpoint does not connect an inbox, enrol students, reserve places or send responses. A later teacher approval can book an explicitly proposed eligible session.

## Endpoints

Routes have prefix `/api/v1` and require the admin bearer token, or an authorized owner session for permitted actions with CSRF protection on writes.

| Route | Request and result |
| --- | --- |
| POST `/incoming-emails` | `{"from":"someone@example.com","body":"Email content"}`. Accepts optional `thread_id` and `subject`, resolves the conversation, saves the email, and runs the agent. |
| POST `/conversations/{id}/agent-runs` | `{"source_message_id":"UUID"}`. Source must be the latest student email in that conversation. Runs synchronously to review or failure; repeat starts return the existing run. |
| GET `/agent-runs/{id}` | Returns status, revision, interpretation, evidence, policy snapshot, draft details, linked message IDs, and a safe error if processing failed. |
| POST `/agent-runs/{id}/review` | `{"action":"approve","expected_revision":1,"body":"Final teacher response"}`. Body is optional; defaults to the current draft. Rechecks any proposal, records the notice or booking, stores a teacher response, then updates memory. |
| POST `/agent-runs/{id}/review` | `{"action":"revise","expected_revision":1,"feedback":"Please ask which location they prefer."}`. Provide feedback, structured question resolutions, or `"regenerate":true` to request a new draft without a change prompt. Generates a new draft revision with a fresh bounded query budget. |
| POST `/agent-runs/{id}/review` | `{"action":"reject","expected_revision":1}`. Closes review without a rejection message/event and removes checkpoints. |
| POST `/agent-runs/{id}/retry` | No body. Resumes failed or interrupted processing from its checkpoint. Cannot restart a closed, approved, superseded, or question-limit-failed run. |

The run exposes topic labels and `action` at `interpretation.routing`. `information_only` selects `enquiry`; a supported `makeup_booking` selects `makeup`; `other_action` and `unclear` select `teacher_handoff`. New and existing senders use the same router. `absence_notice` and `trial_booking` select dedicated owner flows for verified standalone notices and one-off trials. Their optional `draft_details.action_proposal` contains the action kind and verified session details. An absence proposal with `releases_seat: true` cancels the student's dated booking on approval and preserves evidence of the original place. If the class starts before approval, review returns 409 and the teacher can regenerate a historical notice. Review publishes the action and response together in one transaction. Existing makeup proposals continue to use `booking_session_id`. The non-makeup interpretation includes `questions` and `requested_actions`; `draft_details.answers` contains each question's `status` (`answered`, `needs_student`, `needs_teacher`), proposed `answer`, and `references`. Unknown studio facts need teacher input rather than asking students to supply them. These fields are additive; older runs can omit them.

For missing studio facts, the review UI offers **Provide answer** and **Confirm later** per question. **Update draft** sends each choice and its original question back to the agent, which gathers information and drafts again. The resulting reply remains awaiting teacher review; deterministic checks retain the supplied answers and deferrals in the combined reply. The existing revision endpoint also accepts optional structured decisions:

```json
{
  "action": "revise",
  "expected_revision": 1,
  "question_resolutions": [
    {"question_id": "UUID from draft_details.answers", "decision": "answer", "answer": "Wear comfortable clothes and ballet shoes."},
    {"question_id": "another question UUID", "decision": "defer"}
  ]
}
```

Question IDs are assigned by the server and remain stable across revisions of the same source email. Only questions requiring teacher input can receive decisions. Applied decisions live in `draft_details.question_resolutions`, with supporting `teacher_question_resolutions` evidence. Supplied answers are cited as `teacher_answer:<question_id>`; explicit deferrals as `teacher_deferral:<question_id>`. Deferrals retain `needs_teacher` and acknowledge that the teacher will confirm the details later. Subsequent revisions retain decisions, and a later structured correction replaces the earlier answer. Facts remain scoped to this conversation, never automatically becoming shared studio policy.

Approval transactionally rejects missing or unapplied decisions before saving a response or executing any business action. Stale revisions return 409; unknown question IDs return 422. Resolution payloads belong to revision requests, not approvals. Older reviews without question IDs remain readable but must regenerate before individual decisions or approval of missing teacher facts. The UI preserves entered choices after failed generation or network requests. Confirm later creates no reminder, automatic follow-up, or email delivery. Missing-fact detection is model-assisted; an existing citation ID alone does not prove that evidence supports a claim. RAG remains deferred.

Start/review/retry return 200 with the current run. A provider or checkpoint failure is visible as `status=failed`; the HTTP response alone does not establish successful processing. A new message arriving while processing, or a stale review revision, returns 409. Inspect the run after a network interruption before retrying.

If a revised checklist exceeds 20 questions, the run fails with `draft_details.failure_code` set to `question_limit_exceeded`. Retrying returns 409 because a new extraction could omit a discovered question. Close the unapproved run using a `reject` review with the current revision, then handle the original enquiry manually. Other failed unapproved runs may also be closed; failed finalization with an approved response can only be retried.

`status` is `running`, `awaiting_review`, `finalizing`, `approved`, `closed`, `superseded`, or `failed`. `finalizing` means the teacher response has been stored but memory reconciliation is still running. Retrying failed finalization reuses the same response and remains available after newer emails. Recovery retains the earlier approved outcome without replacing newer request memory or preferences. Repeating the same completed approval returns its existing response; a conflicting edit is rejected.

Use GET `/messages/{draft_message_id}` or `draft_details.body` to display the generated draft. Edit agent drafts through the review body, not the generic message PATCH. The final response is separately available at `/messages/{approved_response_id}` and in conversation history. The linked draft remains the generated version for comparison.

## Walkthrough

1. Seed the demo and authorize in Swagger using the local admin token.
2. Use the printed conversation ID to GET its messages and select the latest `student_email` ID. Start an agent run with that ID.
3. Inspect interpretation, evidence, unanswered questions, and draft. GET the student profile to inspect the first memory update.
4. Request a revision if useful. Submit approval with the returned revision and your final edited response body.
5. Inspect the stored `teacher_response`, student memory, and any approved session booking. No email has been sent.
6. Add another student email to the same conversation, such as “Actually, Saturday instead,” then start a run for that new message. Older pending drafts become superseded.

## Tests and optional live evaluation

```sh
uv run --env-file .env.example pytest -q
uv run ruff check .
uv run ruff format --check .
uv run --env-file .env.example alembic check
```

The default suite uses a scripted model, real PostgreSQL in isolated test schemas, an actual PostgreSQL checkpoint restart test, and an HTTP mock exercising the installed OpenAI SDK. It does not make paid API requests or establish live model quality.

An optional, paid email evaluation uses synthetic scenarios with explicit student enrolments, email inputs, and expected agent output. It exercises intake, routing, tools, drafting, and PostgreSQL checkpoints, stopping at teacher review:

```sh
uv run python -m evaluations.evaluate --list
uv run --env-file .env python -m evaluations.evaluate --live --case clear_makeup
```

Live evaluations are outside normal pytest discovery and require explicit opt-in. Reports save resolved setup, expected/actual outputs, evidence, draft text, named checks, latency, and token usage. Human rubrics remain unscored; an automated pass does not establish draft quality. Teacher actions such as repeated approval are separate integration tests. See the [email evaluation guide](../backend/evaluations/README.md) for the scenario format, isolation, and run instructions. The separate [workflow evaluation guide](../backend/workflow_evaluations/README.md) covers actual attendance, booking proposals, and teacher review.

Agent logs emit JSON node transitions, run IDs, tool names, latency, token usage, and safe failure types. They omit email bodies, model output text, API keys, and provider exception details. Runtime state and evidence remain inspectable through the staff API; no external tracing service is required.

## Attendance and level configuration

`GET /api/v1/sessions/{session_id}/attendance` returns recorded statuses for a dated session. `PUT /api/v1/sessions/{session_id}/attendance/{student_id}` accepts `attended`, `absent`, or `unknown`; the student must be on the roster, and attended/absent can be recorded only after the session ends. Unknown removes the explicit record. The owner workspace exposes these controls with CSRF protection.

Edit `level_order` on the policy page, from easiest to hardest. New runs snapshot the order. A booking proposal requires a recorded attended level and a configured rank for every relevant level; unknown facts fail closed.
