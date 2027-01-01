"""เอกสารเบิกค่าใช้จ่าย พขร. เป็นไฟล์ Word (.docx) หน้าตาเดียวกับ PDF

เริ่มจาก .docx ต้นฉบับของกองกายภาพ (static/data/car_reservation_finance/source/) ลบค่าตัวอย่างด้วย blank_samples
แล้วเติมค่าลงช่องตารางโดยตรง ช่องตารางมีเส้นประเป็นขอบล่าง ตำแหน่งจึงตรงกับฟอร์มจริง
ส่วน PDF วาดเองทั้งหน้าใน car_reservation_finance_forms ไม่ได้ใช้ไฟล์นี้

หาช่องด้วยข้อความของแถว ไม่ใช้ลำดับ ต้นฉบับมีทุกใบในไฟล์เดียว จึงเติมครบแล้วตัดใบอื่นออก
"""

import copy
import io
import math
import pathlib
import re
import zipfile

from lxml import etree
from reportlab.pdfbase import pdfmetrics

from kampan.utils import car_reservation_finance as finance

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
FINANCE_DIR = (
    pathlib.Path(__file__).resolve().parent.parent / "web/static/data/car_reservation_finance"
)
SOURCE = FINANCE_DIR / "source/travel_expense.docx"

# ---------------------------------------------------------------------------
# ฟอร์มเปล่า: ลบค่าตัวอย่างจากต้นฉบับ
# ---------------------------------------------------------------------------

# ข้อความของ paragraph (รวมทุก run) ที่เป็นค่าตัวอย่างและต้องลบทิ้งให้เหลือช่องว่าง
SAMPLE_PARAGRAPHS = {
    "ชื่อ-สกุล พนักงานขับรถ",
    "นายจิรชัย  ชวดชุม",
    "(บาทถ้วน)",
    "0.0",
    "0.5",
    "150",
    "380",
    "450",
    "830",
    "ประเภท ก",
    "เงินช่วยเหลือค่าอาหาร พขร.",
    "-",
}
# ค่าตัวอย่างที่แทรกอยู่ในบรรทัดที่มีจุดไข่ปลา (ลบเฉพาะ run นั้น เก็บจุดไว้)
SAMPLE_RUNS = {"แปดร้อยสามสิบบาทถ้วน"}
# ต้นฉบับพิมพ์ "ได้" เกินมาหนึ่ง run หน้าย่อหน้า "ได้ตรวจสอบหลักฐาน..." (หน้า 2) ย่อหน้านี้เยื้องเข้า
# คำที่เกินจึงไปโผล่นอกกรอบตาราง: ลบ run แรกของย่อหน้าที่ขึ้นต้นด้วยข้อความเหล่านี้
STRAY_LEADING_RUNS = {"ได้ตรวจสอบหลักฐานการเบิกจ่ายเงินที่แนบ": "ได้"}
# แถวรายการในใบสำคัญรับเงิน (ลบทิ้ง ระบบพิมพ์ใหม่ตามอัตรา x จำนวนวัน)
SAMPLE_PREFIXES = ("เงินช่วยเหลือค่าอาหาร พขร. (",)

# ต้นฉบับไม่ได้ขึ้นหน้าใหม่ตรงๆ (พึ่งการไหลของข้อความ) บังคับขึ้นหน้าใหม่ที่ "-2-" และ "ใบสำคัญรับเงิน"
# ให้ตำแหน่งที่พิมพ์ทับคงที่ และลดขอบกระดาษเล็กน้อยเพราะคำชี้แจงท้ายหน้า 2 ล้นเมื่อเรนเดอร์ด้วย LibreOffice
WORDS_EXTRA_DOTS = 55
PAGE_BREAK_BEFORE = {"-2-", "ใบสำคัญรับเงิน"}
PAGE_MARGIN_TOP = "700"
PAGE_MARGIN_BOTTOM = "400"
RECEIPT_LINES = 11  # บรรทัดในช่องรายการของใบสำคัญรับเงิน (บรรทัดแรกว่าง) สูงเท่าตารางในฟอร์ม PDF
RECEIPT_LINE_HEIGHT = "426"  # twip (21.3pt) เท่าบรรทัดเดี่ยวของตัวอักษร 16pt
RECEIPT_TEXT_INDENT = 993  # ระยะเยื้องซ้าย (twip) ของย่อหน้าเหนือตารางในใบสำคัญรับเงินต้นฉบับ

