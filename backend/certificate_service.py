"""Course completion certificate PDF generator.

The certificate is drawn from scratch here rather than overlaid onto a Canva
export. Two reasons:

1. The old design baked the course name into the artwork, so every new course
   needed a new PDF made by hand, and until someone made it the endpoint had
   to return 501 and the learner got nothing. Now a course needs no artwork
   at all — it gets its certificate the moment it exists.
2. The artwork predates the site's current look. This matches it: the deep
   maroon field under a dot grid, Playfair with its last beat in gold italic,
   and the dotted gold road with a lit node on it.

Everything is vector except the logo, so it stays crisp at any zoom and
prints cleanly. The old Canva files are still in assets/ — they are no longer
read, but they are the originals and are left alone.

Fonts come from assets/fonts/, cut to fixed weights by
scripts/build_certificate_fonts.py. PyMuPDF cannot pick a point on a variable
font's axis, so the weights have to exist as separate files.

Page geometry is A4 landscape in PDF points, origin top-left (PyMuPDF's
convention for insert_text / draw_*: y increases downward).
"""
import math
from pathlib import Path

import pymupdf

ASSETS_DIR = Path(__file__).parent / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
LOGO_PATH = ASSETS_DIR / "scale_logo.png"

# Registered name -> file. The short names are what insert_text refers to.
FONTS = {
    "pf-black": FONTS_DIR / "PlayfairDisplay-Black.ttf",
    "pf-black-it": FONTS_DIR / "PlayfairDisplay-BlackItalic.ttf",
    "pf-bold": FONTS_DIR / "PlayfairDisplay-Bold.ttf",
    "pf-italic": FONTS_DIR / "PlayfairDisplay-Italic.ttf",
    "dm": FONTS_DIR / "DMSans-Regular.ttf",
    "dm-med": FONTS_DIR / "DMSans-Medium.ttf",
    "dm-bold": FONTS_DIR / "DMSans-Bold.ttf",
}

# --- Palette, matching the site's carousel language -------------------------
MAROON_DEEP = (0.165, 0.020, 0.063)  # #2A0510
MAROON = (0.290, 0.000, 0.031)  # #4A0008
MAROON_LIFT = (0.420, 0.075, 0.149)  # #6B1326
GOLD = (0.937, 0.682, 0.165)  # #EFAE2A
GOLD_LIGHT = (0.961, 0.784, 0.259)  # #F5C842
CREAM = (0.980, 0.957, 0.929)  # #FAF4ED

# --- Page -------------------------------------------------------------------
PAGE_W = 841.8898
PAGE_H = 595.2756
CX = PAGE_W / 2

FRAME_INSET = 20
DOT_SPACING = 26

# Baselines down the page.
Y_EYEBROW = 76
Y_RULE_TOP = 95
Y_TITLE = 156
Y_CERTIFIES = 196
Y_NAME = 266
Y_NAME_RULE = 286
Y_COMPLETED = 326
Y_COURSE_LABEL = 352
Y_COURSE_TITLE = 388
Y_ROAD = 452
Y_DATE = 524
Y_DATE_RULE = 532
Y_DATE_LABEL = 550

NAME_MAX_WIDTH = 520
NAME_START_SIZE = 46
NAME_MIN_SIZE = 20

COURSE_MAX_WIDTH = 640
COURSE_START_SIZE = 27
COURSE_MIN_SIZE = 15

_font_cache: dict = {}


def _font(name: str) -> "pymupdf.Font":
    """Metrics object for a registered font, loaded once per process."""
    if name not in _font_cache:
        _font_cache[name] = pymupdf.Font(fontfile=str(FONTS[name]))
    return _font_cache[name]


def assets_ready() -> bool:
    """Are the font and logo files actually on disk?

    This replaces the old per-course `has_template`. Certificates are no
    longer tied to hand-made artwork, so there is nothing course-specific
    left to check — this is False only on a deployment that shipped without
    assets/, never because of which course was asked for.
    """
    return all(p.exists() for p in FONTS.values()) and LOGO_PATH.exists()


