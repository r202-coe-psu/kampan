"""พิมพ์ข้อความไทยลง PDF ด้วย ReportLab ให้สระและวรรณยุกต์อยู่ตำแหน่งที่ถูก

ReportLab วางตัวอักษรตามลำดับโดยไม่จัดรูป วรรณยุกต์จึงลอยสูงเท่ากันหมด ฟอนต์ไทย (เช่น TH Sarabun New) มีตัวอักษร
ที่เลื่อนตำแหน่งไว้แล้วในช่วง U+F700-F71A จึงเลือกใช้ตัวเหล่านั้นแทนตามพยัญชนะและสระข้างเคียง
"""

from reportlab.pdfbase import pdfmetrics

TONES = "่้๊๋์"
UPPER_VOWELS = "ัิีึืํ"
LOWER_VOWELS = "ฺุู"
TALL = "ปฝฟฬ"  # หางบนชนสระบนและวรรณยุกต์ ต้องเลื่อนซ้าย

LOW = dict(zip(TONES, "\uf70a\uf70b\uf70c\uf70d\uf70e"))
LOW_LEFT = dict(zip(TONES, "\uf705\uf706\uf707\uf708\uf709"))
HIGH_LEFT = dict(zip(TONES, "\uf713\uf714\uf715\uf716\uf717"))
UPPER_LEFT = dict(zip("ัิีึื็ํ", "\uf710\uf701\uf702\uf703\uf704\uf712\uf711"))
LOWERED = dict(zip(LOWER_VOWELS, "\uf718\uf719\uf71a"))
WITHOUT_BASE = {"ญ": "\uf70f", "ฐ": "\uf700"}  # ตัดเชิงออกเมื่อมีสระล่าง


def shape(text):
    """แทนอักขระด้วยตัวที่เลื่อนตำแหน่งแล้วของฟอนต์ ความกว้างรวมเท่าเดิม"""
    for tone in TONES:  # น้ำ: นิคหิตอยู่ใต้วรรณยุกต์
        text = text.replace(f"{tone}ำ", f"ํ{tone}า")
    shaped = []
    base = ""
    for index, char in enumerate(text):
        tall = base in TALL if base else False
        if char in TONES:
            if text[index - 1 : index] and text[index - 1] in UPPER_VOWELS:
                char = HIGH_LEFT[char] if tall else char
            else:
                char = (LOW_LEFT if tall else LOW)[char]
        elif char in UPPER_LEFT:
            char = UPPER_LEFT[char] if tall else char
        elif char in LOWER_VOWELS:
            if base in WITHOUT_BASE:
                shaped[-1] = WITHOUT_BASE[base]
            elif base and base in "ฎฏ":
                char = LOWERED[char]
        else:
            base = char
        shaped.append(char)
    return "".join(shaped)


def draw_text(pdf, x, y, text, font, size, align="left"):
    """พิมพ์ text ที่ baseline y: x เป็นขอบซ้าย ขอบขวา หรือกึ่งกลางตาม align

    กำกับข้อความเดิมไว้ด้วย ActualText คัดลอกหรือค้นใน PDF จึงได้ข้อความไทยปกติ
    """
    shaped = shape(text)
    width = pdfmetrics.stringWidth(shaped, font, size)
    x -= {"left": 0, "center": width / 2, "right": width}[align]
    pdf.setFont(font, size)
    if shaped != text:
        pdf._code.append(f"/Span<</ActualText<FEFF{text.encode('utf-16-be').hex().upper()}>>> BDC")
    pdf.drawString(x, y, shaped)
    if shaped != text:
        pdf._code.append("EMC")
