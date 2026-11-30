"""Builds the static font files the certificate generator draws with.

Run once; the output is committed to backend/assets/fonts/ and the server
never runs this. It exists so the fonts can be rebuilt or extended without
anyone having to remember where they came from.

Why this is needed at all: Google Fonts ships Playfair Display and DM Sans
only as variable fonts now, and PyMuPDF has no way to pick a point on a
variable axis — give it a VF and it draws that font's default instance, which
is Regular for both families. A certificate set entirely in Regular has no
hierarchy, so the weights are cut here instead, with fontTools.

fontTools is a build-time dependency only. It is deliberately NOT in
requirements.txt: nothing at runtime imports it.

    python scripts/build_certificate_fonts.py

Licences: both families are under the SIL Open Font License 1.1, which
permits redistribution of the files and of derivatives such as these static
instances. OFL.txt for each family is written alongside the fonts, as the
licence requires it to travel with them.
"""
import sys
import urllib.request
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ASSETS = Path(__file__).resolve().parent.parent / "assets"
FONTS = ASSETS / "fonts"
RAW = "https://raw.githubusercontent.com/google/fonts/main/ofl"

# family -> (source VF url, licence url, [(output name, axis settings), ...])
FAMILIES = {
    "playfairdisplay": (
        f"{RAW}/playfairdisplay/PlayfairDisplay%5Bwght%5D.ttf",
        f"{RAW}/playfairdisplay/OFL.txt",
        "PlayfairDisplay-OFL.txt",
        # No Regular cut: the certificate sets its upright Playfair at Bold
        # and Black only, and an unused 190 KB font file is just weight.
        [
            ("PlayfairDisplay-Bold.ttf", {"wght": 700}),
            ("PlayfairDisplay-Black.ttf", {"wght": 900}),
        ],
    ),
    # The italic is a separate variable font. 900 is for the gold accent in
    # the title, which has to match the weight of the upright words beside it;
    # 400 is the learner's name, and matches the italic the original Canva
    # artwork used.
    "playfairdisplay-italic": (
        f"{RAW}/playfairdisplay/PlayfairDisplay-Italic%5Bwght%5D.ttf",
        f"{RAW}/playfairdisplay/OFL.txt",
        "PlayfairDisplay-OFL.txt",
        [
            ("PlayfairDisplay-Italic.ttf", {"wght": 400}),
            ("PlayfairDisplay-BlackItalic.ttf", {"wght": 900}),
        ],
    ),
    "dmsans": (
        f"{RAW}/dmsans/DMSans%5Bopsz,wght%5D.ttf",
        f"{RAW}/dmsans/OFL.txt",
        "DMSans-OFL.txt",
        # opsz is pinned to 14pt: the certificate's sans sits between 9 and 13
        # points, which is squarely in that optical size's range.
        [
            ("DMSans-Regular.ttf", {"wght": 400, "opsz": 14}),
            ("DMSans-Medium.ttf", {"wght": 500, "opsz": 14}),
            ("DMSans-Bold.ttf", {"wght": 700, "opsz": 14}),
        ],
    ),
}


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "scale-font-build"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def main() -> int:
    FONTS.mkdir(parents=True, exist_ok=True)

    for family, (vf_url, ofl_url, ofl_name, cuts) in FAMILIES.items():
        print(f"{family}: downloading variable font")
        vf_bytes = fetch(vf_url)

        (FONTS / ofl_name).write_bytes(fetch(ofl_url))

        for out_name, axes in cuts:
            import io

            font = TTFont(io.BytesIO(vf_bytes))
            # `overlap=False` keeps the outlines as the source has them; the
            # default would set the overlap-simple flag, which some renderers
            # read and some ignore, and we do not need it.
            static = instancer.instantiateVariableFont(font, axes, inplace=True, updateFontNames=True)
            out = FONTS / out_name
            static.save(str(out))
            print(f"  {out_name}  {out.stat().st_size // 1024} KB  {axes}")

    print(f"\nWritten to {FONTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
