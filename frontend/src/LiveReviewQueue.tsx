import {
  Inbox,
  RecordCard,
  ReviewDesk,
  useReviewInspector,
} from "./ReviewDesk";
import { examples } from "./data";
import type { ReactNode } from "react";
import { ArrowRight, CalendarDays } from "lucide-react";
import { Link } from "react-router-dom";
import { StudentEmailCard } from "./StudentEmailCard";
import { IntentBadges } from "./Classification";
import { DemoResponse, DemoProposal } from "./DemoResponse";
import { useLiveDemo, type PublicDemoScenario } from "./useLiveDemo";

const cases: {
  scenario: PublicDemoScenario;
  name: string;
  subject: string;
  email: string;
  description: string;
  intent: string;
  received: string;
}[] = [
  {
    scenario: "booking",
    name: "Alex Morgan",
    subject: "Makeup for Monday 8 February",
    email: "alex@example.test",
    description: "Can't attend Monday and would prefer Saturday.",
    intent: "makeup",
    received: "2027-02-07",
  },
  {
    scenario: "document",
    name: "Jules Park",
    subject: "Questions about starting ballet",
    email: "jules@example.test",
    description: "Asks what to wear to a first ballet class.",
    intent: "new_student_enquiry",
    received: "2027-02-07",
  },
  {
    scenario: "noah",
    name: "Noah Ellis",
    subject: "Makeup options for next week",
    email: "noah@example.test",
    description: "Asks about arranging a makeup class.",
    intent: "makeup",
    received: "2027-02-07",
  },
  {
    scenario: "riley",
    name: "Riley James",
    subject: "Help choosing a ballet class",
    email: "riley@example.test",
    description: "Asks for help choosing a class.",
    intent: "general_enquiry",
    received: "2027-02-07",
  },
];
const formatReceived = (date: string) =>
  new Intl.DateTimeFormat("en-AU", {
    dateStyle: "medium",
    timeZone: "UTC",
  }).format(new Date(`${date}T00:00:00Z`));

function DemoInbox({ scenario }: { scenario: PublicDemoScenario }) {
  return (
    <Inbox
      queue="/demo/reviews"
      selected={`/demo/reviews/live-${scenario}`}
      items={cases.map((item) => ({
        to: `/demo/reviews/live-${item.scenario}`,
        name: item.name,
        subject: item.subject,
        preview: item.description,
        date: formatReceived(item.received).replace(/ [0-9]{4}$/, ""),
      }))}
    />
  );
}

export function DemoOverview({ schedule }: { schedule: ReactNode }) {
  const item = cases.find((entry) => entry.scenario === "booking")!;
  const student = examples.students.find((row) => row.email === item.email);
  const conversation = examples.conversations.find(
    (row) => row.student_id === student?.id && row.subject === item.subject,
  );
  const messages = examples.messages.filter(
    (row) =>
      row.conversation_id === conversation?.id && row.kind === "student_email",
  );
  const run = examples.agent_runs.find(
    (row) => row.source_message_id === messages.at(-1)?.id,
  );
  if (!student || !conversation || !run?.draft_details.body)
    return (
      <>
        <LiveReviewQueue />
        {schedule}
      </>
    );
  const session = examples.class_sessions.find(
    (row) => row.id === run?.draft_details.booking_session_id,
  );
  const cls = examples.classes.find((row) => row.id === session?.class_id);
  const location = examples.locations.find(
    (row) => row.id === cls?.location_id,
  );
  return (
    <ReviewDesk
      overview
      inbox={<DemoInbox scenario={item.scenario} />}
      context={
        <>
          <RecordCard student={student} base="/demo" />
          {cls && session && (
            <section className="panel record-card">
              <h2>Proposed class</h2>
              <strong>{cls.name}</strong>
              <p>
                <CalendarDays size={17} />
                {new Date(session.starts_at).toLocaleString("en-AU", {
                  timeZone: location?.timezone || "Australia/Melbourne",
                  dateStyle: "medium",
                  timeStyle: "short",
                })}
              </p>
              <p>{location?.name}</p>
              <Link
                className="inline-link"
                to={`/demo/timetable?session=${session.id}`}
              >
                View session <ArrowRight size={15} />
              </Link>
            </section>
          )}
          {schedule}
        </>
      }
    >
      <header className="page-heading">
        <div>
          <div className="eyebrow">Public demo · Fictional examples</div>
          <h1>{item.subject}</h1>
        </div>
      </header>
      <div className="sender">
        <span className="avatar">
          {item.name
            .split(" ")
            .map((part) => part[0])
            .join("")}
        </span>
        <div>
          <strong>{item.name}</strong>
          <small>To Merri Ballet</small>
        </div>
        <time>{formatReceived(item.received)}</time>
      </div>
      {messages.map((message) => (
        <p key={message.id}>{message.body}</p>
      ))}
      <section className="panel sample-reply">
        <h2>Draft email</h2>
        <p>{run?.draft_details.body}</p>
        <div>
          <small>Predefined draft · No email sent</small>
          <Link className="button primary" to="/demo/reviews/live-booking">
            Try live review <ArrowRight size={16} />
          </Link>
        </div>
      </section>
      <p className="muted">
        Open a live review to generate a fresh draft, check the supporting
        evidence and simulate approval.
      </p>
      <Link className="inline-link" to="/demo/test-email">
        Write your own enquiry <ArrowRight size={16} />
      </Link>
    </ReviewDesk>
  );
}