# --- Drawing helpers --------------------------------------------------------


def _text_width(name: str, text: str, size: float) -> float:
    return _font(name).text_length(text, fontsize=size)


def _fit_size(name: str, text: str, max_width: float, start: int, minimum: int) -> int:
    size = start
    while size > minimum and _text_width(name, text, size) > max_width:
        size -= 1
    return size


def _centered(page, text, y, name, size, color, cx=CX, alpha=1.0):
    """Draws `text` centred on `cx`, and returns the width it took."""
    w = _text_width(name, text, size)
    page.insert_text(
        (cx - w / 2, y), text,
        fontsize=size, fontname=name, fontfile=str(FONTS[name]),
        color=color, fill_opacity=alpha,
    )
    return w


def _tracked(page, text, y, name, size, color, tracking, cx=CX, alpha=1.0):
    """Letterspaced centred text.

    PDF text has no tracking, and PyMuPDF offers none, so the wide-set small
    caps the deck uses for its labels have to be drawn a character at a time.
    """
    font = _font(name)
    widths = [font.text_length(c, fontsize=size) for c in text]
    total = sum(widths) + tracking * max(0, len(text) - 1)

    x = cx - total / 2
    for ch, w in zip(text, widths):
        if ch != " ":
            page.insert_text(
                (x, y), ch,
                fontsize=size, fontname=name, fontfile=str(FONTS[name]),
                color=color, fill_opacity=alpha,
            )
        x += w + tracking
    return total


def _glow(page, center, radius, color, steps=44, alpha=0.022):
    """A soft radial wash, built by stacking translucent circles.

    PDF has real gradients, but PyMuPDF does not expose them. Stacking does
    the job: the middle is covered by every circle and the rim by one, which
    is the falloff we want, and at this opacity the banding is invisible.
    """
    for i in range(steps, 0, -1):
        page.draw_circle(center, radius * i / steps, color=None, fill=color,
                         fill_opacity=alpha, width=0)


def _background(page):
    """Maroon field, warm lift behind the middle, dot grid, gold frame."""
    rect = pymupdf.Rect(0, 0, PAGE_W, PAGE_H)
    page.draw_rect(rect, color=None, fill=MAROON_DEEP, width=0)

    # Vertical gradient, deep at the edges and warmer across the middle.
    bands = 120
    for i in range(bands):
        t = i / (bands - 1)
        # 0 at top, 1 at the middle, 0 again at the bottom
        k = 1 - abs(t - 0.5) * 2
        col = tuple(MAROON_DEEP[c] + (MAROON[c] - MAROON_DEEP[c]) * k for c in range(3))
        y0 = t * PAGE_H
        page.draw_rect(pymupdf.Rect(0, y0, PAGE_W, y0 + PAGE_H / bands + 1),
                       color=None, fill=col, width=0)

    _glow(page, (CX, 250), 430, MAROON_LIFT, steps=40, alpha=0.020)
    _glow(page, (700, 70), 300, GOLD, steps=34, alpha=0.006)

    # Dot grid — the texture that makes the deck's slides look printed.
    y = DOT_SPACING
    while y < PAGE_H:
        x = DOT_SPACING
        while x < PAGE_W:
            page.draw_circle((x, y), 0.85, color=None, fill=CREAM,
                             fill_opacity=0.045, width=0)
            x += DOT_SPACING
        y += DOT_SPACING

    # Double gold frame.
    page.draw_rect(pymupdf.Rect(FRAME_INSET, FRAME_INSET,
                                PAGE_W - FRAME_INSET, PAGE_H - FRAME_INSET),
                   color=GOLD, width=1.1, stroke_opacity=0.75)
    page.draw_rect(pymupdf.Rect(FRAME_INSET + 6, FRAME_INSET + 6,
                                PAGE_W - FRAME_INSET - 6, PAGE_H - FRAME_INSET - 6),
                   color=GOLD, width=0.5, stroke_opacity=0.35)

    for x, y in ((FRAME_INSET, FRAME_INSET), (PAGE_W - FRAME_INSET, FRAME_INSET),
                 (FRAME_INSET, PAGE_H - FRAME_INSET),
                 (PAGE_W - FRAME_INSET, PAGE_H - FRAME_INSET)):
        _diamond(page, x, y, 5.5, GOLD)


