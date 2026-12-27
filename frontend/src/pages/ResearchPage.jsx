import React, { useEffect, useState } from "react";
import { Link, Navigate, useLocation } from "react-router-dom";
import { useApp } from "../context/AppContext";
import Editable from "../components/Editable";
import { goldAccent } from "../lib/accent";
import { ArrowUpRight, BookMarked, CheckCircle2, FileText, LineChart, Rocket, UserCheck } from "lucide-react";
import { formsApi } from "../lib/api";
import { toast } from "sonner";
import { Input } from "../components/ui/input";
import { Label } from "../components/ui/label";
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from "../components/ui/select";

/**
 * The SCALE Research Fellowship (/research).
 *
 * Every fact on this page comes from the fellowship carousel deck
 * (SCALE_Research_Fellowship_Carousel.pdf): the three tracks, the four steps,
 * the mentor line and the journal caveat are its wording, condensed. Nothing
 * here claims a date, a cohort size, a fee or a partner, because the deck
 * states none - same rule the rest of the site's copy follows.
 *
 * The headline, intro and button are admin-editable via the Content tab.
 */


/**
 * Copy defaults, mirroring the same fields on the backend's SiteContent model.
 * The frontend and the backend deploy separately, so a browser can be running
 * this page against an API that does not know these fields yet; without a
 * fallback the hero would render empty. Admin edits still win the moment the
 * API has them.
 */
const DEFAULTS = {
  eyebrow: "SCALE Research",
  headline: "Your question, answered with evidence.",
  about:
    "The SCALE Research Fellowship takes a student from a question to a finished research paper. Pick one of three tracks, learn how research is actually done, write your paper with a mentor whose own work is already published, and submit it to a journal with our help.",
  ctaLabel: "Apply to the Fellowship",
  ctaUrl: "#apply",
  // Mirrors SiteContent.research_papers. An admin who deletes every paper
  // saves an empty array, which is truthy, so the list below stays empty -
  // this only stands in while the API has no such field at all.
  papers: [
    {
      title:
        "Disrupting the Kirana: A Literature Review of Predatory Pricing in India\u2019s Quick Commerce Sector and the Limits of Competition Law",
      author: "Veer Singh Sahni",
      track: "B",
      journal: "The Oxford Journal of Student Scholarship",
      url: "https://www.oxfordjss.org/oct-2026-vol-12-issue-7/disrupting-the-kirana-a-literature-review-of-predatory-pricing-in-india\u2019s-quick-commerce-sector-and-the-limits-of-competition-law",
    },
    {
      title:
        "How Much Does the Order Change Between Prejudging and Finals at the Mr. Olympia? Scorecard Evidence From the Men\u2019s Open, 2015\u20132025",
      author: "Veer Singh Sahni",
      track: "C",
      journal: "Wharton Sports Analytics Journal",
      url: "https://wsb.wharton.upenn.edu/how-much-does-the-order-change-between-prejudging-and-finals-at-the-mr-olympia-scorecard-evidence-from-the-mens-open-2015-2025/",
    },
  ],
};

/** The three tracks, from the deck. One paper, one track. */
const TRACKS = [
  { key: "A", icon: Rocket, title: "Entrepreneurship & Business", desc: "How ventures start, compete and grow." },
  { key: "B", icon: LineChart, title: "Economics", desc: "How markets, firms and governments make choices." },
  { key: "C", icon: FileText, title: "Econometrics", desc: "How data tests what we think is true." },
];

/** From a question to a paper - the deck's four steps. */
const STEPS = [
  { n: "01", title: "Pick your track", desc: "Business, Economics or Econometrics." },
  { n: "02", title: "Learn the method", desc: "Live sessions on how research is done." },
  { n: "03", title: "Write your paper", desc: "Question, sources, analysis, findings." },
  { n: "04", title: "Submit to a journal", desc: "We help you edit, format and send it." },
];

