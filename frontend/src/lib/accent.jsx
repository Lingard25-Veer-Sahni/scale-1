import React from "react";

/**
 * The deck's headline treatment: the line runs in white Playfair and its last
 * beat lands in gold italic — "Read the *case.*", "Build a *deck.*", "Make the
 * *top 10.*". This reproduces it for headings that come out of the CMS, so the
 * wording stays whatever the admin typed and only the painting changes.
 *
 * `words` is how many trailing words to lift. Nothing is lifted from a
 * one-word heading, because a heading entirely in gold italic stops reading as
 * an accent and starts reading as a mistake.
 */
export function goldAccent(text, words = 1) {
  if (!text || typeof text !== "string") return text;

  const parts = text.trim().split(/\s+/);
  if (parts.length <= words) return text;

  const head = parts.slice(0, parts.length - words).join(" ");
  const tail = parts.slice(parts.length - words).join(" ");

  return (
    <>
      {head}{" "}
      <span className="accent-gold">{tail}</span>
    </>
  );
}

/**
 * Splits a heading into words that rise into place one after another. Each
 * word is its own inline-block so the transform does not disturb the line
 * wrapping, and the delay is capped so a long headline still finishes
 * promptly. Pairs with `goldAccent` — pass `accentWords` to tint the tail.
 */
export function riseWords(text, accentWords = 0) {
  if (!text || typeof text !== "string") return text;

  const words = text.trim().split(/\s+/);
  const accentFrom = accentWords > 0 ? words.length - accentWords : Infinity;

  return words.map((w, i) => (
    <span
      key={`${w}-${i}`}
      className={`word-rise${i >= accentFrom ? " accent-gold" : ""}`}
      style={{ animationDelay: `${Math.min(i * 55, 600)}ms` }}
    >
      {w}
      {i < words.length - 1 ? " " : ""}
    </span>
  ));
}
