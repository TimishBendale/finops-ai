"""Non-Latin text in PDF documents.

Rendering was checked by eye; these tests guard font choice, embedding and the
text that PDF readers can extract.
"""

import io

import pytest
from pypdf import PdfReader

from backend.app.services.export_service import to_pdf
from backend.app.services.pdf_fonts import base_font, markup
from backend.app.services.report_service import Column, Report

NAMES = ["Zoë Łukasz", "Αθηνά", "Дмитрий", "北京科技", "株式会社さくら", "서울 무역", "₹1,200 <b>&"]


def test_text_in_many_scripts_is_extractable_and_fonts_are_embedded():
    report = Report("Check", "Org", "INR", [Column("n", "Name")], [{"n": name} for name in [*NAMES, "हिन्दी"]])
    page = PdfReader(io.BytesIO(to_pdf(report))).pages[0]
    text = page.extract_text()
    for name in NAMES:
        assert name in text
    fonts = [font.get_object() for font in page["/Resources"]["/Font"].values()]
    used = [str(font["/BaseFont"]) for font in fonts]
    for family in ("DejaVuSans", "DroidSansFallback", "Nanum", "Hind"):
        assert any(family in name for name in used), family
    # Every TrueType font carries its glyphs, so no viewer needs fonts installed.
    for font in fonts:
        if font["/Subtype"] == "/TrueType":
            assert "/FontFile2" in font["/FontDescriptor"]


@pytest.mark.parametrize(
    ("text", "bold", "expected"),
    [("Acme", False, "DejaVuSans"), ("Acme", True, "DejaVuSans-Bold"), ("प्रिया Ltd", False, "Hind")],
)
def test_paragraph_font(text, bold, expected):
    assert base_font(text, bold) == expected


def test_markup_escapes_and_switches_only_for_cjk():
    assert markup("a<b>\nc") == "a&lt;b&gt;<br/>c"
    assert markup("x 中 서") == 'x <font name="DroidSansFallbackFull">中</font> <font name="NanumGothic">서</font>'
