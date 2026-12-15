import React, { useEffect, useRef } from "react";
import { Navigate } from "react-router-dom";
import { useApp } from "../context/AppContext";
import Editable from "../components/Editable";
import { goldAccent } from "../lib/accent";
import { Globe2, MapPin, Users } from "lucide-react";

/**
 * Membership application page (/apply).
 *
 * The form itself is a Tally form, embedded as an iframe. Tally's own widget
 * script is what makes `dynamicHeight=1` work: the iframe posts its content
 * height out and the script resizes the frame, so the form never gets its own
 * inner scrollbar. We load that script once, on mount.
 *
 * The iframe carries `data-tally-src` rather than `src`, which is how Tally's
 * script finds frames it owns. If the script cannot load (blocked, offline),
 * the effect falls back to setting `src` directly: the form still works, it
 * just keeps the fixed fallback height below instead of growing.
 */
const TALLY_FORM_SRC =
  "https://tally.so/embed/9NdL2E?alignLeft=1&hideTitle=1&transparentBackground=1&dynamicHeight=1";
const TALLY_SCRIPT_SRC = "https://tally.so/widgets/embed.js";

/**
 * The tracks the Tally form asks about. Shown so an applicant knows what they
 * are applying for before they start filling the form in. Keep in step with
 * the role options in the form itself.
 */
const TRACKS = [
  { icon: MapPin, label: "Role 01", title: "Chapter Heads: India", desc: "Start and run a SCALE chapter at your school or in your city." },
  { icon: Globe2, label: "Role 02", title: "Chapter Heads: Worldwide", desc: "Take SCALE to a school or city outside India and build the chapter there." },
  { icon: Users, label: "Role 03", title: "Volunteers", desc: "Teach SCALE's Community sessions at the schools and NGOs we work with." },
];

export default function ApplyPage() {
  const { content, isAdmin, loading: appLoading } = useApp();
  const frameRef = useRef(null);

  useEffect(() => {
    const frame = frameRef.current;
    if (!frame) return undefined;

    // Point the frame at the form ourselves. Used when Tally's script is
    // unavailable, so the form still loads (at the fixed height below).
    const loadDirectly = () => { if (!frame.src) frame.src = frame.dataset.tallySrc; };

    const onReady = () => {
      if (window.Tally) window.Tally.loadEmbeds();
      else loadDirectly();
    };
    const onError = () => loadDirectly();

    // The script may already be on the page from an earlier visit in this
    // session: React Router keeps the document alive between routes.
    if (window.Tally) { onReady(); return undefined; }

    let script = document.querySelector(`script[src="${TALLY_SCRIPT_SRC}"]`);
    if (!script) {
      script = document.createElement("script");
      script.src = TALLY_SCRIPT_SRC;
      script.async = true;
      document.body.appendChild(script);
    }
    script.addEventListener("load", onReady);
    script.addEventListener("error", onError);

    return () => {
      script.removeEventListener("load", onReady);
      script.removeEventListener("error", onError);
    };
  }, []);

  // Admins can still reach the page (to review/un-hide it); everyone else is
  // bounced home once we know the page has been hidden via the Content tab.
  if (!appLoading && content && content.apply_page_visible === false && !isAdmin) {
    return <Navigate to="/" replace />;
  }

  return (
    <div className="min-h-screen bg-[var(--scale-offwhite)] pt-20" data-testid="apply-page">
      <section className="dark-red-section py-12 md:py-20">
        <div className="max-container">
          <Editable as="div" field="apply_eyebrow" value={content?.apply_eyebrow} className="eyebrow-gold block" />
          <Editable
            as="h1"
            field="apply_headline"
            value={content?.apply_headline}
            multiline
            className="font-serif font-black text-4xl md:text-6xl text-white leading-[1.05] block mt-2"
            renderValue={(txt) => goldAccent(txt, 2)}
          />
          <Editable
            as="p"
            field="apply_about"
            value={content?.apply_about}
            multiline
            className="mt-6 max-w-2xl text-white/80 leading-relaxed block"
          />
        </div>
      </section>

      <section className="py-12 md:py-16">
        <div className="max-container">
          <h2 className="font-serif font-black text-2xl md:text-3xl mb-6">
            What you can <span className="accent-gold on-light">apply for</span>
          </h2>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
            {TRACKS.map(({ icon: Icon, label, title, desc }) => (
              <div key={title} className="glow-card reveal" data-testid={`apply-track-${label.toLowerCase().replace(" ", "-")}`}>
                <div className="flex items-center gap-2 text-[10px] tracking-[0.28em] uppercase text-[var(--scale-crimson)] font-bold">
                  <Icon size={14} /> {label}
                </div>
                <h3 className="font-serif font-black text-lg mt-2 mb-1.5">{title}</h3>
                <p className="text-sm text-black/65 leading-relaxed">{desc}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* The form is embedded with transparentBackground=1, and its own theme
          is SCALE maroon with white and gold type - so it has to sit on a dark
          panel or the labels disappear. This is the same maroon field the hero
          and the home page's dark sections use. */}
      <section className="dark-red-section pb-14 md:pb-20 pt-12 md:pt-16">
        <div className="max-container relative">
          <div className="max-w-3xl mx-auto">
            <div className="eyebrow-gold">Application form</div>
            <iframe
              ref={frameRef}
              data-tally-src={TALLY_FORM_SRC}
              loading="lazy"
              width="100%"
              height="900"
              frameBorder="0"
              marginHeight="0"
              marginWidth="0"
              title="SCALE membership application"
              className="w-full block"
              data-testid="apply-tally-embed"
            />
            <p className="text-xs text-white/60 mt-4">
              Form not loading?{" "}
              <a
                href="https://tally.so/r/9NdL2E"
                target="_blank"
                rel="noreferrer"
                className="underline text-[var(--scl-gold-bright)]"
              >
                Open it in a new tab
              </a>
              .
            </p>
          </div>
        </div>
      </section>
    </div>
  );
}
