import React from "react";
import { Users } from "lucide-react";
import useCountUp from "../lib/useCountUp";

/**
 * "72 students enrolled" — the social-proof line a course carries, the way
 * Coursera shows how many people took it.
 *
 * The number comes from the API (`enrolled_count` on the course) and ticks up
 * from zero on arrival, so it reads as a live tally rather than a static
 * label. Two skins because the courses list sits on cream and the course
 * header sits on maroon: `tone="dark"` lifts it to the deck's bright gold.
 *
 * Renders nothing at all when there is no number yet, rather than flashing a
 * "0 students enrolled" while the request is in flight.
 */
export default function EnrolledCount({ count, tone = "light", className = "", testId }) {
  const total = Number(count);
  const valid = Number.isFinite(total) && total > 0;
  const shown = useCountUp(valid ? total : 0);

  if (!valid) return null;

  return (
    <span
      className={`enrol-pill${tone === "dark" ? " is-dark" : ""}${className ? ` ${className}` : ""}`}
      data-testid={testId}
    >
      <Users size={13} aria-hidden="true" />
      <strong>{shown.toLocaleString("en-IN")}</strong>
      <span>{total === 1 ? "student enrolled" : "students enrolled"}</span>
    </span>
  );
}
