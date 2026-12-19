import { useEffect, useRef, useState } from "react";
import { BookingProposal } from "./BookingProposal";
import { DraftEmailEditor } from "./DraftEmailEditor";
import { SupportingEvidence } from "./SupportingEvidence";
import { DemoQuestionAnswers } from "./DemoQuestionAnswers";
import { ReviewRequirementBadges } from "./Classification";
import type { useLiveDemo } from "./useLiveDemo";

export function DemoResponse({
  live,
  separateEvidence = false,
  proposalInInspector = false,
  savedAnswers = [],
  answersWereSubmitted = false,
  onAnswers,
  savedEdit,
  onEdit,
  onApproved,
  onClosed,
}: {
  live: ReturnType<typeof useLiveDemo>;
  separateEvidence?: boolean;
  proposalInInspector?: boolean;
  savedAnswers?: string[];
  answersWereSubmitted?: boolean;
  onAnswers?: (answers: string[], submitted: boolean) => void;
  savedEdit?: string | null;
  onEdit?: (body: string | null) => void;
  onApproved?: (
    approval: NonNullable<ReturnType<typeof useLiveDemo>["approval"]>,
    token: string,
  ) => void;
  onClosed?: (token: string) => void;
}) {
  const [teacherAnswers, setTeacherAnswers] = useState<string[]>(savedAnswers);
  const [edited, setEdited] = useState<string | null>(savedEdit ?? null);
  const [answersLocked, setAnswersLocked] = useState(answersWereSubmitted);
  const body = edited ?? live.draft ?? "";
  const booking = live.approval?.booking;
  const approved = Boolean(live.approval);
  const needsTeacherInput = live.reviewRequirements.includes("teacher_input");
  const revisionPending =
    live.busy === "revise" || live.failedStage === "revise";
  const [working, setWorking] = useState(false);
  const [feedback, setFeedback] = useState("");
  const generating = useRef(false);
  const retryRegeneration = useRef(false);
  const questionsAnswered = live.missingInformation.every((_, index) =>
    teacherAnswers[index]?.trim(),
  );
  useEffect(() => {
    if (live.draft && live.missingInformation.length)
      setTeacherAnswers(Array(live.missingInformation.length).fill(""));
  }, [live.revision]);
  async function generate() {
    if (generating.current) return;
    if (
      !separateEvidence &&
      edited?.trim() &&
      !window.confirm(
        "Generating a draft will replace what you wrote. Continue?",
      )
    )
      return;
    generating.current = true;
    setWorking(true);
    try {
      if (!live.evidence) {
        const found = await live.execute("evidence");
        if (!found) return;
      } else if (!questionsAnswered) {
        return;
      }
      setAnswersLocked(true);
      onAnswers?.(teacherAnswers, true);
      const generated = await live.execute(
        "draft",
        live.missingInformation.map((_, index) => teacherAnswers[index]),
      );
      if (generated && !separateEvidence) setEdited(null);
    } finally {
      generating.current = false;
      setWorking(false);
    }
  }
  async function approve() {
    const result = await live.approve(body);
    if (result) onApproved?.(result, live.runToken.current);
  }
  async function applyTeacherAnswers() {
    if (
      !live.missingInformation.some((_, index) =>
        teacherAnswers[index]?.trim(),
      ) &&
      !feedback.trim()
    )
      return;
    if (
      edited !== null &&
      edited !== live.draft &&
      !window.confirm("Updating the draft will replace your edits. Continue?")
    )
      return;
    retryRegeneration.current = false;
    const answers = live.missingInformation.map(
      (_, index) => teacherAnswers[index] || "",
    );
    const result = await live.execute(
      "revise",
      answers,
      feedback.trim() || undefined,
    );
    if (result) {
      setEdited(null);
      setFeedback("");
      onEdit?.(null);
    }
  }
  async function regenerate() {
    if (
      edited !== null &&
      edited !== live.draft &&
      !window.confirm(
        "Regenerating the draft will replace your edits. Continue?",
      )
    )
      return;
    retryRegeneration.current = true;
    const pendingAnswers = live.missingInformation.map(
      (_, index) => teacherAnswers[index] || "",
    );
    const answers = pendingAnswers.some((answer) => answer.trim())
      ? pendingAnswers
      : [];
    const result = await live.execute(
      "revise",
      answers,
      feedback.trim() || undefined,
      true,
    );
    if (result) {
      retryRegeneration.current = false;
      setEdited(null);
      setFeedback("");
      onEdit?.(null);
    }
  }
  async function closeReview() {
    const result = await live.closeReview();
    if (result) onClosed?.(live.runToken.current);
  }
  return (
    <section
      className={separateEvidence ? "panel" : "panel review-main"}
      aria-labelledby="draft-heading"
    >
      <DraftEmailEditor
        headingId="draft-heading"
        inputId={
          separateEvidence ? "walkthrough-response" : "live-review-response"
        }
        value={live.draftPreview || body}
        onChange={(reply) => {
          setEdited(reply);
          onEdit?.(reply);
        }}
        disabled={
          working ||
          Boolean(live.busy) ||
          approved ||
          live.closed ||
          live.bookingProposed ||
          Boolean(live.actionProposal) ||
          (separateEvidence && !live.draft)
        }
        placeholder="Write a response or generate a draft."
        description={
          live.draftPreview
            ? "Draft preview. Review and approval are available after generation finishes."
            : !live.draft
              ? "Generate a response based on the email and available studio information. Review it before approving."
              : undefined
        }
      />
      {!approved && !live.closed && (
        <ReviewRequirementBadges requirements={live.reviewRequirements} />
      )}
      {live.evidence && !live.closed && (!live.draft || needsTeacherInput) && (
        <DemoQuestionAnswers
          questions={live.missingInformation}
          answers={teacherAnswers}
          onChange={(index, answer) => {
            const answers = live.missingInformation.map((_, i) =>
              i === index ? answer : teacherAnswers[i] || "",
            );
            setTeacherAnswers(answers);
            onAnswers?.(answers, false);
          }}
          disabled={
            (!live.draft && answersLocked) || working || revisionPending
          }
        />
      )}
      {!live.draft && (
        <button
          className="button primary live-draft-generate"
          disabled={
            working ||
            Boolean(live.busy) ||
            Boolean(live.evidence && !questionsAnswered)
          }
          onClick={() => void generate()}
        >
          {working || live.busy ? "Generating draft…" : "Generate draft"}
        </button>
      )}
      {(working || live.busy) && (
        <p role="status">
          {live.busy === "evidence"
            ? "Checking relevant studio information…"
            : "Writing your draft…"}
        </p>
      )}
      {live.draft && (
        <>
          <p className="muted">
            {edited === null ? "AI-generated draft" : "AI draft edited"} ·{" "}
            {live.model} · Review before approving
          </p>
          {!proposalInInspector && <DemoProposal live={live} />}
          {live.bookingProposed &&
            !live.actionProposal &&
            !approved &&
            !live.closed && (
              <p className="muted footnote">
                Approval simulates the booking for the verified class in the
                draft.
              </p>
            )}
          {!approved && !live.closed && (
            <>
              <div
                className={separateEvidence ? "demo-revision" : "draft-tools"}
              >
                <button
                  className={
                    separateEvidence ? "button secondary" : "text-button"
                  }
                  disabled={working || Boolean(live.busy) || revisionPending}
                  onClick={() => void regenerate()}
                >
                  Regenerate response
                </button>
                {live.revisionGuidance && (
                  <p className="muted">{live.revisionGuidance}</p>
                )}
              </div>
              <div
                className={
                  separateEvidence ? "demo-revision" : "review-revision"
                }
              >
                <label htmlFor="demo-revision-feedback">
                  <span className={separateEvidence ? undefined : "sr-only"}>
                    Feedback for the draft
                  </span>
                  <textarea
                    id="demo-revision-feedback"
                    value={feedback}
                    onChange={(event) => setFeedback(event.target.value)}
                    rows={separateEvidence ? 3 : 1}
                    placeholder="Feedback for the draft"
                    disabled={working || Boolean(live.busy) || revisionPending}
                  />
                </label>
                <button
                  className="button secondary"
                  disabled={
                    working ||
                    Boolean(live.busy) ||
                    revisionPending ||
                    (!feedback.trim() &&
                      !live.missingInformation.some((_, index) =>
                        teacherAnswers[index]?.trim(),
                      ))
                  }
                  onClick={() => void applyTeacherAnswers()}
                >
                  {working || live.busy === "revise"
                    ? "Updating draft…"
                    : "Update draft"}
                </button>
              </div>
            </>
          )}
          <div
            className={
              separateEvidence ? "demo-review-actions" : "review-actions"
            }
          >
            {!live.closed && (
              <button
                className="button primary"
                disabled={
                  !body.trim() ||
                  approved ||
                  live.closed ||
                  live.missingInformation.length > 0 ||
                  Boolean(feedback.trim()) ||
                  revisionPending ||
                  Boolean(live.busy)
                }
                onClick={() => void approve()}
              >
                {approved
                  ? "Approved"
                  : live.actionProposal?.kind === "absence_notice"
                    ? live.actionProposal.releases_seat
                      ? "Approve and cancel booking"
                      : "Approve and record absence"
                    : live.actionProposal?.kind === "trial_booking"
                      ? "Approve and book trial"
                      : separateEvidence
                        ? "Simulate approval"
                        : "Approve response"}
              </button>
            )}
            {!approved && !live.closed && (
              <button
                className="text-button danger"
                disabled={Boolean(live.busy) || revisionPending}
                onClick={() => void closeReview()}
              >
                Close review
              </button>
            )}
          </div>
          {live.closed && (
            <p className="muted" role="status">
              Review closed. No response or action was saved.
            </p>
          )}
          {approved && !booking && (
            <p className="muted">
              Simulation complete. No email was sent and no studio records were
              changed.
            </p>
          )}
          {booking && (
            <>
              <hr className="live-booking-divider" />
              <section
                className="live-booking-card"
                aria-labelledby="live-booking-heading"
              >
                <div className="live-booking-card-header">
                  <div>
                    <div className="eyebrow">
                      {live.approval?.booking_kind === "trial"
                        ? "TRIAL CLASS"
                        : "MAKEUP CLASS"}
                    </div>
                    <h3 id="live-booking-heading">Booking confirmed</h3>
                  </div>
                  <span className="live-booking-badge">Simulation</span>
                </div>
                <p className="live-booking-class">
                  {booking.session.className}
                </p>
                <dl className="live-booking-facts">
                  <div>
                    <dt>Student</dt>
                    <dd>{booking.student.name}</dd>
                  </div>
                  <div>
                    <dt>Date</dt>
                    <dd>{booking.session.date}</dd>
                  </div>
                  <div>
                    <dt>Time</dt>
                    <dd>{booking.session.time}</dd>
                  </div>
                  <div>
                    <dt>Location</dt>
                    <dd>{booking.session.location}</dd>
                  </div>
                </dl>
                <p className="live-booking-note">
                  Simulated booking only. No place was reserved and no email was
                  sent.
                </p>
              </section>
            </>
          )}
        </>
      )}
      {live.error && (
        <div className="notice error" role="alert">
          <p>{live.error}</p>
          <button
            className="button secondary"
            disabled={working || Boolean(live.busy)}
            onClick={() =>
              live.failedStage === "revise"
                ? retryRegeneration.current
                  ? void regenerate()
                  : void applyTeacherAnswers()
                : live.failedStage === "close"
                  ? void closeReview()
                  : live.failedStage === "approve"
                    ? void approve()
                    : separateEvidence && !live.evidence
                      ? void live.execute("evidence")
                      : void generate()
            }
          >
            Retry
          </button>
        </div>
      )}
      {live.evidence && (
        <SupportingEvidence evidence={live.evidence} showConversationLink />
      )}
    </section>
  );
}

export function DemoProposal({
  live,
}: {
  live: ReturnType<typeof useLiveDemo>;
}) {
  if (!live.draft || !live.actionProposal || live.closed) return null;
  return (
    <>
      <BookingProposal
        kind={live.actionProposal.kind}
        releasesSeat={live.actionProposal.releases_seat}
        booked={Boolean(live.approval)}
        className={live.actionProposal.session.class_name}
        startsAt={live.actionProposal.session.starts_at}
        timezone={live.actionProposal.session.timezone}
        location={live.actionProposal.session.location_name}
      />
      <p className="muted footnote">
        This action is a simulation using fictional records.
      </p>
    </>
  );
}
