import { expectReviewGutters } from "./review-layout";
import { test, expect, type Page } from "@playwright/test";
import examples from "../src/data/examples.v1.json" with { type: "json" };
import schema from "../src/data/schema.v1.json" with { type: "json" };
import type { Run } from "../src/types";

const alex = examples.students.find(
  (student) => student.display_name === "Alex Morgan",
)!;
const run = examples.agent_runs.find((item) => item.revision === 2)!;
const conversation = examples.conversations.find(
  (item) => item.id === run.conversation_id,
)!;
const alexFollowup = examples.messages.find(
  (item) => item.id === run.source_message_id,
)!;
const jules = examples.students.find(
  (student) => student.display_name === "Jules Park",
)!;
const julesConversation = examples.conversations.find(
  (item) => item.student_id === jules.id,
)!;
const julesEmail = examples.messages.find(
  (item) =>
    item.conversation_id === julesConversation.id &&
    item.kind === "student_email",
)!;
const session = examples.class_sessions.find((item) =>
  item.starts_at.startsWith("2027-02-13"),
)!;

test("breadcrumb follows the current page and links back from details", async ({
  page,
}) => {
  await page.goto("/demo/reviews");
  const breadcrumb = page.getByRole("navigation", { name: "Breadcrumb" });
  await expect(breadcrumb).toHaveText("Review queue");
  await page.locator(".run-row").first().click();
  await expect(breadcrumb.getByText("Conversation review")).toBeVisible();
  await breadcrumb.getByRole("link", { name: "Review queue" }).click();
  await expect(page).toHaveURL(/\/demo\/reviews$/);
  await page.goto(`/demo/students/${alex.id}`);
  await expect(breadcrumb.getByText("Student profile")).toBeVisible();
  await breadcrumb.getByRole("link", { name: "Students" }).click();
  await expect(page).toHaveURL(/\/demo\/students$/);
  await expect(page.getByText("Public walkthrough")).toHaveCount(0);
});

test("homepage previews a recorded draft and opens live enquiries", async ({
  page,
}) => {
  await page.goto("/demo");
  const inbox = page.getByRole("complementary", { name: "Enquiries" });
  await expect(inbox.locator(".mail-row")).toHaveCount(4);
  await expect(inbox.locator('[aria-current="true"]')).toContainText(
    "Alex Morgan",
  );
  await expect(
    page.getByText("Predefined draft · No email sent"),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Try live review" }),
  ).toHaveAttribute("href", "/demo/reviews/live-booking");
  await expect(
    page.getByRole("heading", { name: "Proposed class" }),
  ).toBeVisible();
  const search = inbox.getByRole("searchbox");
  await search.fill("Jules");
  await expect(inbox.locator(".mail-row")).toHaveCount(1);
  await expect(inbox.getByRole("link", { name: /Jules Park/ })).toBeVisible();
  await search.fill("");
  await expect(page.getByText("Example snapshot · 11 Feb 2027")).toBeVisible();
  await expect(
    page.getByRole("link", { name: "View timetable" }),
  ).toHaveAttribute("href", "/demo/timetable");
  await expect(
    page.getByRole("link", { name: "Studio documents", exact: true }),
  ).toHaveAttribute("href", "/demo/knowledge/documents");
  await page.getByRole("link", { name: /Alex Morgan/ }).click();
  await expect(page).toHaveURL(/\/demo\/reviews\/live-booking$/);
  await expect(
    page.getByRole("heading", { name: "Makeup for Monday 8 February" }),
  ).toBeVisible();
  await expect(
    page.getByText(alexFollowup.body, { exact: true }),
  ).toBeVisible();
  await page.goto("/demo");
  await page.getByRole("link", { name: /Jules Park/ }).click();
  await expect(page).toHaveURL(/\/demo\/reviews\/live-document$/);
  await expect(page.getByText(julesEmail.body, { exact: true })).toBeVisible();
});

