import React from "react";
import { ArrowRight } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { useApp } from "../context/AppContext";
import { LOGO_URL } from "../lib/brand";
import Editable from "./Editable";

/**
 * Paints the headline the way the deck does: white Playfair with one phrase
 * lifted into gold italic, and every word rising into place in turn.
 *
 * The phrase is "next generation" where the admin's wording contains it —
 * that is what the current headline says — and the last two words otherwise,
 * so a future edit still gets an accent instead of a flat line. The wording
 * itself is never touched.
 */
function paintHeadline(text) {
  if (!text) return text;

  const words = text.trim().split(/\s+/);
  const lower = words.map((w) => w.toLowerCase().replace(/[^a-z]/g, ""));

  // Find "next generation" as an adjacent pair.
  let from = -1;
  let count = 0;
  for (let i = 0; i < lower.length - 1; i += 1) {
    if (lower[i] === "next" && lower[i + 1] === "generation") {
      from = i;
      count = 2;
      break;
    }
  }
  if (from === -1) {
    count = Math.min(2, Math.max(1, words.length - 1));
    from = words.length - count;
  }

  return words.map((w, i) => (
    <span
      key={`${w}-${i}`}
      className={`word-rise${i >= from && i < from + count ? " accent-gold" : ""}`}
      style={{ animationDelay: `${Math.min(i * 60, 700)}ms` }}
    >
      {w}
      {i < words.length - 1 ? " " : ""}
    </span>
  ));
}

export default function Hero() {
  const { content, isAdmin } = useApp();
  const navigate = useNavigate();
  const scrollTo = (id) => document.querySelector(id)?.scrollIntoView({ behavior: "smooth" });
  const teamPageVisible = content?.team_page_visible !== false;

  return (
    <section id="home" className="hero-bg pt-24 md:pt-28 pb-20 md:pb-28" data-testid="hero-section">
      <div className="max-container relative grid grid-cols-1 lg:grid-cols-12 gap-10 lg:gap-16 items-center">
        <div className="lg:col-span-7 text-white">
          <span className="label-badge reveal" data-testid="hero-badge">
            <Editable field="hero_label" value={content?.hero_label} />
          </span>

          <Editable
            as="h1"
            field="hero_headline"
            value={content?.hero_headline}
            multiline
            className="mt-6 font-serif font-black text-4xl sm:text-5xl lg:text-6xl xl:text-7xl leading-[1.05] tracking-tight reveal block"
            testId="hero-headline"
            renderValue={(txt) => paintHeadline(txt)}
          />

          <Editable
            as="p"
            field="hero_subtext"
            value={content?.hero_subtext}
            multiline
            className="mt-6 text-base md:text-lg text-white/80 max-w-2xl leading-relaxed reveal block"
            testId="hero-subtext"
          />

          <div className="mt-8 flex flex-wrap gap-3 reveal">
            <button
              className="btn-gold"
              onClick={() => scrollTo("#events")}
              data-testid="hero-events-btn"
            >
              <span>{content?.hero_cta_primary || "Explore Events"}</span> <ArrowRight size={16} />
            </button>
            {false && (teamPageVisible || isAdmin) && (
              <button
                className="btn-outline-light"
                onClick={() => navigate("/our-team")}
                data-testid="hero-story-btn"
              >
                {content?.hero_cta_secondary || "Our Team"}
                {isAdmin && !teamPageVisible && (
                  <span className="ml-1 text-[9px] uppercase tracking-wider text-[var(--scale-gold)]">(hidden)</span>
                )}
              </button>
            )}
          </div>

          <div className="mt-10 flex items-center gap-3 text-xs uppercase tracking-[0.28em] text-white/60 reveal">
            <span className="hr-gold" />
            <Editable field="hero_ticker" value={content?.hero_ticker} />
          </div>
        </div>

        <div className="lg:col-span-5 flex justify-center lg:justify-end">
          <div className="relative reveal logo-halo">
            {/* The deck frames its gold marks in a soft halo rather than a
                hard rule, so the offset border became a glowing ring. */}
            <div className="absolute -inset-4 rounded-[28px] border border-[var(--scl-gold-bright)]/35 pointer-events-none" />
            <img
              src={LOGO_URL}
              alt="SCALE logo: Society of Commerce, Analytics, Leadership and Entrepreneurship"
              width="1254"
              height="1254"
              fetchPriority="high"
              className="relative w-full max-w-md lg:max-w-lg rounded-2xl"
              data-testid="hero-logo-image"
            />
          </div>
        </div>
      </div>
    </section>
  );
}
