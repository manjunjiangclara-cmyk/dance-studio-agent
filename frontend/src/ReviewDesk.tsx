import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import {
  ArrowUpRight,
  GraduationCap,
  Mail,
  Search,
  UserRound,
} from "lucide-react";
import type { Student } from "./types";
const photograph = new URL("./studio.webp", import.meta.url).href;

export interface InboxItem {
  to: string;
  name: string;
  date: string;
  subject: string;
  preview: string;
}

export function Inbox({
  items,
  selected,
  queue,
  title = "Enquiries",
}: {
  items: InboxItem[];
  selected: string;
  queue: string;
  title?: string;
}) {
  const [query, setQuery] = useState("");
  const matches = items.filter((item) =>
    [item.name, item.subject, item.preview]
      .join(" ")
      .toLowerCase()
      .includes(query.trim().toLowerCase()),
  );
  return (
    <aside className="inbox" aria-label={title}>
      <div className="inbox-head">
        <div>
          <h2>{title}</h2>
          <Link to={queue}>View queue</Link>
        </div>
        <label>
          <Search size={17} aria-hidden="true" />
          <input
            type="search"
            aria-label={`Search ${title.toLowerCase()}`}
            placeholder="Search enquiries"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
      </div>
      {matches.map((item) => (
        <Link
          className="mail-row"
          key={item.to}
          to={item.to}
          aria-current={selected === item.to ? "true" : undefined}
        >
          <div>
            <strong>{item.name}</strong>
            <time>{item.date}</time>
          </div>
          <span>{item.subject}</span>
          <small>{item.preview}</small>
        </Link>
      ))}
      {!matches.length && <p role="status">No matching enquiries</p>}
    </aside>
  );
}

export function RecordCard({
  student,
  base,
}: {
  student: Student;
  base: string;
}) {
  return (
    <section className="panel record-card">
      <h2>Student record</h2>
      <p>
        <UserRound size={17} />
        {student.display_name}
      </p>
      <p>
        <Mail size={17} />
        {student.email}
      </p>
      {student.highest_level && (
        <p>
          <GraduationCap size={17} />
          {student.highest_level}
        </p>
      )}
      <Link className="inline-link" to={`${base}/students/${student.id}`}>
        View profile <ArrowUpRight size={15} />
      </Link>
    </section>
  );
}

export function ReviewDesk({
  inbox,
  children,
  context,
  overview = false,
}: {
  inbox: ReactNode;
  children: ReactNode;
  context: ReactNode;
  overview?: boolean;
}) {
  return (
    <div className={`desk${overview ? " desk-overview" : ""}`}>
      {inbox}
      <div className="reading">{children}</div>
      <aside aria-label="Studio context" className="inspector">
        <img src={photograph} alt="" width="900" height="600" />
        {context}
      </aside>
    </div>
  );
}

export function useReviewInspector() {
  // Keep one copy of the proposal directly before approval on stacked layouts.
  const [inspectorQuery] = useState(() =>
    window.matchMedia("(min-width: 1051px)"),
  );
  const [showInspector, setShowInspector] = useState(inspectorQuery.matches);
  useEffect(() => {
    const update = () => setShowInspector(inspectorQuery.matches);
    inspectorQuery.addEventListener("change", update);
    update();
    return () => inspectorQuery.removeEventListener("change", update);
  }, [inspectorQuery]);
  return showInspector;
}