def _diamond(page, cx, cy, r, color, alpha=1.0):
    page.draw_polyline([(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy), (cx, cy - r)],
                       color=None, fill=color, fill_opacity=alpha, width=0)


def _divider(page, y, half=96):
    """A rule either side of a small diamond, as on the deck's slide heads."""
    page.draw_line((CX - half, y), (CX - 14, y), color=GOLD, width=0.7, stroke_opacity=0.55)
    page.draw_line((CX + 14, y), (CX + half, y), color=GOLD, width=0.7, stroke_opacity=0.55)
    _diamond(page, CX, y, 3.2, GOLD, alpha=0.9)


def _road(page, y, span=342, lift=30):
    """The dotted gold road with a lit node, arcing under the content.

    Sampled along a quadratic bezier so the dots sit on the curve rather than
    on a straight line pretending to be one.
    """
    x0, x1 = CX - span, CX + span
    ctrl = (CX, y - lift * 2)
    p0, p2 = (x0, y), (x1, y)

    steps = 86
    for i in range(steps + 1):
        t = i / steps
        mt = 1 - t
        x = mt * mt * p0[0] + 2 * mt * t * ctrl[0] + t * t * p2[0]
        py = mt * mt * p0[1] + 2 * mt * t * ctrl[1] + t * t * p2[1]

        # Thin out and fade towards the ends, so the road arrives and leaves
        # rather than stopping dead.
        edge = min(t, 1 - t) / 0.18
        alpha = 0.95 * min(1.0, edge)
        if alpha <= 0.02:
            continue
        # Leave a gap for the node.
        if abs(x - CX) < 30:
            continue
        page.draw_circle((x, py), 1.9, color=None, fill=GOLD, fill_opacity=alpha, width=0)

    node_y = y - lift
    _glow(page, (CX, node_y), 46, GOLD, steps=22, alpha=0.012)
    page.draw_circle((CX, node_y), 19, color=None, fill=GOLD, fill_opacity=0.18, width=0)
    page.draw_circle((CX, node_y), 13.5, color=None, fill=GOLD_LIGHT, width=0)
    _star(page, CX, node_y, 7.4, MAROON)


def _star(page, cx, cy, r, color):
    pts = []
    for i in range(10):
        ang = -math.pi / 2 + i * math.pi / 5
        rad = r if i % 2 == 0 else r * 0.42
        pts.append((cx + rad * math.cos(ang), cy + rad * math.sin(ang)))
    pts.append(pts[0])
    page.draw_polyline(pts, color=None, fill=color, width=0)


# --- The certificate --------------------------------------------------------


