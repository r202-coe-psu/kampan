"""business_days_between: นับวันทำการ (จันทร์-ศุกร์) หลัง start_date ถึง end_date"""

import datetime

import pytest

from kampan.utils import business_days

# conftest มี fixture autouse ที่ต้องต่อ DB
pytestmark = pytest.mark.usefixtures("app")

# ปฏิทินจริง: 2026-11-06 = ศุกร์, 11-09 = จันทร์, 11-11 = พุธ, 11-23 = จันทร์
FRIDAY = datetime.date(2026, 11, 6)
NEXT_MONDAY = datetime.date(2026, 11, 9)
NEXT_WEDNESDAY = datetime.date(2026, 11, 11)
MONDAY_AFTER_NEXT = datetime.date(2026, 11, 23)


def test_friday_to_next_wednesday_is_three_business_days():
    assert business_days.business_days_between(FRIDAY, NEXT_WEDNESDAY) == 3


def test_friday_to_next_monday_is_one_business_day():
    assert business_days.business_days_between(FRIDAY, NEXT_MONDAY) == 1


def test_end_not_after_start_is_zero():
    assert business_days.business_days_between(NEXT_WEDNESDAY, FRIDAY) == 0
    assert business_days.business_days_between(FRIDAY, FRIDAY) == 0


def test_two_weekends_span_is_ten_business_days():
    assert business_days.business_days_between(NEXT_MONDAY, MONDAY_AFTER_NEXT) == 10


def test_nth_business_day_after_is_the_first_day_with_n_business_days_between():
    for n in range(1, 11):
        day = business_days.nth_business_day_after(FRIDAY, n)
        assert business_days.business_days_between(FRIDAY, day) == n
        assert business_days.business_days_between(FRIDAY, day - datetime.timedelta(days=1)) < n
    assert business_days.nth_business_day_after(FRIDAY, 1) == NEXT_MONDAY
