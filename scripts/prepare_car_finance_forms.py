"""สร้างแบบฟอร์มเปล่า (PDF) ของเอกสารเบิกค่าใช้จ่าย พขร. จากไฟล์ .docx ต้นฉบับของกองกายภาพ

ใช้ครั้งเดียวตอนเตรียมฟอร์ม (ผลลัพธ์ commit ไว้ใน repo แล้ว): ลบค่าตัวอย่างที่พิมพ์ไว้ในต้นฉบับ
(ชื่อ จำนวนเงิน ตัวอักษร ฯลฯ) ติ๊กช่องทั้งหมดให้ว่าง แล้วแปลงเป็น PDF ด้วย LibreOffice
ข้อมูลจริงถูกพิมพ์ทับตอนใช้งานโดย kampan/utils/car_reservation_finance.py

    python scripts/prepare_car_finance_forms.py

ต้องมี `soffice` และฟอนต์ "TH Sarabun New" (ต้นฉบับใช้ TH SarabunPSK ซึ่งหน้าตาเดียวกัน แต่ถ้าไม่มีฟอนต์นั้น
LibreOffice จะใช้ฟอนต์อื่นที่กว้างกว่าจนหน้าล้น) สคริปต์จึงสั่ง fontconfig ให้ใช้ TH Sarabun New แทน
"""

import os
import pathlib
import shutil
import subprocess
import tempfile

# การลบค่าตัวอย่างใช้ร่วมกับไฟล์ Word ที่ระบบเติมค่าให้ดาวน์โหลด (หน้าตาจึงตรงกับ PDF)
from kampan.utils.car_reservation_finance_docx import (  # noqa: F401 (tests ใช้ W, paragraph_text)
    FINANCE_DIR,
    W,
    blank_samples,
    paragraph_text,
    rewrite_document,
)

FONTCONFIG = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
  <!-- เครื่องที่ลง TH SarabunPSK ไว้ LibreOffice จะใช้ฟอนต์นั้นตรงๆ แล้วบรรทัดเลื่อน จึงซ่อนไว้ให้ได้ฟอร์มเดิมทุกเครื่อง -->
  <selectfont><rejectfont><pattern>
    <patelt name="family"><string>TH SarabunPSK</string></patelt>
  </pattern></rejectfont></selectfont>
  <match target="pattern">
    <test qual="any" name="family"><string>TH SarabunPSK</string></test>
    <edit name="family" mode="assign" binding="same"><string>TH Sarabun New</string></edit>
  </match>
</fontconfig>
"""


def blank_docx(source, target):
    pathlib.Path(target).write_bytes(rewrite_document(source, blank_samples))


def main():
    sources = {
        "travel_expense": FINANCE_DIR / "source/travel_expense.docx",
        "allowance": FINANCE_DIR / "source/allowance.docx",
    }
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        fontconfig = tmp / "fonts.conf"
        fontconfig.write_text(FONTCONFIG)
        env = {
            **os.environ,
            "FONTCONFIG_FILE": str(fontconfig),
            # โปรไฟล์ LibreOffice แยกต่างหาก กันชนกับ soffice ที่เปิดอยู่
        }
        for name, source in sources.items():
            blank = tmp / f"{name}.docx"
            blank_docx(source, blank)
            subprocess.run(
                ["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(tmp), str(blank)],
                check=True,
                env=env,
                capture_output=True,
            )
            shutil.copy(tmp / f"{name}.pdf", FINANCE_DIR / f"{name}.pdf")
            print("wrote", FINANCE_DIR / f"{name}.pdf")


if __name__ == "__main__":
    main()
