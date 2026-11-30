import React, { useCallback, useEffect, useRef, useState } from "react";

/**
 * The deck's dotted road, stood on its end and run down the side of the page
 * as the scrollbar.
 *
 * The carousel moves along a gold path that bends across the slide with a lit
 * node on it and a "3 / 6" in the corner; scrolling the site now does the same
 * thing. The road meanders gently rather than running dead straight — that
 * bend is what makes it read as a journey instead of a progress bar. Dots
 * behind you are lit, dots ahead are dim, each section has its own stop, and
 * the node carries the number of the section you are in.
 *
 * The dots are real points sampled along the curve rather than a dash pattern,
 * because the node and the section stops have to sit *on* the road wherever it
 * happens to be bending, and `getPointAtLength` is the only thing that knows
 * where that is.
 *
 * Decorative, so it is hidden from assistive tech and takes no pointer events
 * — the browser's own scrolling is untouched. It removes itself on a screen
 * too narrow to spare the margin, and on a page too short to scroll.
 */

const W = 40; // svg width in px; the road wanders inside it
const CX = 20; // its centre line
const AMP = 13; // how far it swings off centre
const SEGS = 5; // how many bends down the viewport
const DOT_GAP = 14; // px between dots along the curve
const TOP = 92; // clear of the fixed navbar
const BOTTOM = 72; // room for the "03 / 07" counter

const pad2 = (n) => String(n).padStart(2, "0");

/** A smooth serpentine from top to bottom, alternating which way it leans. */
function wavePath(h) {
  const step = h / SEGS;
  let d = `M ${CX} 0`;
  for (let i = 0; i < SEGS; i += 1) {
    const dir = i % 2 === 0 ? 1 : -1;
    const y0 = i * step;
    const y1 = y0 + step;
    d += ` C ${CX + dir * AMP} ${y0 + step * 0.35}, ${CX + dir * AMP} ${y1 - step * 0.35}, ${CX} ${y1}`;
  }
  return d;
}

/**
 * Is the page behind the node light or dark? The site alternates maroon and
 * cream bands, and a rail tuned for maroon disappears over cream. Rather than
 * hard-code which sections are which — the admin can add pages — this looks at
 * what is actually painted under the node and measures it.
 */
function isOverLight(y) {
  if (typeof document.elementsFromPoint !== "function") return false;
  const x = Math.max(0, window.innerWidth - 90);

  for (const el of document.elementsFromPoint(x, y) || []) {
    const m = /rgba?\(([^)]+)\)/.exec(window.getComputedStyle(el).backgroundColor);
    if (!m) continue;
    const [r, g, b, a = "1"] = m[1].split(",").map((n) => parseFloat(n));
    if (!a) continue; // fully transparent: keep looking further back
    return (r * 0.299 + g * 0.587 + b * 0.114) / 255 > 0.6;
  }
  return false;
}

