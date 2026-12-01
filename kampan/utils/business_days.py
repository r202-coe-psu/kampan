"""วันทำการ = จันทร์-ศุกร์ (ไม่นับวันหยุดนักขัตฤกษ์ ระบบไม่มีรายการวันหยุด)"""

import datetime


def is_business_day(day: datetime.date) -> bool:
    return day.weekday() < 5


def business_days_between(start_date: datetime.date, end_date: datetime.date) -> int:
    """จำนวนวันทำการหลัง start_date ถึง end_date (นับ end_date)"""
    count = 0
    day = start_date + datetime.timedelta(days=1)
    while day <= end_date:
        if is_business_day(day):
            count += 1
        day += datetime.timedelta(days=1)
    return count


def nth_business_day_after(start_date: datetime.date, n: int) -> datetime.date:
    """วันทำการที่ n หลัง start_date (business_days_between(start, วันนั้น) == n ครั้งแรก)"""
    if n <= 0:
        return start_date
    count = 0
    day = start_date
    while True:
        day += datetime.timedelta(days=1)
        if is_business_day(day):
            count += 1
            if count == n:
                return day