export function LiveReviewQueue() {
  return (
    <>
      <header className="page-heading">
        <div>
          <div className="eyebrow">Live AI · Fictional examples</div>
          <h1>Review queue</h1>
          <p>
            Choose a fictional enquiry to see the email and supporting context,
            then generate a fresh AI response to review.
          </p>
        </div>
      </header>
      <div className="owner-overview">
        <div className="panel live-queue-panel">
          <LiveReviewCases />
        </div>
        <aside className="owner-resources">
          <div className="studio-photo" />
          <section className="panel record-card">
            <h2>More ways to review</h2>
            <Link to="/demo/test-email">
              Write your own enquiry <ArrowRight size={15} />
            </Link>
            <Link to="/demo/reviews?mode=recorded">
              Browse recorded examples <ArrowRight size={15} />
            </Link>
          </section>
        </aside>
      </div>
    </>
  );
}

function LiveReviewCases() {
  return (
    <div className="run-list">
      {cases.map((item) => (
        <Link
          className="run-row"
          key={item.scenario}
          to={`/demo/reviews/live-${item.scenario}`}
        >
          <span className="avatar">
            {item.name
              .split(" ")
              .map((part) => part[0])
              .join("")}
          </span>
          <div className="run-person">
            <strong>{item.subject}</strong>
            <span className="case-description">{item.description}</span>
            <IntentBadges routing={{ intents: [item.intent] }} />
          </div>
          <span className="run-meta live-case-date">
            <time dateTime={item.received}>
              {formatReceived(item.received)}
            </time>
          </span>
        </Link>
      ))}
    </div>
  );
}

export function LiveReviewDetail({
  scenario,
}: {
  scenario: PublicDemoScenario;
}) {
  const item = cases.find((entry) => entry.scenario === scenario)!;
  const live = useLiveDemo(scenario);
  const formatTime = (date: string) =>
    new Intl.DateTimeFormat("en-AU", {
      hour: "numeric",
      minute: "2-digit",
      timeZone: "Australia/Melbourne",
    }).format(new Date(date));
  const student = examples.students.find((row) => row.email === item.email);
  const showInspector = useReviewInspector();
  return (
    <ReviewDesk
      inbox={<DemoInbox scenario={scenario} />}
      context={
        <>
          {showInspector && <DemoProposal live={live} />}
          {student && <RecordCard student={student} base="/demo" />}
          <section className="panel record-card">
            <h2>Studio resources</h2>
            <Link className="inline-link" to="/demo/timetable">
              Timetable <ArrowRight size={15} />
            </Link>
            <Link className="inline-link" to="/demo/knowledge/documents">
              Studio documents <ArrowRight size={15} />
            </Link>
          </section>
        </>
      }
    >
      <div className="page-heading live-subject">
        <header className="review-subject">
          <h1>{item.subject}</h1>
          <IntentBadges routing={{ intents: [item.intent] }} />
        </header>
        <div className="review-request">
          <div className="message-meta">
            <span className="avatar" aria-hidden="true">
              {item.name
                .split(" ")
                .map((part) => part[0])
                .join("")}
            </span>
            <div>
              <strong>{item.name}</strong>
              <span className="review-email-address">
                <span className="sr-only">From </span>
                {item.email}
              </span>
            </div>
            <small>
              <time dateTime={item.received}>
                {formatReceived(item.received)}
              </time>
            </small>
          </div>
        </div>
      </div>
      <div className="review-flow live-flow">
        {live.messages ? (
          <StudentEmailCard
            name={item.name}
            messages={live.messages.map((message) => ({
              body: message.body,
              dateTime: message.occurred_at,
              time: formatTime(message.occurred_at),
            }))}
          />
        ) : (
          <p role={live.error ? "alert" : "status"}>
            {live.error || "Loading the example email…"}
          </p>
        )}
        <aside className="demo-limit" aria-label="Live demo limits">
          <strong>Live AI · Fictional enquiry</strong>{" "}
          <span>Hosted demos share 20 live runs per day.</span>{" "}
          <span>Drafts and results disappear when you leave or refresh.</span>{" "}
          <span>
            Approval is simulated: no email is sent and no studio records are
            changed.
          </span>
        </aside>
        <DemoResponse live={live} proposalInInspector={showInspector} />
      </div>
    </ReviewDesk>
  );
}