export default function ScrollTrack() {
  const [height, setHeight] = useState(0);
  const [dots, setDots] = useState([]);
  const [stops, setStops] = useState([]); // [{ at, x, y }] — at = 0..1
  const [pct, setPct] = useState(0);
  const [active, setActive] = useState(0);
  const [head, setHead] = useState(null); // where the node is, on the curve
  const [live, setLive] = useState(false);
  const [onLight, setOnLight] = useState(false);

  const pathRef = useRef(null);
  const frame = useRef(0);
  // The scroll handler reads these without re-subscribing every time they are
  // re-measured.
  const geom = useRef({ len: 0, stops: [] });

  /**
   * Re-measure everything: how tall the road is, where its dots fall, and
   * where each section sits along it. Sections are placed by their middle, and
   * the scroll position below is read by the middle of the viewport, so a stop
   * lights up exactly as its section fills the screen.
   */
  const measure = useCallback(() => {
    const h = Math.max(120, window.innerHeight - TOP - BOTTOM);
    setHeight(h);

    const docH = document.documentElement.scrollHeight || 1;
    setLive(docH - window.innerHeight > 240);

    const path = pathRef.current;
    if (!path) return;

    const len = path.getTotalLength();
    geom.current.len = len;

    const n = Math.max(2, Math.round(len / DOT_GAP));
    const pts = [];
    for (let i = 0; i <= n; i += 1) {
      const p = path.getPointAtLength((i / n) * len);
      pts.push({ x: p.x, y: p.y, at: i / n });
    }
    setDots(pts);

    const next = Array.from(document.querySelectorAll("main section"))
      .map((el) => (el.getBoundingClientRect().top + window.scrollY + el.offsetHeight / 2) / docH)
      .filter((p) => p > 0.01 && p < 0.99)
      .map((at) => {
        const p = path.getPointAtLength(at * len);
        return { at, x: p.x, y: p.y };
      });

    geom.current.stops = next;
    setStops(next);
  }, []);

  const onScroll = useCallback(() => {
    // Cancel-and-reschedule rather than "skip if one is already pending". A
    // frame requested while the tab is backgrounded can sit unclaimed, and a
    // skip-guard lets that one stale frame wedge every later scroll — the
    // track then stays frozen at the top even after the tab comes back.
    if (frame.current) cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => {
      frame.current = 0;

      const docH = document.documentElement.scrollHeight || 1;
      const p = Math.min(1, Math.max(0, (window.scrollY + window.innerHeight / 2) / docH));
      setPct(p);

      // The section you are "in" is the last stop the node has reached.
      let i = 0;
      geom.current.stops.forEach((s, idx) => {
        if (p >= s.at - 0.02) i = idx + 1;
      });
      setActive(i);

      const path = pathRef.current;
      if (path && geom.current.len) {
        const pt = path.getPointAtLength(p * geom.current.len);
        setHead({ x: pt.x, y: pt.y });
        setOnLight(isOverLight(TOP + pt.y));
      }
    });
  }, []);

  useEffect(() => {
    // The path has to be in the DOM before it can be measured, so the first
    // pass runs after this component's own first paint.
    measure();
    onScroll();

    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", measure);
    // Coming back to a backgrounded tab: catch up on everything missed.
    document.addEventListener("visibilitychange", onScroll);

    // Sections arrive after the content request resolves, and admin edits
    // change their heights, so keep re-measuring as the page settles.
    const ro = new ResizeObserver(() => {
      measure();
      onScroll();
    });
    ro.observe(document.body);

    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", measure);
      document.removeEventListener("visibilitychange", onScroll);
      ro.disconnect();
      if (frame.current) cancelAnimationFrame(frame.current);
    };
  }, [measure, onScroll]);

  const shown = Math.max(1, active || 1);
  const h = height || 400;

  return (
    <div
      className={`scroll-track${onLight ? " on-light" : ""}${live ? "" : " is-idle"}`}
      aria-hidden="true"
      data-testid="scroll-track"
    >
      <svg width={W} height={h} viewBox={`0 0 ${W} ${h}`} focusable="false">
        {/* Never painted — it exists so the dots, stops and node can ask it
            where the road goes. */}
        <path ref={pathRef} d={wavePath(h)} fill="none" stroke="none" />

        {dots.map((d, i) => (
          <circle
            key={i}
            cx={d.x}
            cy={d.y}
            r="1.9"
            className={`st-dot${d.at <= pct ? " is-lit" : ""}`}
          />
        ))}

        {stops.map((s, i) => (
          <circle
            key={`s${i}`}
            cx={s.x}
            cy={s.y}
            r="4.4"
            className={`st-stop${pct >= s.at - 0.02 ? " is-passed" : ""}`}
          />
        ))}
      </svg>

      {head && (
        <span className="st-node" style={{ left: `${head.x}px`, top: `${head.y}px` }}>
          {pad2(shown)}
        </span>
      )}

      {stops.length > 1 && (
        <span className="st-count">
          {pad2(shown)} <i>/</i> {pad2(stops.length)}
        </span>
      )}
    </div>
  );
}