CHECKED_BOX = ("Wingdings 2", "F052")
EMPTY_BOX = ("Wingdings", "F0A8")


def paragraph_text(paragraph):
    return "".join(t.text or "" for t in paragraph.iter(W + "t"))


def blank_samples(root):
    for paragraph in root.iter(W + "p"):
        text = paragraph_text(paragraph).strip()
        if text in PAGE_BREAK_BEFORE:
            properties = paragraph.find(W + "pPr")
            properties.insert(0, etree.Element(W + "pageBreakBefore"))
        for rest, stray in STRAY_LEADING_RUNS.items():
            first = next(paragraph.iter(W + "t"), None)
            if first is not None and first.text == stray and text[len(stray):].strip() == rest:
                first.text = ""
        if text in SAMPLE_PARAGRAPHS or text.startswith(SAMPLE_PREFIXES):
            for t in paragraph.iter(W + "t"):
                t.text = ""
    for t in root.iter(W + "t"):
        if (t.text or "").strip() in SAMPLE_RUNS:
            t.text = ""
        elif t.text and t.text.strip().endswith(")") and "..." in t.text:
            # จำนวนเงิน (......) ในใบสำคัญรับเงิน: ต่อจุดไข่ปลาให้ยาวพอใส่จำนวนเงินตัวอักษรที่ยาว
            t.text = "." * WORDS_EXTRA_DOTS + t.text
    for sym in root.iter(W + "sym"):
        if sym.get(W + "char") == CHECKED_BOX[1]:
            sym.set(W + "font", EMPTY_BOX[0])
            sym.set(W + "char", EMPTY_BOX[1])
    for margin in root.iter(W + "pgMar"):
        margin.set(W + "top", PAGE_MARGIN_TOP)
        margin.set(W + "bottom", PAGE_MARGIN_BOTTOM)
    center_receipt(root)


def _indent(paragraph, **sides):
    properties = paragraph.find(W + "pPr")
    indent = properties.find(W + "ind")
    if indent is None:
        indent = etree.Element(W + "ind")
        # ลำดับใน pPr ตายตัวตาม schema: ind อยู่ก่อน jc และ rPr
        following = next((e for e in properties if e.tag in (W + "jc", W + "rPr")), None)
        if following is None:
            properties.append(indent)
        else:
            following.addprevious(indent)
    for side, value in sides.items():
        indent.set(W + side, str(value))


def _shift_tabs(paragraph, distance):
    """เลื่อนจุดแท็บของย่อหน้า: ตำแหน่งแท็บวัดจากขอบกระดาษ ไม่ได้เลื่อนตามระยะเยื้อง"""
    for tab in paragraph.iterfind(f"{W}pPr/{W}tabs/{W}tab"):
        tab.set(W + "pos", str(int(tab.get(W + "pos")) + distance))


def _receipt_start(blocks):
    """ลำดับของย่อหน้าชื่อ "ใบสำคัญรับเงิน" ใน body ทุกอย่างก่อนหน้านี้คือใบเบิก"""
    return next(i for i, b in enumerate(blocks) if b.tag == W + "p" and _text(b) == "ใบสำคัญรับเงิน")


