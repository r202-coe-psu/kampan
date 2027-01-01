"""แบบฟอร์มเปล่าของเอกสารเบิก: PDF ที่วาดด้วยโค้ด และต้นฉบับ Word ที่ลบค่าตัวอย่างออก"""

import io
import zipfile

import pytest
from lxml import etree
from PyPDF2 import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

from kampan.utils import car_reservation_finance_docx as docx_forms
from kampan.utils import car_reservation_finance_forms as forms
from kampan.utils.thai_pdf import draw_text, shape

W = docx_forms.W
pytestmark = pytest.mark.usefixtures("app")


@pytest.mark.parametrize("name", ["travel_expense", "allowance"])
def test_the_stray_word_before_the_finance_check_paragraph_is_removed(name):
    with zipfile.ZipFile(docx_forms.FINANCE_DIR / f"source/{name}.docx") as docx:
        root = etree.fromstring(docx.read("word/document.xml"))
    docx_forms.blank_samples(root)
    texts = [docx_forms.paragraph_text(p).strip() for p in root.iter(W + "p")]
    assert [t for t in texts if "ตรวจสอบหลักฐาน" in t] == ["ได้ตรวจสอบหลักฐานการเบิกจ่ายเงินที่แนบ"]


@pytest.mark.parametrize("doc, pages", [("travel", 3), ("allowance", 2)])
def test_blank_forms_are_letter_pages_with_embedded_fonts(doc, pages):
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(forms.PAGE_WIDTH, forms.PAGE_HEIGHT))
    for index in range(len(forms.PAGES[doc])):
        forms.draw_page(pdf, doc, index)
        pdf.showPage()
    pdf.save()
    reader = PdfReader(buffer)
    assert len(reader.pages) == pages
    for page in reader.pages:
        assert tuple(page.mediabox[2:]) == (612, 792)
        fonts = [font.get_object() for font in page["/Resources"]["/Font"].values()]
        thai = [font for font in fonts if "Sarabun" in font["/BaseFont"]]
        assert thai and all("/FontFile2" in font["/FontDescriptor"] for font in thai)


@pytest.mark.parametrize(
    "text, shaped",
    [
        ("ที่", "ที่"),  # วรรณยุกต์เหนือสระบน: ตำแหน่งสูงตามปกติ
        ("ค่า", "ค\uf70aา"),
        ("ผู้", "ผ\u0e39\uf70b"),
        ("ปี", "ป\uf702"),
        ("ฟ้า", "ฟ\uf706า"),
        ("ปั้น", "ป\uf710\uf714น"),
        ("น้ำ", "นํ้า"),
        ("ญาติ", "ญาติ"),
        ("ฐุ", "\uf700ุ"),
        ("TG 260", "TG 260"),
    ],
)
def test_thai_marks_use_the_shifted_glyphs_of_the_font(text, shaped):
    assert shape(text) == shaped


def test_the_original_text_can_be_copied_from_the_pdf():
    forms.register_fonts()
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pageCompression=0)
    draw_text(pdf, 10, 10, "ค่า", forms.FONT_NAME, 16)
    pdf.save()
    assert b"/ActualText<FEFF0E040E480E32>" in buffer.getvalue()
    assert stringWidth(shape("ค่าน้ำ"), forms.FONT_NAME, 16) == stringWidth("ค่าน้ำ", forms.FONT_NAME, 16)
