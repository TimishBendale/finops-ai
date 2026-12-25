"""Unicode fonts for PDF documents.

All fonts are bundled and embedded (only the glyphs used), so a document looks
the same in every viewer. DejaVu Sans covers Latin, Greek, Cyrillic and common
symbols; Droid Sans Fallback covers Chinese and Japanese; NanumGothic covers
Korean. Text containing Hindi is set in Hind (Devanagari and Latin) with
HarfBuzz shaping. Right-to-left layout is not supported.
"""

from __future__ import annotations

import re
from itertools import groupby
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

_DIR = Path(__file__).resolve().parents[1] / "assets" / "fonts"
REGULAR, BOLD = "DejaVuSans", "DejaVuSans-Bold"
_HINDI, _HINDI_BOLD = "Hind", "Hind-Bold"
_CJK, _KOREAN = "DroidSansFallbackFull", "NanumGothic"

for _name in (REGULAR, BOLD, _HINDI, _HINDI_BOLD, _CJK, _KOREAN):
    pdfmetrics.registerFont(TTFont(_name, str(_DIR / f"{_name}.ttf")))
pdfmetrics.registerFontFamily(REGULAR, normal=REGULAR, bold=BOLD, italic=REGULAR, boldItalic=BOLD)
pdfmetrics.registerFontFamily(_HINDI, normal=_HINDI, bold=_HINDI_BOLD, italic=_HINDI, boldItalic=_HINDI_BOLD)

_DEVANAGARI = re.compile("[\u0900-\u097f\ua8e0-\ua8ff]")
_HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_CJK_RANGE = re.compile("[\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")


def needs_shaping(text: str) -> bool:
    """Whether glyphs must be reordered and combined to be readable."""
    return bool(_DEVANAGARI.search(text))


def base_font(text: str, bold: bool = False) -> str:
    """Font of the whole paragraph.

    Hindi text uses one font for Latin and Devanagari alike, because shaped text
    comes out garbled where the font changes.
    """
    if needs_shaping(text):
        return _HINDI_BOLD if bold else _HINDI
    return BOLD if bold else REGULAR


def markup(text: str) -> str:
    """Escaped Paragraph markup that switches font for Chinese, Japanese and Korean."""

    def font_of(char: str) -> str | None:
        if _HANGUL.match(char):
            return _KOREAN
        if _CJK_RANGE.match(char):
            return _CJK
        return None

    parts = []
    for font, chars in groupby(text, font_of):
        run = escape("".join(chars))
        parts.append(f'<font name="{font}">{run}</font>' if font else run)
    return "".join(parts).replace("\n", "<br/>")
