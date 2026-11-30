/**
 * Scroll-triggered reveals.
 *
 * Every `.reveal` element on the site used to animate the moment it mounted,
 * which meant the whole page played its entrance while the visitor was still
 * looking at the hero — by the time they scrolled down, everything had already
 * finished moving. This watches them instead and plays each one as it comes
 * into view, with a small stagger between siblings so a row of cards arrives
 * one after another rather than all at once.
 *
 * Failure is designed to be invisible:
 *   - the "hide until seen" CSS is gated behind `html.js-reveal`, which only
 *     this file adds, so if the bundle never runs the old mount animation
 *     still plays and nothing is hidden;
 *   - if IntersectionObserver is missing or the page is restored mid-scroll,
 *     a timer reveals everything;
 *   - `prefers-reduced-motion` skips the whole thing.
 */

const SEEN = "is-in";
const MAX_STAGGER_MS = 360;
const STEP_MS = 70;
const FAILSAFE_MS = 2500;

let started = false;

function revealAll() {
  document.querySelectorAll(".reveal").forEach((el) => el.classList.add(SEEN));
}

export function initReveal() {
  if (started || typeof window === "undefined") return;
  started = true;

  const reduce =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  if (reduce || !("IntersectionObserver" in window)) {
    revealAll();
    return;
  }

  document.documentElement.classList.add("js-reveal");

  const observer = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const el = entry.target;

        // Stagger against the element's own siblings, so a grid of cards
        // cascades instead of snapping in as one block.
        const siblings = el.parentElement
          ? Array.from(el.parentElement.children).filter((n) => n.classList.contains("reveal"))
          : [];
        const i = Math.max(0, siblings.indexOf(el));
        el.style.animationDelay = `${Math.min(i * STEP_MS, MAX_STAGGER_MS)}ms`;

        el.classList.add(SEEN);
        observer.unobserve(el);
      });
    },
    // Start a little before the element's top edge arrives, so the motion is
    // finishing as it reaches comfortable reading height.
    { rootMargin: "0px 0px -8% 0px", threshold: 0.08 }
  );

  const watch = (root) => {
    const nodes =
      root.nodeType === 1 && root.classList && root.classList.contains("reveal")
        ? [root, ...root.querySelectorAll(".reveal")]
        : root.querySelectorAll
        ? Array.from(root.querySelectorAll(".reveal"))
        : [];
    nodes.forEach((el) => {
      if (!el.classList.contains(SEEN)) observer.observe(el);
    });
  };

  watch(document);

  // Routes render after this runs, and admin edits add nodes at any time.
  new MutationObserver((records) => {
    records.forEach((r) => r.addedNodes.forEach((n) => n.nodeType === 1 && watch(n)));
  }).observe(document.body, { childList: true, subtree: true });

  // Last resort. If nothing at all has been revealed a few seconds in, the
  // observer is not doing its job (or the page has no scroll), so show
  // everything rather than leave a blank page. If it has fired even once it
  // is working, and the rest stay hidden until they are actually scrolled to.
  window.setTimeout(() => {
    if (!document.querySelector(`.reveal.${SEEN}`)) revealAll();
  }, FAILSAFE_MS);
}