def generate_certificate(
    course_slug: str,
    learner_name: str,
    completed_date_str: str,
    course_title: str = "",
    course_order: int = 1,
) -> bytes:
    """Returns PDF bytes for one learner's certificate.

    `course_title` and `course_order` come straight from the course row, so
    the certificate names the course the learner actually took instead of a
    line of text frozen into a template.
    """
    doc = pymupdf.open()
    page = doc.new_page(width=PAGE_W, height=PAGE_H)

    for name, path in FONTS.items():
        page.insert_font(fontname=name, fontfile=str(path))

    _background(page)

    # --- head ---
    _tracked(page, "SCALE COURSES", Y_EYEBROW, "dm-bold", 9.5, GOLD, 3.4)
    _divider(page, Y_RULE_TOP)

    # "Certificate of Completion" — the last word in gold italic, the deck's
    # headline treatment. Drawn as two runs so the pair can be centred as one.
    head, tail = "Certificate of", "Completion"
    head_w = _text_width("pf-black", head, 40)
    tail_w = _text_width("pf-black-it", tail, 40)
    # Playfair's word space is narrow for display sizes, and an italic that
    # follows an upright 'f' needs a little more room than usual or the two
    # runs read as one word.
    gap = _text_width("pf-black", " ", 40) * 1.15
    x = CX - (head_w + gap + tail_w) / 2
    page.insert_text((x, Y_TITLE), head, fontsize=40, fontname="pf-black",
                     fontfile=str(FONTS["pf-black"]), color=CREAM)
    page.insert_text((x + head_w + gap, Y_TITLE), tail, fontsize=40, fontname="pf-black-it",
                     fontfile=str(FONTS["pf-black-it"]), color=GOLD)

    _tracked(page, "THIS CERTIFIES THAT", Y_CERTIFIES, "dm-med", 9, CREAM, 3.0, alpha=0.62)

    # --- the learner ---
    name = (learner_name or "").strip() or "SCALE Learner"
    name_size = _fit_size("pf-italic", name, NAME_MAX_WIDTH, NAME_START_SIZE, NAME_MIN_SIZE)
    name_w = _centered(page, name, Y_NAME, "pf-italic", name_size, GOLD_LIGHT)

    rule_half = max(130, min(NAME_MAX_WIDTH, name_w + 70) / 2)
    page.draw_line((CX - rule_half, Y_NAME_RULE), (CX + rule_half, Y_NAME_RULE),
                   color=GOLD, width=0.8, stroke_opacity=0.5)

    # --- the course ---
    _centered(page, "has successfully completed all lessons of", Y_COMPLETED,
              "dm", 11.5, CREAM, alpha=0.78)
    _tracked(page, f"COURSE {course_order}", Y_COURSE_LABEL, "dm-bold", 9, GOLD, 3.2)

    title = (course_title or "").strip() or f"SCALE Course {course_order}"
    title_size = _fit_size("pf-bold", title, COURSE_MAX_WIDTH, COURSE_START_SIZE, COURSE_MIN_SIZE)
    _centered(page, title, Y_COURSE_TITLE, "pf-bold", title_size, CREAM)

    _road(page, Y_ROAD)

    # --- foot: the mark on the left, the date on the right ---
    logo_w = 148
    logo_h = logo_w * 392 / 936  # the asset's own aspect
    page.insert_image(
        pymupdf.Rect(66, Y_DATE_RULE - logo_h / 2 - 6, 66 + logo_w,
                     Y_DATE_RULE + logo_h / 2 - 6),
        filename=str(LOGO_PATH), keep_proportion=True,
    )

    date_cx = PAGE_W - 66 - 110
    date = completed_date_str or ""
    date_size = _fit_size("pf-italic", date, 200, 17, 11)
    _centered(page, date, Y_DATE, "pf-italic", date_size, GOLD_LIGHT, cx=date_cx)
    page.draw_line((date_cx - 110, Y_DATE_RULE), (date_cx + 110, Y_DATE_RULE),
                   color=GOLD, width=0.7, stroke_opacity=0.5)
    _tracked(page, "DATE OF COMPLETION", Y_DATE_LABEL, "dm-bold", 7.5, CREAM, 2.6,
             cx=date_cx, alpha=0.6)

    doc.set_metadata({
        "title": f"SCALE Certificate — {title}",
        "author": "SCALE — Society of Commerce, Analytics, Leadership and Entrepreneurship",
        "subject": f"Certificate of completion for {name}",
    })

    # Six full font files would be about 900 KB of a one-page PDF. Subsetting
    # keeps only the glyphs actually drawn, which is a few dozen per face, and
    # takes the file to roughly a tenth of that. The learner's name is drawn
    # before this runs, so its glyphs are included.
    try:
        doc.subset_fonts(fallback=False)
    except Exception:
        # Never fail a learner's download over a size optimisation.
        pass

    out = doc.tobytes(garbage=4, deflate=True)
    doc.close()
    return out