def center_receipt(root):
    """จัดหน้าใบสำคัญรับเงินให้อยู่กลางกระดาษ (ต้นฉบับเยื้องขวา และใช้ช่องว่างนำหน้าจัดชื่อเอกสาร)

    PDF วาดหน้าเดียวกันนี้ด้วย RECEIPT_* ใน car_reservation_finance_forms แก้ที่หนึ่งต้องแก้อีกที่ให้ตรงกัน
    """
    body = root.find(W + "body")
    blocks = list(body)
    start = _receipt_start(blocks)
    margin = next(root.iter(W + "pgMar"))
    left, right = int(margin.get(W + "left")), int(margin.get(W + "right"))
    available = int(next(root.iter(W + "pgSz")).get(W + "w")) - left - right

    def centred(width):
        """ระยะเยื้อง (ซ้าย, ขวา) จากขอบเนื้อหาที่ทำให้กล่องกว้าง width อยู่กลางกระดาษ"""
        before = (available - width + right - left) // 2
        return before, available - width - before

    title, *rest = blocks[start:]
    table_at = next(i for i, b in enumerate(rest) if b.tag == W + "tbl")
    for t in title.iter(W + "t"):
        t.text = t.text.strip()
    before, after = centred(available - abs(left - right))
    _indent(title, left=before, right=after)
    justify = title.find(f"{W}pPr/{W}jc")
    if justify is None:
        justify = etree.Element(W + "jc")
        title.find(f"{W}pPr/{W}ind").addnext(justify)
    justify.set(W + "val", "center")

    # ย่อหน้าเหนือตารางคงความกว้างเดิมไว้ จุดไข่ปลาที่พิมพ์มาเต็มบรรทัดจะได้ไม่ตัดบรรทัดใหม่
    before, after = centred(available - RECEIPT_TEXT_INDENT)
    for paragraph in rest[:table_at]:
        _indent(paragraph, left=before, right=after)
        _shift_tabs(paragraph, before - RECEIPT_TEXT_INDENT)

    table = rest[table_at]
    indent = table.find(f"{W}tblPr/{W}tblInd")
    before, _ = centred(sum(int(col.get(W + "w")) for col in table.iter(W + "gridCol")))
    shift = before - int(indent.get(W + "w"))
    indent.set(W + "w", str(before))
    for paragraph in rest[table_at + 1 :]:
        if paragraph.tag == W + "p":
            _shift_tabs(paragraph, shift)


def rewrite_document(source, edit):
    """bytes ของ .docx ใหม่: เหมือน source ทุกส่วน แต่ word/document.xml ผ่าน edit(root) แล้ว"""
    output = io.BytesIO()
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                root = etree.fromstring(data)
                edit(root)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            zout.writestr(item, data)
    return output.getvalue()


# ---------------------------------------------------------------------------
# เติมค่าลงฟอร์มเปล่า
# ---------------------------------------------------------------------------

FONT_SIZE = finance.FONT_SIZE
MIN_FONT_SIZE = finance.MIN_FONT_SIZE
CELL_PADDING_PT = 11  # ขอบในช่องตารางซ้าย+ขวา (ค่าตั้งต้นของ Word ข้างละ 0.19 นิ้ว)


def _text(element):
    return "".join(t.text or "" for t in element.iter(W + "t")).strip()


class Form:
    """ตารางของฟอร์ม: หาแถวด้วยข้อความในช่อง แล้วชี้ช่องที่อยู่ถัดจากป้าย"""

    def __init__(self, root):
        self.root = root
        self.rows = list(root.iter(W + "tr"))

    def row(self, label, after=0):
        """แถวแรกที่มีช่องข้อความ label (after = แถวถัดลงไปอีกกี่แถว)"""
        for index, tr in enumerate(self.rows):
            if any(_text(tc) == label for tc in tr.findall(W + "tc")):
                return self.rows[index + after]
        raise LookupError(f"ไม่พบแถว {label!r} ในแบบฟอร์ม")

    def cell(self, row_label, cell_label=None, offset=1, after=0):
        """ช่องที่อยู่ห่างจากช่อง cell_label ไป offset ช่องในแถวของ row_label (cell_label=None ใช้ช่องแรกของแถว)"""
        cells = self.row(row_label, after).findall(W + "tc")
        if cell_label is None:
            return cells[0]
        texts = [_text(tc) for tc in cells]
        return cells[texts.index(cell_label) + offset]


def _run_properties(paragraph):
    """rPr ของ run แรกในย่อหน้า หรือของเครื่องหมายย่อหน้า (ช่องว่างไม่มี run)"""
    run = paragraph.find(W + "r")
    if run is not None and run.find(W + "rPr") is not None:
        return copy.deepcopy(run.find(W + "rPr"))
    mark = paragraph.find(f"{W}pPr/{W}rPr")
    return copy.deepcopy(mark) if mark is not None else etree.Element(W + "rPr")


def _set_size(rpr, size):
    half_points = str(int(round(size * 2)))
    for tag in ("sz", "szCs"):
        element = rpr.find(W + tag)
        if element is None:
            element = etree.SubElement(rpr, W + tag)
        element.set(W + "val", half_points)


def set_paragraph(paragraph, text, size=None):
    """แทนข้อความของย่อหน้าด้วย text คงรูปแบบตัวอักษรเดิม (size = ย่อขนาดตัวอักษรเป็น pt)"""
    rpr = _run_properties(paragraph)
    for run in paragraph.findall(W + "r"):
        paragraph.remove(run)
    if size is not None:
        _set_size(rpr, size)
    run = etree.SubElement(paragraph, W + "r")
    run.append(rpr)
    t = etree.SubElement(run, W + "t")
    t.text = finance.printable(text)
    t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")


