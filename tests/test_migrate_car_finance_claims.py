"""สคริปต์รวมใบเบิกที่เคยแยกตามเอกสารให้เหลือใบเดียวต่อคำขอ"""

import copy
import datetime

import mongomock
import pytest
from bson import DBRef, ObjectId

from kampan import models
from scripts.migrate_car_finance_claims import COLLECTION, MEAL_LABEL, migrate

EARLY, LATE = datetime.datetime(2026, 11, 20), datetime.datetime(2026, 11, 23)


@pytest.fixture
def claims(app):
    collection = mongomock.MongoClient().db[COLLECTION]
    collection.create_index([("reservation", 1), ("doc", 1)], unique=True)
    return collection


def old(claims, reservation_id, doc, updated=EARLY, **values):
    record = {
        "organization": DBRef("organizations", ObjectId()),
        "reservation": DBRef("car_reservations", reservation_id),
        "doc": doc,
        "memo_number": "",
        "allowance_type": "",
        "created_date": EARLY,
        "updated_date": updated,
        **values,
    }
    claims.insert_one(record)
    return record


def run(claims, **options):
    lines = []
    migrate(claims.database, log=lines.append, **options)
    return "\n".join(lines)


def test_two_documents_of_a_request_become_one_claim_the_app_can_open(claims):
    request = ObjectId()
    travel = old(claims, request, "travel", memo_number="1", vehicle_cost=700, meal_rate_1=380, meal_days_1=1,
                 meal_rate_2=450, meal_days_2=0.5)
    old(claims, request, "allowance", LATE, memo_number="2", allowance_type="ก", allowance_days=2, allowance_amount=150)

    output = run(claims)

    (record,) = claims.find()
    assert record["_id"] == travel["_id"] and record["updated_date"] == LATE
    assert not [name for name in record if name == "doc" or name.startswith("meal_")]
    claim = models.CarReservationFinanceDocument._from_son(record)
    claim.other_expenses.validate()
    assert (claim.memo_number, claim.vehicle_cost, claim.allowance_type, claim.allowance_amount) == ("1", 700, "ก", 150)
    assert claim.other_expenses.heading == MEAL_LABEL
    assert [(i.name, i.rate, i.days) for i in claim.other_expenses.items] == [
        (MEAL_LABEL, 380, 1), (MEAL_LABEL, 450, 0.5),
    ]
    assert "memo_number: travel='1' allowance='2', kept '1'" in output
    assert "reservation_1_doc_1" not in claims.index_information()


def test_the_allowance_of_the_travel_document_is_kept_when_the_other_has_no_amount(claims):
    request = ObjectId()
    old(claims, request, "travel", allowance_type="ก", allowance_days=1, allowance_amount=500)
    old(claims, request, "allowance", allowance_type="ข", allowance_days=100)
    run(claims)
    (record,) = claims.find()
    assert (record["allowance_type"], record["allowance_days"], record["allowance_amount"]) == ("ก", 1, 500)
    assert "other_expenses" not in record


@pytest.mark.parametrize("doc", ["travel", "allowance"])
def test_a_single_document_keeps_its_values_and_incomplete_meals(claims, doc):
    old(claims, ObjectId(), doc, allowance_amount=200, lodging_amount=300, meal_rate_1=1000)
    run(claims)
    (record,) = claims.find()
    assert (record["allowance_amount"], record["lodging_amount"]) == (200, 300)
    assert record["other_expenses"]["items"] == [{"name": MEAL_LABEL, "rate": 1000}]


def test_a_dry_run_changes_nothing_and_a_second_run_finds_nothing(claims):
    old(claims, ObjectId(), "travel", vehicle_cost=1)
    before = copy.deepcopy(list(claims.find()))
    run(claims, dry_run=True)
    assert list(claims.find()) == before and "reservation_1_doc_1" in claims.index_information()

    run(claims)
    after = list(claims.find())
    assert "0 request(s) migrated" in run(claims)
    assert list(claims.find()) == after


def test_a_run_that_stopped_before_deleting_finishes_the_next_time(claims):
    request = ObjectId()
    old(claims, request, "travel", vehicle_cost=700)
    run(claims)
    old(claims, request, "allowance", allowance_amount=150)
    run(claims)
    (record,) = claims.find()
    assert record["vehicle_cost"] == 700 and "doc" not in record


def test_a_typed_zero_does_not_hide_the_amount_in_the_other_document(claims):
    request = ObjectId()
    old(claims, request, "travel", lodging_amount=0.0, vehicle_cost=0.0)
    old(claims, request, "allowance", lodging_amount=500.0, allowance_amount=240.0)

    output = run(claims)

    (record,) = claims.find()
    assert (record["lodging_amount"], record["vehicle_cost"]) == (500.0, 0.0)
    assert "lodging_amount: travel=0.0 allowance=500.0, kept 500.0" in output
