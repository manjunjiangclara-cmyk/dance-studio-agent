import { CalendarDays, MapPin, Check, Clock } from "lucide-react";
import { Link } from "react-router-dom";
import "./booking-proposal.css";
export function BookingProposal({
  booked,
  kind = "makeup_booking",
  releasesSeat = false,
  className,
  startsAt,
  timezone = "Australia/Melbourne",
  location,
  sessionUrl,
}: {
  booked: boolean;
  kind?: "absence_notice" | "trial_booking" | "makeup_booking";
  releasesSeat?: boolean;
  className: string;
  startsAt?: string;
  timezone?: string;
  location?: string;
  sessionUrl?: string;
}) {
  const absence = kind === "absence_notice";
  const headings = {
    absence_notice: {
      pending: releasesSeat
        ? "Proposed booking cancellation"
        : "Proposed absence notice",
      confirmed: releasesSeat ? "Booking cancelled" : "Absence notice recorded",
    },
    trial_booking: {
      pending: "Proposed trial booking",
      confirmed: "Trial booking confirmed",
    },
    makeup_booking: {
      pending: "Proposed class booking",
      confirmed: "Booking confirmed",
    },
  };
  const date = startsAt
    ? new Intl.DateTimeFormat("en-AU", {
        dateStyle: "full",
        timeZone: timezone,
      }).format(new Date(startsAt))
    : "Session unavailable";
  const time = startsAt
    ? new Intl.DateTimeFormat("en-AU", {
        hour: "numeric",
        minute: "2-digit",
        timeZone: timezone,
      }).format(new Date(startsAt))
    : "Time unavailable";
  return (
    <section
      className={`booking-proposal ${booked ? "booking-proposal-confirmed" : ""}`}
      aria-labelledby="booking-proposal-heading"
    >
      <header>
        <h3 id="booking-proposal-heading">
          {headings[kind][booked ? "confirmed" : "pending"]}
        </h3>
        <span className="booking-proposal-badge">
          {booked ? <Check size={14} /> : <Clock size={14} />}{" "}
          {booked
            ? releasesSeat
              ? "Cancelled"
              : absence
                ? "Recorded"
                : "Confirmed"
            : "Awaiting approval"}
        </span>
      </header>
      <h4 className="booking-proposal-class">{className}</h4>
      <dl className="booking-proposal-facts">
        <div>
          <dt>
            <CalendarDays size={15} /> Date
          </dt>
          <dd>{date}</dd>
        </div>
        <div>
          <dt>
            <Clock size={15} /> Time
          </dt>
          <dd>
            {time}
            <small>{timezone}</small>
          </dd>
        </div>
        <div>
          <dt>
            <MapPin size={15} /> Location
          </dt>
          <dd>{location || "Location unavailable"}</dd>
        </div>
      </dl>
      {!booked && (
        <div className="booking-proposal-note">
          <strong>
            {releasesSeat
              ? "Release this place"
              : absence
                ? "Record the notice"
                : "No place reserved yet"}
          </strong>
          <p>
            {releasesSeat
              ? "Approval cancels the student's booking for this session and records the notice."
              : absence
                ? "Approval records the student's notice for this session."
                : "Approval books this exact session after a fresh capacity check. Ask for a revision to change the session."}
          </p>
        </div>
      )}
      {sessionUrl && (
        <Link className="inline-link" to={sessionUrl}>
          View session students
        </Link>
      )}
    </section>
  );
}