def _cell_width(tc):
    width = tc.find(f"{W}tcPr/{W}tcW")
    if width is None or width.get(W + "type") != "dxa":
        return None
    return int(width.get(W + "w")) / 20 - CELL_PADDING_PT


def fill(tc, text, paragraph=0):
    """เติม text ลงช่องตาราง ย่อตัวอักษรถ้ายาวกว่าช่อง (เหมือน PDF) ไม่ให้ขึ้นบรรทัดใหม่จนแถวสูงขึ้น"""
    text = finance.printable(text)
    if not text:
        return
    paragraphs = tc.findall(W + "p")
    target = paragraphs[min(paragraph, len(paragraphs) - 1)]
    width = _cell_width(tc)
    text, size = finance.fit(text, width) if width else (text, None)
    set_paragraph(target, text, size if size and size < FONT_SIZE else None)


def tick(tc):
    for sym in tc.iter(W + "sym"):
        sym.set(W + "font", CHECKED_BOX[0])
        sym.set(W + "char", CHECKED_BOX[1])


def _dot_count(text, size=FONT_SIZE):
    """จำนวนจุดที่กว้างเท่า text (ใช้แทนจุดไข่ปลาด้วยข้อความโดยบรรทัดยาวเท่าเดิม)"""
    dot = pdfmetrics.stringWidth(".", finance.FONT_NAME, size)
    return math.ceil(pdfmetrics.stringWidth(f" {text} ", finance.FONT_NAME, size) / dot)


def write_on_dots(paragraph, after, text):
    """แทนจุดไข่ปลาที่ต่อจาก after ในย่อหน้าด้วย text ไว้กลางเส้น (จุดที่เหลือแบ่งซ้าย-ขวา)"""
    text = finance.printable(text)
    pattern = re.compile(re.escape(after) + r"(\.+)")
    for t in paragraph.iter(W + "t"):
        match = pattern.search(t.text or "")
        if match:
            dots = len(match.group(1))
            left_over = max(dots - _dot_count(text), 4)
            left = left_over // 2
            replacement = after + "." * left + f" {text} " + "." * (left_over - left)
            t.text = t.text[: match.start()] + replacement + t.text[match.end():]
            return
    raise LookupError(f"ไม่พบจุดไข่ปลาหลัง {after!r}")


def write_in_blank_run(paragraph, text):
    """เติม text ลง run ว่างระหว่างจุดไข่ปลา (ที่ blank_samples ลบตัวอย่างไว้) แล้วตัดจุดหลังออกให้บรรทัดยาวเท่าเดิม"""
    texts = list(paragraph.iter(W + "t"))
    for index, t in enumerate(texts):
        if not t.text and 0 < index < len(texts) - 1 and texts[index - 1].text.endswith("."):
            t.text = f" {text} "
            following = texts[index + 1]
            dots = len(following.text) - len(following.text.lstrip("."))
            keep = max(dots - _dot_count(text), 4)
            following.text = "." * keep + following.text[dots:]
            return
    raise LookupError("ไม่พบช่องว่างระหว่างจุดไข่ปลา")


def _purpose_lines(form, reservation):
    first = form.cell("เดินทางไปปฏิบัติราชการ", "เดินทางไปปฏิบัติราชการ")
    following = form.cell("เดินทางไปปฏิบัติราชการ", after=1)
    widths = [_cell_width(first) or 400, _cell_width(following) or 470]
    purpose = finance.printable(f"{reservation.request_reason} ณ {reservation.location}").strip()
    return finance._wrap(purpose, widths)[:3]