test("public examples work without touching the workspace API", async ({
  page,
}, testInfo) => {
  const calls: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/") || request.url().includes("/auth/"))
      calls.push(request.url());
  });
  await page.goto("/");
  await expect(
    page.getByRole("heading", {
      name: "Makeup for Monday 8 February",
    }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Explore the records", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Engineering and measured limits" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("navigation", { name: "Engineering resources" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Enquiries", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "View queue", exact: true }),
  ).toBeVisible();
  await page.screenshot({
    path: testInfo.outputPath("overview.png"),
    fullPage: true,
  });
  await page.getByRole("link", { name: "View queue", exact: true }).click();
  await expect(page).toHaveURL(/\/demo\/reviews$/);
  await expect(
    page.getByText(/Choose a fictional enquiry to see the email/),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: /Makeup for Monday 8 February/ }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: /Questions about starting ballet/ }),
  ).toBeVisible();
  await page.goto(`/demo/reviews/${run.id}`);
  await expect(
    page.getByText("Read-only example.", { exact: false }),
  ).toBeVisible();
  await page.goto(`/demo/students/${alex.id}`);
  await expect(
    page.getByRole("heading", { name: "Alex Morgan" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Current enrolments" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "About this student" }),
  ).toBeVisible();
  await expect(
    page
      .locator(".profile-memory-activity")
      .getByText("Has practised ballet for two years"),
  ).toBeVisible();
  await expect(
    page
      .locator(".profile-memory-activity")
      .getByText("enjoys evening ballet classes and barre work"),
  ).toBeVisible();
  await expect(
    page
      .locator(".profile-request-summary")
      .getByText("Saturday replaces the earlier Thursday preference."),
  ).toBeVisible();
  await expect(page.getByText("Ongoing class registrations")).toBeVisible();
  const enrolments = page.locator(".profile-enrolments");
  await expect(enrolments.getByText("Level 2").first()).toBeVisible();
  await expect(enrolments.getByText("Thursday").first()).toBeVisible();
  await expect(
    enrolments.getByText("Merri Ballet · Carlton").first(),
  ).toBeVisible();
  await expect(
    enrolments.getByRole("link", { name: "Adult Ballet" }).first(),
  ).toHaveAttribute("href", /timetable\?class=/);
  const sessions = page.getByRole("region", { name: "Confirmed sessions" });
  await expect(sessions.getByText("Monday").first()).toBeVisible();
  await expect(
    sessions.getByText("Merri Ballet · Brunswick").first(),
  ).toBeVisible();
  await expect(
    sessions.getByRole("link", { name: "Adult Ballet" }).first(),
  ).toHaveAttribute("href", /timetable\?session=/);

  await expect(
    page.getByText("Individual classes on the schedule"),
  ).toBeVisible();
  await expect(page.getByLabel("Enrolments as of date")).toHaveCount(0);
  await expect(page.locator(".enrolment-history")).not.toHaveAttribute(
    "open",
    "",
  );
  await page.getByText("Full enrolment history", { exact: true }).click();
  await expect(page.locator(".enrolment-history")).toHaveAttribute("open", "");
  await expect(
    page.getByRole("heading", { name: "Confirmed sessions" }),
  ).toBeVisible();
  await page.goto(`/demo/timetable?session=${session.id}`);
  await expect(
    page
      .locator(".session-roster")
      .getByRole("heading", { name: "Students", exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Noah Ellis", { exact: true })).toBeVisible();
  await page.goto("/demo/database");
  await expect(
    page
      .getByRole("navigation", { name: "Database tables" })
      .getByRole("button"),
  ).toHaveCount(schema.tables.length);
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText(alex.email);
  await page.goto("/demo/tour?mode=recorded");
  await expect(page).toHaveURL(/\/demo\/reviews$/);
  const menu = page.getByRole("button", { name: "Open menu" });
  if (await menu.isVisible()) await menu.click();
  await page.getByRole("link", { name: "Email walkthrough" }).click();
  await expect(page).toHaveURL(/\/demo\/test-email$/);
  await expect(
    page.getByRole("heading", { name: "Email Walkthrough", exact: true }),
  ).toBeVisible();
  expect(calls).toEqual([]);
});

test("student directory supports search and profile navigation", async ({
  page,
}) => {
  await page.goto("/demo/students");
  await expect(
    page.getByRole("heading", { name: "Students", exact: true }),
  ).toBeVisible();
  const search = page.getByLabel("Search students");
  await search.fill(alex.email);
  const cards = page.locator(".student-card");
  await expect(cards).toHaveCount(1);
  await expect(cards.first()).toContainText(alex.display_name);
  await expect(cards.first()).toContainText("Level 2");
  await expect(cards.first()).toHaveAttribute(
    "href",
    `/demo/students/${alex.id}`,
  );
  await search.fill("jules@example.test");
  await expect(cards.first()).toContainText("Level not recorded");
  await search.fill("no-such-student@example.test");
  await expect(page.getByText("No students match this search.")).toBeVisible();
  await expect(cards).toHaveCount(0);
  await search.fill("Alex Morgan");
  await cards.first().click();
  await expect(
    page.getByRole("heading", { name: "Alex Morgan" }),
  ).toBeVisible();
});

test("student conversations use the review message presentation", async ({
  page,
}) => {
  await page.goto(`/demo/students/${alex.id}`);
  const thread = page.locator(".conversation-summary");
  await expect(thread).not.toHaveAttribute("open", "");
  await expect(thread.locator(".conversation-chevron")).toBeVisible();
  await expect(
    thread.locator(".live-conversation-bubble").first(),
  ).toBeHidden();
  await thread.locator("summary").click();
  await expect(thread).toHaveAttribute("open", "");
  await expect(
    thread
      .locator(".profile-message-student .live-conversation-sender strong")
      .first(),
  ).toHaveText("Alex Morgan");
  await expect(
    thread
      .locator(".profile-message-response .live-conversation-sender strong")
      .first(),
  ).toHaveText("Generated draft");
  await expect(thread).toContainText(alexFollowup.body);
  await expect(thread.getByRole("link", { name: /View .* run/ })).toHaveCount(
    0,
  );
  await expect(page.getByRole("link", { name: "Related runs" })).toHaveCount(0);
  await thread.locator("summary").click();
  await expect(
    thread.locator(".live-conversation-bubble").first(),
  ).toBeHidden();
  await thread.locator("summary").click();
  await expect(
    thread.locator(".live-conversation-bubble").first(),
  ).toBeVisible();
});

test("timetable highlights class details and filters by location", async ({
  page,
}) => {
  await page.goto("/demo/timetable");
  const monday = page.locator(".class-card").filter({ hasText: "Mon" });
  await expect(
    monday.getByRole("heading", { name: "Adult Ballet", exact: true }),
  ).toBeVisible();
  await expect(monday.locator(".class-tags")).toHaveText("Level 2MonBrunswick");
  const carlton = examples.locations.find((location) =>
    location.name.endsWith("Carlton"),
  )!;
  await page.getByLabel("Filter location").selectOption(carlton.id);
  await expect(page.locator(".class-card")).toHaveCount(1);
  await expect(page.locator(".class-tags")).toContainText("Thu");
  await page.locator(".session-row").click();
  await expect(page.locator(".session-roster")).toBeVisible();
});

test("student memory separates requests and keeps approved-response context", async ({
  page,
}) => {
  await mockWorkspace(page);
  await page.route(`**/api/v1/students/${alex.id}*`, (route) =>
    route.fulfill({
      json: {
        ...alex,
        current_enrolments: [],
        enrolment_history: [],
        as_of: examples.as_of,
        ai_summary:
          "Full stored memory, including approved response delivery details.",
        context: {
          _agent_memory: {
            preferences: {
              class_time: {
                value: "Prefers evening classes.",
                kind: "student_stated",
              },
              invalid: null,
            },
            requests: {
              first: {
                request_summary: "Asked about Monday.",
                kind: "student_stated",
                source_message_id: "new",
              },
              second: {
                request_summary: "Asked about Saturday.",
                kind: "teacher_reviewed",
                approved_response_id: "response-2",
                source_message_id: "response-2",
              },
            },
            approved_responses: {
              "response-1": {
                conversation_id: "first",
                request_summary: "Earlier response about Monday.",
              },
              "response-2": {
                conversation_id: "second",
                request_summary: "Asked about Saturday.",
              },
            },
          },
        },
      },
    }),
  );
  await page.goto(`/workspace/students/${alex.id}`);
  const memory = page.locator(".profile-memory-content");
  await expect(
    memory
      .getByText(
        "Full stored memory, including approved response delivery details.",
        { exact: true },
      )
      .first(),
  ).toBeVisible();
  await expect(memory.getByText("Asked about Monday.")).toBeVisible();
  await expect(
    memory.getByText("Asked about Saturday.", { exact: false }),
  ).toContainText("delivery unconfirmed");
  await expect(
    memory.getByText("Earlier response about Monday.", { exact: false }),
  ).toContainText("Delivery unconfirmed");
  await expect(
    memory.getByText("Asked about Saturday.", { exact: false }),
  ).toHaveCount(1);
  await expect(
    memory.getByText(
      "Full stored memory, including approved response delivery details.",
    ),
  ).toBeVisible();
});

test("generated student memory keeps its full source summary available", async ({
  page,
}) => {
  await mockWorkspace(page);
  await page.route(`**/api/v1/students/${alex.id}*`, (route) =>
    route.fulfill({
      json: {
        ...alex,
        current_enrolments: [],
        enrolment_history: [],
        as_of: examples.as_of,
        ai_summary:
          "Conversational memory; official student records remain authoritative.\nPreference days: Evenings (student_stated).\nRequest: A class question (student_stated).",
        context: {
          _agent_memory: {
            preferences: {
              days: { value: "Evenings", kind: "student_stated" },
            },
            requests: {
              a: {
                request_summary: "A class question",
                kind: "student_stated",
              },
            },
          },
        },
      },
    }),
  );
  await page.goto(`/workspace/students/${alex.id}`);
  const memory = page.locator(".profile-memory-content");
  await expect(memory.getByText("Evenings", { exact: true })).toBeVisible();
  await expect(
    memory.getByText("A class question", { exact: true }),
  ).toBeVisible();
  await memory.getByText("View full stored summary").click();
  await expect(
    memory.getByText("Preference days: Evenings", { exact: false }),
  ).toBeVisible();
});

test("confirmed session weekday follows the actual session date", async ({
  page,
}) => {
  await mockWorkspace(page);
  await page.route("**/api/v1/sessions*", (route) =>
    route.fulfill({
      json: {
        items: [
          {
            ...examples.class_sessions[0],
            starts_at: "2027-02-09T18:00:00+11:00",
            students: [alex.id],
          },
        ],
        total: 1,
        limit: 100,
        offset: 0,
      },
    }),
  );
  await page.goto(`/workspace/students/${alex.id}`);
  const sessions = page.getByRole("region", { name: "Confirmed sessions" });
  await expect(sessions.getByText("Tuesday", { exact: true })).toBeVisible();
  await expect(
    sessions.getByText("9 Feb 2027, 6:00 pm", { exact: true }),
  ).toBeVisible();
});

test("owner workspace requires sign-in and public API is protected", async ({
  page,
  request,
}) => {
  await page.goto("/workspace");
  await expect(
    page.getByRole("heading", { name: "Your review workspace" }),
  ).toBeVisible();
  await expect(page.getByLabel("Final response")).toHaveCount(0);
  expect((await request.get("/api/v1/students")).status()).toBe(401);
  expect((await request.get("/api/v1/database")).status()).toBe(401);
  expect((await request.get("/api/v1/database/students")).status()).toBe(401);
  expect(
    (
      await request.post("/api/v1/incoming-emails", {
        data: { from: "visitor@example.test", body: "Hello" },
      })
    ).status(),
  ).toBe(401);
});

async function mockWorkspace(
  page: Page,
  options: {
    conflict?: boolean;
    approval?: boolean;
    replyOnly?: boolean;
    failIntake?: boolean;
    threadContext?: boolean;
    classAction?: NonNullable<Run["draft_details"]["action_proposal"]>;
  } = {},
) {
  let current: Run = structuredClone(run);
  if (options.replyOnly) current.draft_details.booking_session_id = null;
  if (options.classAction) {
    current.draft_details.booking_session_id = null;
    current.draft_details.action_proposal = options.classAction;
  }
  let responseBody: unknown;
  let intakeCount = 0;
  const messages = examples.messages.filter(
    (item) => item.conversation_id === run.conversation_id,
  );
  if (options.threadContext) {
    messages.push({
      ...messages[0],
      id: "earlier-offer",
      kind: "teacher_response",
      body: "I can offer Thursday or Saturday.",
    });
    current.draft_details.thread_context = {
      status: "summarized",
      source_message_ids: [run.source_message_id, "earlier-offer"],
      summary_source_message_ids: [],
      recovered_message_ids: ["earlier-offer"],
    };
  }
  await page.route("**/auth/me", (route) =>
    route.fulfill({
      json: {
        authenticated: true,
        user: { email: "owner@example.test", name: "Owner" },
        csrf_token: "mock-csrf",
      },
    }),
  );
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request(),
      url = new URL(request.url()),
      path = url.pathname.replace("/api/v1", "");
    if (request.method() === "POST") {
      expect(request.headers()["x-csrf-token"]).toBe("mock-csrf");
      if (path === "/incoming-emails") {
        intakeCount++;
        return options.failIntake
          ? route.abort("failed")
          : route.fulfill({ json: current });
      }
      if (path.endsWith("/review")) {
        responseBody = request.postDataJSON();
        if (options.conflict) {
          current = { ...current, revision: 3 };
          return route.fulfill({
            status: 409,
            json: {
              error: {
                message:
                  "This draft is no longer awaiting this review revision.",
              },
            },
          });
        }
        if (options.approval) {
          current = {
            ...current,
            status: "approved",
            approved_response_id: "mock-approved",
          };
          messages.push({
            ...messages[0],
            id: "mock-approved",
            kind: "teacher_response",
            body: (responseBody as { body: string }).body,
          });
        }
        return route.fulfill({ json: current });
      }
      return route.fulfill({ status: 400, json: {} });
    }
    if (path === `/agent-runs/${run.id}`)
      return route.fulfill({ json: current });
    if (path === `/conversations/${run.conversation_id}`)
      return route.fulfill({
        json: examples.conversations.find(
          (item) => item.id === run.conversation_id,
        ),
      });
    if (path === `/students/${alex.id}`)
      return route.fulfill({
        json: {
          ...alex,
          current_enrolments: [],
          enrolment_history: [],
          as_of: examples.as_of,
        },
      });
    if (path === "/agent-runs" && url.searchParams.get("limit") === "12") {
      const summary = {
        ...run,
        student_name: alex.display_name,
        student_email: alex.email,
        request_summary: "Makeup request",
      };
      return route.fulfill({
        json: { items: [summary], total: 1, limit: 12, offset: 0 },
      });
    }
    const items = path.endsWith("/messages")
      ? messages
      : path === "/classes"
        ? examples.classes
        : path === "/sessions"
          ? examples.class_sessions.map((session) => ({
              ...session,
              students:
                current.status === "approved" &&
                session.id === current.draft_details.booking_session_id
                  ? [...new Set([...session.students, alex.id])]
                  : session.students,
            }))
          : path === "/locations"
            ? examples.locations
            : [];
    return route.fulfill({
      json: { items, total: items.length, limit: 100, offset: 0 },
    });
  });
  return { getBody: () => responseBody, getIntakeCount: () => intakeCount };
}

for (const action of [
  {
    kind: "absence_notice",
    proposal: "Proposed absence notice",
    approve: "Approve and record absence",
    confirmed: "Absence notice recorded",
    releasesSeat: false,
  },
  {
    kind: "absence_notice",
    proposal: "Proposed booking cancellation",
    approve: "Approve and cancel booking",
    confirmed: "Booking cancelled",
    releasesSeat: true,
  },
  {
    kind: "trial_booking",
    proposal: "Proposed trial booking",
    approve: "Approve and book trial",
    confirmed: "Trial booking confirmed",
    releasesSeat: false,
  },
] as const) {
  test(`owner can review and approve ${action.proposal}`, async ({ page }) => {
    const mock = await mockWorkspace(page, {
      approval: true,
      classAction: {
        kind: action.kind,
        releases_seat: action.releasesSeat,
        session: {
          id: session.id,
          class_name: "Saturday Level 2",
          starts_at: session.starts_at,
          timezone: "Australia/Melbourne",
          location_name: "Studio A",
        },
      },
    });
    await page.goto(`/workspace/reviews/${run.id}`);
    const proposal = page.getByRole("region", { name: action.proposal });
    await expect(proposal).toContainText("13 February 2027");
    await expect(proposal).toContainText("Studio A");
    await expect(
      page.getByLabel("Final response", { exact: true }),
    ).toBeDisabled();
    await page.getByRole("button", { name: action.approve }).click();
    await expect(
      page.getByRole("region", { name: action.confirmed }),
    ).toBeVisible();
    expect(mock.getBody()).toMatchObject({
      action: "approve",
      expected_revision: run.revision,
    });
  });
}

test("owner overview retains studio metrics", async ({ page }) => {
  await mockWorkspace(page);
  await page.goto("/workspace");
  await expect(
    page.getByText("Awaiting review", { exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Student profiles", { exact: true }),
  ).toBeVisible();
});

test("owner opens an earlier original from the draft's email context", async ({
  page,
}) => {
  await mockWorkspace(page, { threadContext: true });
  await page.goto(`/workspace/reviews/${run.id}`);
  await page
    .getByText("Email context used for this draft", { exact: true })
    .click();
  const reference = page.getByRole("link", {
    name: /Reviewed response · delivery unconfirmed.*Earlier original/,
  });
  await expect(reference).toHaveAttribute("href", "#message-earlier-offer");
  await reference.click();
  await expect(page.locator("#message-earlier-offer")).toBeVisible();
  await expect(page.locator("#message-earlier-offer")).toContainText(
    "I can offer Thursday or Saturday.",
  );
});

test("ordinary replies can still be edited and approved", async ({ page }) => {
  const mock = await mockWorkspace(page, { approval: true, replyOnly: true });
  await page.goto(`/workspace/reviews/${run.id}`);
  await page.getByLabel("Final response").fill("Please confirm the date.");
  await page.getByRole("button", { name: "Approve and save response" }).click();
  await expect(
    page.getByRole("heading", { name: "Saved response", exact: true }),
  ).toBeVisible();
  expect(mock.getBody()).toEqual({
    action: "approve",
    expected_revision: run.revision,
    body: "Please confirm the date.",
  });
});

test("booking approval requires verified wording and the reviewed revision", async ({
  page,
}) => {
  const mock = await mockWorkspace(page, { approval: true });
  await page.goto(`/workspace/reviews/${run.id}`);
  await expect(
    page.getByRole("heading", { name: "Current response" }),
  ).toBeVisible();
  await page
    .getByLabel("Final response", { exact: true })
    .fill("Teacher reviewed this response.");
  const approve = page.getByRole("button", { name: "Approve and book class" });
  await expect(approve).toBeDisabled();
  await expect(
    page.getByText(/Restore the original booking text/),
  ).toBeVisible();
  expect(mock.getBody()).toBeUndefined();
  await page.getByLabel("Final response").fill(run.draft_details.body);
  await approve.click();
  await expect(
    page.getByText("Class booked and response saved. No email has been sent."),
  ).toBeVisible();
  await expect(
    page.locator('.inbox .mail-row[aria-current="true"]'),
  ).toContainText("Approved");
  expect(mock.getBody()).toEqual({
    action: "approve",
    expected_revision: 2,
    body: run.draft_details.body,
  });
  await expect(
    page.getByRole("heading", { name: "Saved response", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByText("Booking confirmed", { exact: true }),
  ).toBeVisible();
  await expect(page.getByText("Saved teacher response.")).toBeVisible();
});

test("updating a draft asks before replacing direct wording edits", async ({
  page,
}) => {
  const mock = await mockWorkspace(page);
  await page.goto(`/workspace/reviews/${run.id}`);
  await page.getByLabel("Final response").fill("My carefully edited reply.");
  await page.getByLabel("Change prompt").fill("Use a warmer opening.");
  await page.getByRole("button", { name: "Update draft" }).click();
  const dialog = page.getByRole("alertdialog", {
    name: "Replace your text edits?",
  });
  await expect(dialog).toBeVisible();
  expect(mock.getBody()).toBeUndefined();
  await dialog.getByRole("button", { name: "Keep editing" }).click();
  await expect(page.getByLabel("Final response")).toHaveValue(
    "My carefully edited reply.",
  );
  await expect(page.getByLabel("Change prompt")).toHaveValue(
    "Use a warmer opening.",
  );
  await page.getByRole("button", { name: "Update draft" }).click();
  await dialog
    .getByRole("button", { name: "Replace and update draft" })
    .click();
  expect(mock.getBody()).toEqual({
    action: "revise",
    expected_revision: 2,
    feedback: "Use a warmer opening.",
  });
  await expect(page.getByLabel("Final response")).toHaveValue(
    run.draft_details.body,
  );
});

test("a stale review preserves edits and requires an explicit reload", async ({
  page,
}) => {
  await mockWorkspace(page, { conflict: true, replyOnly: true });
  await page.goto(`/workspace/reviews/${run.id}`);
  await page
    .getByLabel("Final response", { exact: true })
    .fill("My unsaved response");
  await expect(page.locator(".review-main")).toContainText("No email is sent");
  await page.getByRole("button", { name: "Approve and save response" }).click();
  await expect(page.getByRole("alert")).toContainText("no longer awaiting");
  await expect(page.getByLabel("Final response", { exact: true })).toHaveValue(
    "My unsaved response",
  );
  await page
    .getByRole("navigation", { name: "Breadcrumb" })
    .getByRole("link", { name: "Review queue", exact: true })
    .click();
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.getByRole("button", { name: "Stay here" }).click();
  await page
    .getByRole("button", {
      name: "Load the latest draft and discard local edits",
    })
    .click();
  await expect(page.getByLabel("Final response", { exact: true })).toHaveValue(
    run.draft_details.body,
  );
});

test("an interrupted email submission is never automatically repeated", async ({
  page,
}) => {
  const mock = await mockWorkspace(page, { failIntake: true });
  await page.goto("/workspace/test-email");
  await page.getByLabel("Sender email").fill("fictional@example.test");
  await page.getByLabel("Email body").fill("A fictional class enquiry.");
  await page
    .getByRole("button", { name: "Submit email and generate draft" })
    .click();
  await expect(page.getByRole("alert")).toContainText(
    "connection was interrupted",
  );
  await expect(
    page.getByRole("link", { name: "Check the queue before submitting again" }),
  ).toBeVisible();
  expect(mock.getIntakeCount()).toBe(1);
});

test("all public pages fit the viewport and expose keyboard navigation", async ({
  page,
}) => {
  for (const path of [
    "/demo",
    "/demo/students",
    "/demo/timetable",
    "/demo/database",
    `/demo/reviews/${run.id}`,
  ]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    ).toBe(true);
  }
  await page.goto("/demo");
  await page.keyboard.press("Tab");
  await expect(
    page.getByRole("link", { name: "Skip to content" }),
  ).toBeFocused();
});

test("review screen guides the reading order and opens supporting context", async ({
  page,
}) => {
  await page.goto(`/demo/reviews/${run.id}`);
  const sections = await page
    .locator(".review-flow > *")
    .evaluateAll((nodes) => nodes.map((node) => node.className));
  expect(sections[0]).toBe("panel conversation-panel review-request");
  expect(sections[1]).toBe("panel review-main");
  expect(sections.at(-1)).toBe("panel review-support");
  await expect(page.locator(".review-next-step")).toHaveCount(0);
  await expect(page.locator(".review-main .saved-response")).toHaveCount(1);
  const supporting = page.locator(".review-support");
  await expect(supporting).not.toHaveAttribute("open", "");
  await supporting.locator(":scope > summary").focus();
  await page.keyboard.press("Enter");
  await expect(supporting).toHaveAttribute("open", "");
  await expect(
    supporting.getByRole("region", { name: "Classification" }),
  ).toBeVisible();
  const notes = page.locator(".response-support");
  await notes.locator(":scope > summary").focus();
  await page.keyboard.press("Enter");
  await expect(notes).toHaveAttribute("open", "");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});

test("review aligns message and draft with one booking proposal", async ({
  page,
}) => {
  await mockWorkspace(page);
  await page.goto(`/workspace/reviews/${run.id}`);
  const proposal = page.locator(".booking-proposal");
  for (const width of [1280, 1100, 390, 1280]) {
    await page.setViewportSize({ width, height: 850 });
    await expect(proposal).toHaveCount(1);
    await expectReviewGutters(page);
    await expect(
      page.locator(
        width > 1050
          ? ".inspector .booking-proposal"
          : ".review-main .booking-proposal",
      ),
    ).toBeVisible();
    const boxes = await page
      .locator(
        ".review-subject,.review-request article,.response-title,#final-response,.review-actions",
      )
      .evaluateAll((nodes) =>
        nodes.map((el) => {
          const { left, right } = el.getBoundingClientRect();
          return [Math.round(left), Math.round(right)];
        }),
      );
    expect(boxes).toHaveLength(5);
    for (const box of boxes) expect(box).toEqual(boxes[0]);
  }
});

test("owner review controls fit a narrow screen in response order", async ({
  page,
}, testInfo) => {
  if (testInfo.project.name !== "mobile") return;
  await mockWorkspace(page);
  await page.goto(`/workspace/reviews/${run.id}`);
  await expect(page.locator(".review-request")).toBeVisible();
  await expect(page.getByLabel("Final response")).toBeVisible();
  await expect(page.getByLabel("Change prompt")).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Approve and book class" }),
  ).toBeVisible();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBe(true);
  await page.getByRole("button", { name: "Open menu" }).click();
  await expect(
    page.locator("#main-sidebar").getByText("Signed in as owner@example.test"),
  ).toBeVisible();
});

test("database browser shows records and complete columns for every example table", async ({
  page,
}) => {
  await page.goto("/demo/database");
  const tables = page.getByRole("navigation", { name: "Database tables" });
  for (const [name, records] of Object.entries(examples)) {
    if (!Array.isArray(records)) continue;
    await tables.getByRole("button", { name: new RegExp(`^${name} `) }).click();
    const grid = page.getByRole("region", {
      name: `${name} data`,
      exact: true,
    });
    await expect(grid).toBeVisible();
    await expect(grid.locator("tbody tr")).toHaveCount(
      Math.min(records.length, 20),
    );
    for (const column of Object.keys(records[0] || {})) {
      await expect(
        grid.getByRole("columnheader", { name: column, exact: true }),
      ).toBeAttached();
    }
  }
  await tables.getByRole("button", { name: /^agent_runs / }).click();
  const grid = page.getByRole("region", {
    name: "agent_runs data",
    exact: true,
  });
  const jsonCell = grid.locator("tbody tr").first().locator("details").first();
  await jsonCell.locator("summary").click();
  await expect(jsonCell.locator("pre")).toContainText("request_summary");
  const pageHasOverflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth,
  );
  expect(pageHasOverflow).toBe(false);
});

test("workspace database uses live rows, paginates and handles empty tables and retry", async ({
  page,
}) => {
  const offsets: string[] = [];
  let fail = true;
  await page.route("**/auth/me", (route) =>
    route.fulfill({
      json: {
        authenticated: true,
        user: { email: "owner@example.test", name: "Owner" },
        csrf_token: "mock",
      },
    }),
  );
  await page.route("**/api/v1/database**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/database")
      return route.fulfill({
        json: [
          {
            name: "students",
            columns: ["id", "display_name", "context", "highest_level"],
            total: 21,
          },
          { name: "messages", columns: ["id", "body"], total: 0 },
        ],
      });
    if (url.pathname.endsWith("/messages"))
      return route.fulfill({
        json: { items: [], total: 0, limit: 20, offset: 0 },
      });
    if (fail) {
      return route.fulfill({
        status: 503,
        json: { error: { message: "Temporarily unavailable" } },
      });
    }
    const offset = Number(url.searchParams.get("offset") || "0");
    offsets.push(String(offset));
    return route.fulfill({
      json: {
        items: Array.from({ length: Math.min(20, 21 - offset) }, (_, i) => ({
          id: `live-${offset + i}`,
          display_name: `Live student ${offset + i}`,
          context: { preference: "Thursday" },
          highest_level: null,
        })),
        total: 21,
        limit: 20,
        offset,
      },
    });
  });
  await page.goto("/workspace/database");
  await expect(page.getByRole("alert")).toContainText(
    "Temporarily unavailable",
  );
  fail = false;
  await page.getByRole("button", { name: "Try loading again" }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 0");
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("NULL");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 20");
  await expect(page.getByRole("button", { name: "Next page" })).toBeDisabled();
  await page.getByRole("button", { name: "Previous page" }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 0");
  await page.getByRole("button", { name: "Next page" }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 20");
  await page.getByRole("button", { name: /^messages / }).click();
  await expect(page.getByText("This table has no records yet.")).toBeVisible();
  await expect(
    page.getByRole("columnheader", { name: "body", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: /^students / }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 0");
  expect(offsets.filter((offset) => offset === "20")).toHaveLength(2);
  expect(offsets.at(-1)).toBe("0");
  await page.getByRole("button", { name: "Refresh database" }).click();
  await expect(
    page.getByRole("region", { name: "students data" }),
  ).toContainText("Live student 0");
});

test("proposed booking separates status, class details and approval guidance", async ({
  page,
}, info) => {
  await page.goto(`/demo/reviews/${run.id}`);
  const card = page.getByRole("region", {
    name: "Proposed class booking",
    exact: true,
  });
  await expect(
    card.getByRole("heading", { name: "Proposed class booking", exact: true }),
  ).toBeVisible();
  await expect(
    card.getByText("Awaiting approval", { exact: true }),
  ).toBeVisible();
  await expect(card.locator(".booking-proposal-class")).toContainText(
    "Saturday",
  );
  await expect(card.locator("dt")).toHaveText(["Date", "Time", "Location"]);
  await expect(card.locator("dd").nth(0)).toContainText("13 February 2027");
  await expect(card.locator("dd").nth(1)).toContainText("6:00 pm");
  await expect(card.locator("dd").nth(2)).toContainText("Brunswick");
  await expect(
    card.getByText("No place reserved yet", { exact: true }),
  ).toBeVisible();
  await expect(
    card.getByRole("link", { name: "View session students", exact: true }),
  ).toHaveAttribute("href", `/demo/timetable?session=${session.id}`);
  await expect
    .poll(() =>
      page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
    )
    .toBe(true);
  await page.screenshot({
    path: info.outputPath("booking-proposal.png"),
    fullPage: true,
  });
});
