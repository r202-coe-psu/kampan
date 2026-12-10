"""Money helper ฝั่งหน้าเว็บ (kampan/web/static/js/money.js) ต้องคำนวณเป็นสตางค์ตรงกับ kampan/utils/money.py"""

import json
import shutil
import subprocess
from decimal import Decimal
from pathlib import Path

import pytest

from kampan.utils.money import money_sum, to_money

JS = Path(__file__).resolve().parent.parent / "kampan/web/static/js/money.js"

pytestmark = [
    pytest.mark.skipif(shutil.which("node") is None, reason="ต้องมี node"),
    pytest.mark.usefixtures("app"),
]


def run_js(expression: str):
    script = f"global.window = {{}}; require({json.dumps(str(JS))}); const M = window.Money; console.log(JSON.stringify({expression}));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_sum_has_no_float_noise():
    assert run_js('M.format(M.sum(["0.1", "0.2"]))') == "0.30"
    assert run_js('M.format(M.sum(Array(10).fill("0.1")))') == "1.00"


@pytest.mark.parametrize(
    "price,qty",
    [("1.005", "1"), ("1.015", "1"), ("0.285", "3"), ("19.99", "3"), ("10.5", "0.5"), ("33.335", "3"), ("2.675", "1")],
)
def test_multiply_matches_server_rounding(price, qty):
    expected = to_money(Decimal(price) * Decimal(qty))
    assert Decimal(run_js(f'M.format(M.multiply("{price}", "{qty}"))')) == expected


def test_sum_matches_server_money_sum():
    values = ["19.99", "5.01", "0.1", "0.2", "33.33", "33.33", "33.34"]
    assert Decimal(run_js(f"M.format(M.sum({json.dumps(values)}))")) == money_sum(values)


def test_invalid_values_count_as_zero_and_display_uses_commas():
    assert run_js('M.toSatang("abc")') == 0
    assert run_js('M.toSatang("")') == 0
    assert run_js('M.formatDisplay(M.sum(["1234567.89", "0.11"]))') == "1,234,568.00"