def _page1(form, reservation, data):
    finance.register_fonts()
    money, count = finance.money, finance._count
    fill(form.cell("ตามบันทึก", "ตามบันทึก"), data.memo_number)
    if data.memo_date:
        fill(form.cell("ตามบันทึก", "ลงวันที่"), finance.thai_date(data.memo_date))
    payee = finance.payee_name(reservation)
    fill(form.cell("ได้อนุมัติให้ข้าพเจ้า", "ได้อนุมัติให้ข้าพเจ้า"), payee)
    with_cells = (form.cell("พร้อมด้วย", "พร้อมด้วย"), form.cell("พร้อมด้วย", after=1))
    widths = [_cell_width(tc) or fallback for tc, fallback in zip(with_cells, (200, 470))]
    for tc, text in zip(with_cells, finance.traveler_lines(reservation, widths)):
        fill(tc, text)

    for index, line in enumerate(_purpose_lines(form, reservation)):
        if index == 0:
            fill(form.cell("เดินทางไปปฏิบัติราชการ", "เดินทางไปปฏิบัติราชการ"), line)
        else:
            fill(form.cell("เดินทางไปปฏิบัติราชการ", after=index), line)

    departure, arrival = finance.trip_period(reservation)
    tick(form.cell("โดยออกเดินทางจาก", "สำนักงาน", -1))
    fill(form.cell("โดยออกเดินทางจาก", "ตั้งแต่วันที่"), finance.thai_date(departure))
    fill(form.cell("และกลับถึง", "เวลา"), finance.thai_time(departure))
    tick(form.cell("และกลับถึง", "สำนักงาน", -1))
    fill(form.cell("และกลับถึง", "ตั้งแต่วันที่"), finance.thai_date(arrival))
    fill(form.cell("รวมเวลาไปราชการครั้งนี้", "เวลา"), finance.thai_time(arrival))
    days, hours = finance.trip_duration(reservation)
    fill(form.cell("รวมเวลาไปราชการครั้งนี้", "รวมเวลาไปราชการครั้งนี้"), days)
    fill(form.cell("รวมเวลาไปราชการครั้งนี้", "วัน"), hours)
    tick(form.cell("ดังนี้", "ข้าพเจ้า", -1))

    if data.allowance_amount:
        fill(form.cell("ค่าเบี้ยเลี้ยงเดินทาง", "ค่าเบี้ยเลี้ยงเดินทาง"), data.allowance_type)
        fill(form.cell("ค่าเบี้ยเลี้ยงเดินทาง", "จำนวน"), count(data.allowance_days))
        fill(form.cell("ค่าเบี้ยเลี้ยงเดินทาง", "รวม"), money(data.allowance_amount))
    fill(form.cell("ค่าเช่าที่พักประเภท", "ค่าเช่าที่พักประเภท"), data.printed_lodging_type)
    if data.lodging_amount:
        fill(form.cell("ค่าเช่าที่พักประเภท", "จำนวน"), count(data.lodging_days))
        fill(form.cell("ค่าเช่าที่พักประเภท", "รวม"), money(data.lodging_amount))
    if data.vehicle_cost:
        fill(form.cell("ค่าพาหนะ", "รวม"), money(data.vehicle_cost))
    if data.other_total:
        fill(form.cell("ค่าใช้จ่ายอื่น", "ค่าใช้จ่ายอื่น"), data.other_heading)
        fill(form.cell("ค่าใช้จ่ายอื่น", "รวม"), money(data.other_total))
    fill(form.cell("จำนวนเงิน (ตัวอักษร)", "จำนวนเงิน (ตัวอักษร)"), finance.thai_baht_text(data.total))
    fill(form.cell("จำนวนเงิน (ตัวอักษร)", "รวมเงินทั้งสิ้น"), money(data.total))
    if data.evidence_count:
        fill(form.cell("ฉบับ", "จำนวน"), data.evidence_count)
    fill(form.cell("ผู้ขอรับเงิน", "(", after=1), payee)


def _page2(form, reservation, data):
    received = "ได้รับเงินค่าใช้จ่ายในการเดินทางไปปฏิบัติงาน"
    fill(form.cell(received, "จำนวน"), finance.money(data.total))
    fill(
        form.cell("ไว้เป็นการถูกต้องแล้ว", "ไว้เป็นการถูกต้องแล้ว", -1),
        f"({finance.thai_baht_text(data.total)})",
    )
    fill(form.cell("ผู้รับเงิน", "(", after=1), finance.payee_name(reservation))


def _satang(amount):
    amount = finance.cents(amount)
    baht = int(amount)
    satang = int((amount - baht) * 100)
    return f"{baht:,}", f"{satang:02d}" if satang else "-"


def _ensure_lines(tc, count):
    """เติมย่อหน้าว่างให้ครบ count (เรียกก่อนเขียนค่า เพราะทำซ้ำจากย่อหน้าสุดท้าย)"""
    while len(paragraphs := tc.findall(W + "p")) < count:
        paragraphs[-1].addnext(copy.deepcopy(paragraphs[-1]))