export default function ResearchPage() {
  const { content, isAdmin, loading: appLoading } = useApp();
  const { hash } = useLocation();

  // The carousel prints scale-national.com/published, and /published redirects
  // here, so an arrival with that hash has to land on the list rather than at
  // the top of the page.
  //
  // It cannot be done once on mount: the hero's copy arrives with the content
  // fetch, so the page is still growing when the first frame paints and an
  // early scroll lands in the wrong place. Re-running once loading finishes
  // (and one frame later) puts it where the section actually ends up.
  useEffect(() => {
    if (hash !== "#published" || appLoading) return undefined;
    const jump = () => document.getElementById("published")?.scrollIntoView({ behavior: "smooth", block: "start" });
    const frame = requestAnimationFrame(jump);
    const settle = setTimeout(jump, 250);
    return () => { cancelAnimationFrame(frame); clearTimeout(settle); };
  }, [hash, appLoading]);

  // Admins can still reach the page (to review/un-hide it); everyone else is
  // bounced home once we know the page has been hidden via the Content tab.
  if (!appLoading && content && content.research_page_visible === false && !isAdmin) {
    return <Navigate to="/" replace />;
  }

  const eyebrow = content?.research_eyebrow || DEFAULTS.eyebrow;
  const headline = content?.research_headline || DEFAULTS.headline;
  const about = content?.research_about || DEFAULTS.about;
  const ctaLabel = content?.research_cta_label || DEFAULTS.ctaLabel;
  const ctaUrl = content?.research_cta_url || DEFAULTS.ctaUrl;
  const ctaIsAnchor = ctaUrl.startsWith("#");
  const ctaIsInternal = ctaUrl.startsWith("/");

  return (
    <div className="min-h-screen bg-[var(--scale-offwhite)] pt-20" data-testid="research-page">
      <section className="dark-red-section py-12 md:py-20">
        <div className="max-container relative">
          <div className="max-w-3xl">
            <Editable as="div" field="research_eyebrow" value={eyebrow} className="eyebrow-gold block" />
            <Editable
              as="h1"
              field="research_headline"
              value={headline}
              multiline
              className="font-serif font-black text-4xl md:text-6xl text-white leading-[1.05] block mt-2"
              renderValue={(txt) => goldAccent(txt, 2)}
            />
            <Editable
              as="p"
              field="research_about"
              value={about}
              multiline
              className="mt-6 max-w-2xl text-white/80 leading-relaxed block"
            />
            <div className="mt-8 flex flex-wrap items-center gap-4">
              {ctaIsAnchor ? (
                <a
                  href={ctaUrl}
                  className="btn-gold text-sm"
                  data-testid="research-cta"
                  onClick={(e) => {
                    e.preventDefault();
                    document.getElementById(ctaUrl.slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" });
                  }}
                >
                  {ctaLabel}
                </a>
              ) : ctaIsInternal ? (
                <Link to={ctaUrl} className="btn-gold text-sm" data-testid="research-cta">{ctaLabel}</Link>
              ) : (
                <a href={ctaUrl} target="_blank" rel="noreferrer" className="btn-gold text-sm" data-testid="research-cta">{ctaLabel}</a>
              )}
              <span className="text-xs tracking-[0.2em] uppercase text-white/55">
                Online · Classes 9–12 · Three tracks
              </span>
            </div>
          </div>
        </div>
      </section>

      <section className="py-14 md:py-20">
        <div className="max-container">
          <span className="eyebrow block">Three tracks</span>
          <h2 className="font-serif font-black text-2xl md:text-4xl">
            Three tracks. <span className="accent-gold on-light">One paper.</span>
          </h2>
          <p className="mt-3 text-black/65 max-w-xl">Pick the field you want to write in.</p>

          <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-5">
            {TRACKS.map(({ key, icon: Icon, title, desc }) => (
              <div key={key} className="glow-card reveal" data-testid={`research-track-${key}`}>
                <div className="flex items-center gap-2 text-[10px] tracking-[0.28em] uppercase text-[var(--scale-crimson)] font-bold">
                  <Icon size={14} /> Track {key}
                </div>
                <h3 className="font-serif font-black text-lg mt-2 mb-1.5">{title}</h3>
                <p className="text-sm text-black/65 leading-relaxed">{desc}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="dark-red-section py-14 md:py-20">
        <div className="max-container relative">
          <div className="slide-rail reveal mb-10">
            <span>SCALE Research</span>
            <span className="rail-index">How it works</span>
          </div>
          <h2 className="font-serif font-black text-3xl md:text-5xl text-white leading-tight max-w-2xl">
            From a question <span className="accent-gold">to a paper.</span>
          </h2>
          <div className="mt-10 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4 md:gap-5">
            {STEPS.map((s) => (
              <div key={s.n} className="pillar-card reveal" data-testid={`research-step-${s.n}`}>
                <div className="num-node mb-4">{s.n}</div>
                <h3 className="font-serif font-black text-xl mb-2 text-white">{s.title}</h3>
                <p className="text-white/75 leading-relaxed text-sm">{s.desc}</p>
              </div>
            ))}
          </div>
        </div>
      </section>

      <section className="py-14 md:py-20">
        <div className="max-container grid grid-cols-1 md:grid-cols-2 gap-6">
          <div className="glow-card reveal">
            <div className="flex items-center gap-2 text-[10px] tracking-[0.28em] uppercase text-[var(--scale-crimson)] font-bold">
              <UserCheck size={14} /> Your mentor
            </div>
            <h3 className="font-serif font-black text-xl md:text-2xl mt-2 mb-2">Guided by someone who's been there.</h3>
            <p className="text-sm text-black/65 leading-relaxed">
              Every Fellow works with a student whose own research is already published — someone who has narrowed a
              question, defended a method and got through review before.
            </p>
          </div>
          <div className="glow-card reveal">
            <div className="flex items-center gap-2 text-[10px] tracking-[0.28em] uppercase text-[var(--scale-crimson)] font-bold">
              <FileText size={14} /> What you leave with
            </div>
            <h3 className="font-serif font-black text-xl md:text-2xl mt-2 mb-2">Not another certificate. Your own research.</h3>
            <p className="text-sm text-black/65 leading-relaxed">
              A paper with your name on it. When a journal accepts a Fellow's paper, it is listed on the SCALE
              published papers page. Publication depends on each journal's own review.
            </p>
          </div>
        </div>
      </section>
      <PublishedPapers papers={content?.research_papers || DEFAULTS.papers} />

      <ApplySection />
    </div>
  );
}

/**
 * "Get published. Get listed." - the deck's published papers page, as a section
 * here so there is one page to send people to. Rows are admin-edited on the
 * content document; a paper that is accepted but not yet online simply has no
 * url and is listed without a link.
 */
function PublishedPapers({ papers }) {
  return (
    <section id="published" className="py-14 md:py-20 scroll-mt-24" data-testid="research-published">
      <div className="max-container">
        <span className="eyebrow block">The published papers page</span>
        <h2 className="font-serif font-black text-2xl md:text-4xl">
          Get published. <span className="accent-gold on-light">Get listed.</span>
        </h2>
        <p className="mt-3 text-black/65 max-w-xl">
          When a journal accepts a Fellow's paper, it is listed here. Publication depends on each journal's own review.
        </p>

        {papers.length === 0 ? (
          <div className="mt-8 border border-dashed border-black/15 rounded-2xl p-10 text-center" data-testid="research-published-empty">
            <span className="num-node mx-auto mb-4"><BookMarked size={18} /></span>
            <p className="text-black/55 text-sm">
              No papers listed yet. The first Fellows' papers will appear here as journals accept them.
            </p>
          </div>
        ) : (
          <ul className="mt-8 grid grid-cols-1 md:grid-cols-2 gap-5" data-testid="research-published-list">
            {papers.map((paper, i) => (
              <li key={`${paper.title}-${i}`} className="glow-card reveal">
                {paper.track && (
                  <div className="text-[10px] tracking-[0.28em] uppercase text-[var(--scale-crimson)] font-bold">
                    Track {paper.track}
                  </div>
                )}
                <h3 className="font-serif font-black text-lg mt-2 mb-1.5">
                  {paper.url ? (
                    <a href={paper.url} target="_blank" rel="noreferrer" className="hover:underline inline-flex items-start gap-1">
                      {paper.title} <ArrowUpRight size={14} className="mt-1 flex-none" />
                    </a>
                  ) : (
                    paper.title
                  )}
                </h3>
                <p className="text-sm text-black/65">
                  {paper.author}
                  {paper.journal ? <span className="text-black/45"> · {paper.journal}</span> : null}
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

/**
 * The application part: SCALE's own form, not an embed, so the responses live
 * in SCALE's own database and show up in the admin area (Fellowship tab, and
 * the submissions list) instead of in a third party's dashboard.
 *
 * Posts to /api/forms/research-fellowship, which stores the row and emails the
 * admin, the same path the contact form takes.
 */
const EMPTY_FORM = { name: "", grade: "", email: "", school: "", location: "", track: "" };

function ApplySection() {
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const pick = (k) => (v) => setForm((f) => ({ ...f, [k]: v }));

  const submit = async (e) => {
    e.preventDefault();
    if (busy) return;
    // Grade and track use the site's dropdown, which is not a native <select>
    // and so is not covered by the browser's own required-field check.
    if (!form.grade || !form.track) {
      toast.error("Please choose your grade and your track.");
      return;
    }
    setBusy(true);
    try {
      await formsApi.researchFellowship(form);
      setForm(EMPTY_FORM);
      setDone(true);
    } catch {
      toast.error("Could not send your application. Please try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section id="apply" className="dark-red-section py-14 md:py-20 scroll-mt-24" data-testid="research-apply">
      <div className="max-container relative">
        <div className="max-w-3xl mx-auto text-center">
          <div className="eyebrow-gold">The SCALE Research Fellowship</div>
          <h2 className="font-serif font-black text-3xl md:text-5xl text-white leading-tight">
            Apply <span className="accent-gold">now.</span>
          </h2>
          <p className="mt-4 text-white/70 text-sm tracking-[0.2em] uppercase">
            Online · Classes 9–12 · Three tracks
          </p>
        </div>

        <div className="max-w-2xl mx-auto mt-10">
          {done ? (
            <div
              className="bg-white text-black p-8 rounded-2xl text-center shadow-[0_30px_70px_-30px_rgba(0,0,0,0.8)]"
              data-testid="research-apply-done"
            >
              <CheckCircle2 size={28} className="mx-auto text-[var(--scale-crimson)]" />
              <h3 className="font-serif font-black text-2xl mt-3">Application received.</h3>
              <p className="text-sm text-black/65 mt-2">
                Thank you. We read every application and will be in touch by email.
              </p>
              <button onClick={() => setDone(false)} className="btn-outline-dark text-xs mt-6">
                Submit another application
              </button>
            </div>
          ) : (
            <form
              onSubmit={submit}
              className="bg-white text-black p-6 md:p-8 grid gap-4 rounded-2xl shadow-[0_30px_70px_-30px_rgba(0,0,0,0.8)]"
              data-testid="research-apply-form"
            >
              <Field label="Full name" req>
                <Input required value={form.name} onChange={set("name")} data-testid="research-field-name" />
              </Field>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field label="Grade" req>
                  <Select value={form.grade} onValueChange={pick("grade")}>
                    <SelectTrigger data-testid="research-field-grade">
                      <SelectValue placeholder="Select your grade" />
                    </SelectTrigger>
                    <SelectContent>
                      {["9", "10", "11", "12"].map((g) => (
                        <SelectItem key={g} value={g}>Class {g}</SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </Field>
                <Field label="Email" req>
                  <Input required type="email" value={form.email} onChange={set("email")} data-testid="research-field-email" />
                </Field>
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <Field label="School" req>
                  <Input required value={form.school} onChange={set("school")} data-testid="research-field-school" />
                </Field>
                <Field label="Location" req>
                  <Input
                    required
                    value={form.location}
                    onChange={set("location")}
                    placeholder="City, country"
                    data-testid="research-field-location"
                  />
                </Field>
              </div>

              <Field label="Track" req>
                <Select value={form.track} onValueChange={pick("track")}>
                  <SelectTrigger data-testid="research-field-track">
                    <SelectValue placeholder="Choose the field you want to write in" />
                  </SelectTrigger>
                  <SelectContent>
                    {TRACKS.map((t) => (
                      <SelectItem key={t.key} value={`${t.key} — ${t.title}`}>
                        Track {t.key} — {t.title}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </Field>

              <button disabled={busy} className="btn-gold justify-center mt-2" data-testid="research-apply-submit">
                {busy ? "Sending…" : "Submit application"}
              </button>
              <p className="text-[11px] text-black/45 text-center">
                Your details go to the SCALE team only, so we can reply about the Fellowship.
              </p>
            </form>
          )}
        </div>
      </div>
    </section>
  );
}

function Field({ label, children, req }) {
  return (
    <div>
      <Label className="text-xs uppercase tracking-wider font-semibold text-black/70">
        {label} {req && <span className="text-[var(--scale-crimson)]">*</span>}
      </Label>
      <div className="mt-1.5">{children}</div>
    </div>
  );
}
