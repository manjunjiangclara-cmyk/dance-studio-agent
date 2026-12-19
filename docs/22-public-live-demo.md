# Public interactive demos

The public Review Queue and Email Walkthrough run the same LangGraph as the owner workspace. Review Queue visitors choose a published fictional case. Email Walkthrough visitors pick a fictional sender or start as a new enquirer, write an email, and can add a follow-up after approving the reply. The graph reads the published Database and Timetable records and the fictional Studio Knowledge documents. Selecting a case loads its example email. The first evidence request starts a live AI run.

```mermaid
flowchart LR
    Owner[Authenticated owner] --> Load[Load scoped case]
    Demo[Public Review Queue case] --> Load
    Walkthrough[Public Email Walkthrough] --> Load
    Load --> Classify[Classify and interpret]
    Classify --> Gather[Gather evidence and verify actions]
    Gather -->|Public document question| Documents[Retrieve and verify demo document passages]
    Gather -->|Owner document question| OwnerDocuments[Retrieve and verify enabled owner documents]
    Gather -->|Public timetable or booking| Records[Read fictional records and verify candidates]
    Gather -->|Owner timetable or booking| OwnerRecords[Read owner records and verify candidates]
    Documents --> Draft[Draft]
    OwnerDocuments --> Draft
    Records --> Draft
    OwnerRecords --> Draft
    Draft --> Review[Review exact draft revision]
    Review --> Approve[Approve reviewed proposal]
    Review -->|Resolve teacher questions and regenerate| Gather
    Approve --> Commit[Owner writes reviewed response and eligible booking]
    Approve --> Simulate[Demo records simulated approval]
```

The public Studio Knowledge library contains fictional reference documents, including first-class, clothing, makeup, class, fee and administrative guidance. It is read-only and served by `/api/public-demo/documents`, including when live model calls are disabled. Both demos retrieve from a separately prepared index containing the entire fictional library. They use the owner chunker, embedding profile, hybrid retrieval, reranking and quote-validated document answers; the owner document database and activation registry are separate. Both environments select document retrieval and record lookups through the same workflow; the public document index contains only fictional material.

The graph gathers evidence and produces a draft before pausing for review. Visitors can resolve teacher questions or provide revision feedback using the same graph revision path as the owner. Makeup verification checks the enrolled absence, the original notice, attended level, current session roster, conflicting sessions and existing bookings. The public example records start at a fictional reference date; the simulated clock advances while a conversation is active. A verified makeup must resolve to one exact session before the graph can produce a booking proposal.

The demo uses the same drafting and wording rules as the owner workspace. The visitor reviews the reply; the simulation does not send an email.

Open **Try live review** from the recorded preview at `/demo`, or select an enquiry from `/demo/reviews`. On wide screens the inbox and student record flank the email and draft. On smaller screens trial and absence proposals appear alongside the draft so visitors can check them before approving. Use **Browse recorded examples** in the queue to explore past reviews without starting a live run.

## Public API

- `GET /api/public-demo/cases/{scenario}` returns the public email messages for one of `booking`, `document`, `noah` or `riley`.
- `POST /api/public-demo/runs` accepts a case ID and a UUID request ID. It returns an opaque bearer token scoped to the run.
- `POST /api/public-demo/walkthrough/runs` accepts a UUID request ID, a fictional student ID or `new`, and up to 2,000 characters of fictional email text. An optional prior run token links an approved reply to the next email from the same sender. Each email uses the shared run allowance.
- `POST /api/public-demo/evidence` runs the graph through drafting to the shared review pause and returns supporting evidence. `POST /api/public-demo/draft` returns that draft and its action proposal. `POST /api/public-demo/revise` accepts the revision, up to 20 ordered teacher answers or deferrals, optional free-text feedback, or a regeneration request; it returns the updated draft revision.
- `POST /api/public-demo/close` closes the current review without saving a reply or action; a walkthrough can continue with a new email.
- `POST /api/public-demo/approve` requires the reviewed revision. A proposed action must retain its verified confirmation wording. Approval records a simulated action and response in the private ledger; subsequent turns in the same conversation see the simulated action. Published fictional records and owner data are not changed.

Draft and revise requests can send `Accept: text/event-stream` to receive read-only email previews while the model writes. Each `data:` frame contains a JSON object with `type` and `value`. A `preview` value is the current body text. A terminal `result` contains the existing draft response and its reviewable revision. A terminal `error` contains the status and message. A cached or deterministic reply can complete without preview frames. Older clients receive the usual JSON response.

The live POST endpoints require the exact configured website origin. Runs expire after one hour or at the end of the Melbourne day. Hosted demos share a 20-run daily cap. Loopback previews are unlimited. Retries keep the same run identity and teacher decisions. The SQLite ledger holds both stage state and LangGraph checkpoints and removes expired records. It must be private and shared by workers running the demo. The owner database and Postgres checkpointer are unchanged.

Open **Email walkthrough** at `/demo/test-email`. The browser can recover the current turn in the same tab until the conversation expires. Visitors can review and approve simulated makeup bookings, absence notices and first-trial bookings. A short trial acceptance is valid only when it accepts the immediately preceding verified offer. Simulated actions remain scoped to the conversation and leave the published roster intact. The old guided tour route at `/demo/tour` redirects to the Review Queue. The owner's authenticated **Test email** remains the workspace intake entry point.

## Configuration

Set the following privately on the server with `OPENAI_API_KEY`, `OPENAI_MODEL` and `PUBLIC_BASE_URL`:

```dotenv
STUDIO_PUBLIC_LIVE_DEMO=true
STUDIO_PUBLIC_DEMO_DB=/persistent/private/public-demo.sqlite3
STUDIO_PUBLIC_DOCUMENT_DATABASE_URL=postgresql+psycopg://USER:PASSWORD@HOST:5432/studio_copilot_public
STUDIO_TOKENIZER_CACHE=/absolute/path/to/prepared-tokenizer
STUDIO_RERANKER_CACHE=/absolute/path/to/prepared-reranker-models
```

Before serving document questions, create a separate PostgreSQL database (with a different database name from the owner database), apply the application migrations to it, then explicitly prepare the complete public index. Prepare the tokenizer and reranker assets as described in the owner online document guide and install the rerank dependency group. Run from `backend/` with both owner `DATABASE_URL` and `STUDIO_PUBLIC_DOCUMENT_DATABASE_URL` configured:

```sh
DATABASE_URL="$STUDIO_PUBLIC_DOCUMENT_DATABASE_URL" uv run alembic upgrade head
uv run python -m studio_copilot.public_demo.document_index
```

The preparation command calls the configured embedding provider and can incur charges. It builds all sources before atomically publishing them; source content, chunker or embedding-profile changes require preparation again. The runtime never embeds documents on startup or on behalf of visitors. Missing, outdated or failed preparation produces a reviewable document-retrieval failure, as in the owner workflow; it does not use old or fixed answers. Query embeddings and answer generation still incur API costs during live use. The public database contains only reproducible fictional documents and can be rebuilt after restore.

For a standalone local API preview, run `studio_copilot.api.public_demo:create_public_demo_app` with Uvicorn's `--factory` flag and set `PUBLIC_DEMO_PROXY_TARGET` for Vite. Record-only previews do not query the workspace database. Document answers require both database URLs and an accessible owner database so the server can verify that the public corpus is isolated. The regular application serves both endpoints and the built frontend.