def _single_spaced(tc):
    for paragraph in tc.findall(W + "p"):
        properties = paragraph.find(W + "pPr")
        spacing = properties.find(W + "spacing")
        if spacing is None:
            spacing = etree.Element(W + "spacing")
            # ลำดับใน pPr ตายตัวตาม schema: spacing อยู่ก่อน ind, jc และ rPr
            following = next((e for e in properties if e.tag in (W + "ind", W + "jc", W + "rPr")), None)
            if following is None:
                properties.append(spacing)
            else:
                following.addprevious(spacing)
        # สูงคงที่: ชื่อรายการที่ย่อตัวอักษรต้องไม่ทำให้บรรทัดเตี้ยกว่าช่องจำนวนเงิน
        for name, value in (("before", "0"), ("after", "0"), ("line", RECEIPT_LINE_HEIGHT), ("lineRule", "exact")):
            spacing.set(W + name, value)


def _receipt(form, root, reservation, data):
    """หน้า 3 ใบสำคัญรับเงิน"""
    payee_line = next(p for p in root.iter(W + "p") if "อยู่บ้านเลขที่" in paragraph_text(p))
    write_on_dots(payee_line, "ข้าพเจ้า", finance.payee_name(reservation))

    # ทุกช่องของตารางรายการขึ้นต้นด้วยย่อหน้าว่างหนึ่งย่อหน้า ค่าจึงอยู่ตั้งแต่ย่อหน้าที่ 2 (ตำแหน่งเดียวกับตัวอย่างในต้นฉบับ)
    items = form.row("รายการ", after=1).findall(W + "tc")
    # บรรทัดชิดกันแบบใน PDF ให้รายการมากสุดยังอยู่หน้าเดียว และตารางสูงเท่ากันทุกใบ
    for cell in items:
        _ensure_lines(cell, RECEIPT_LINES)
        _single_spaced(cell)
    for index, (description, amount) in enumerate(data.receipt_lines, start=1):
        baht, satang = ("", "") if amount is None else _satang(amount)
        for cell, text in zip(items, (description, baht, satang)):
            fill(cell, text, index)
    total = form.row("รายการ", after=2).findall(W + "tc")
    baht, satang = _satang(data.total)
    set_paragraph(total[1].findall(W + "p")[1], baht)
    set_paragraph(total[2].findall(W + "p")[1], satang)

    for paragraph in root.iter(W + "p"):
        if paragraph_text(paragraph).strip().startswith("จำนวนเงิน  ("):
            write_in_blank_run(paragraph, finance.thai_baht_text(data.total))
            break


def _keep_only(doc, root):
    """ตัดใบที่ไม่ได้ขอออกจากไฟล์ที่เติมครบแล้ว"""
    body = root.find(W + "body")
    blocks = [block for block in body if block.tag != W + "sectPr"]
    start = _receipt_start(blocks)
    if doc == "receipt":
        for block in blocks[:start]:
            body.remove(block)
        # เป็นหน้าแรกของไฟล์แล้ว ไม่ต้องบังคับขึ้นหน้าใหม่
        page_break = blocks[start].find(f"{W}pPr/{W}pageBreakBefore")
        page_break.getparent().remove(page_break)
    else:
        for block in blocks[start:]:
            body.remove(block)
        # ไฟล์ Word ต้องจบด้วยย่อหน้า: ใส่ย่อหน้าเตี้ยสุดไม่ให้ล้นไปหน้าใหม่ (หน้า 2 เต็มพอดี)
        last = etree.Element(W + "p")
        properties = etree.SubElement(last, W + "pPr")
        spacing = etree.SubElement(properties, W + "spacing")
        for name, value in (("before", "0"), ("after", "0"), ("line", "20"), ("lineRule", "exact")):
            spacing.set(W + name, value)
        _set_size(etree.SubElement(properties, W + "rPr"), 1)
        blocks[start - 1].addnext(last)


def render(doc, reservation, data):
    """.docx (bytes) ของเอกสาร doc (key ของ finance.DOCUMENT_LABELS) เติมข้อมูลเดียวกับ PDF"""

    def edit(root):
        blank_samples(root)
        form = Form(root)
        _page1(form, reservation, data)
        _page2(form, reservation, data)
        _receipt(form, root, reservation, data)
        _keep_only(doc, root)

    return rewrite_document(SOURCE, edit)
