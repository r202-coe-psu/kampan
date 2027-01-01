#!/usr/bin/env python3
"""
Migration: ใบเบิกของ พขร. เหลือใบเดียวต่อคำขอ ใน car_reservation_finance_documents

เดิมเก็บแยกเอกสารละใบ (doc = travel / allowance) และค่าอาหาร พขร. อยู่ใน meal_rate_1, meal_days_1, ...

- รวมสองใบของคำขอเดียวกันเป็นใบเดียว แล้วลบใบที่ถูกรวม: เบี้ยเลี้ยงใช้ของใบเบี้ยเลี้ยงถ้ามียอด ที่เหลือใช้ของใบค่าเดินทาง
  (ใบค่าเดินทางเป็น 0 หรือว่าง ใช้ของใบเบี้ยเลี้ยง)
  ช่องที่สองใบกรอกไม่ตรงกันพิมพ์บอกว่าเก็บค่าไหน
- ค่าอาหารย้ายเข้า other_expenses {heading, items: [{name, rate, days}]}
  รายการที่กรอกไม่ครบเก็บไว้ตามเดิม (ยอดเป็น 0 เหมือนเดิม) การเงินต้องกรอกให้ครบตอนบันทึกครั้งถัดไป
- ลบฟิลด์ doc, meal_* และ index เก่า (reservation, doc) ส่วน index ใหม่ MongoEngine สร้างตอนแอปเริ่ม

รันซ้ำได้ และมี --dry-run หยุด web กับ worker แล้วรัน scripts/backup-mongodb.py ก่อนรันจริง
ต้องรันก่อนเปิดโค้ดใหม่ (โค้ดใหม่เปิดใบที่ยังไม่ย้ายไม่ได้) และโค้ดเดิมเปิดใบที่ย้ายแล้วไม่ได้เช่นกัน

    .venv/bin/python scripts/migrate_car_finance_claims.py --dry-run
    .venv/bin/python scripts/migrate_car_finance_claims.py
"""

import argparse

COLLECTION = "car_reservation_finance_documents"
MEAL_LABEL = "เงินช่วยเหลือค่าอาหาร พขร."  # ข้อความที่แบบฟอร์มเดิมพิมพ์ไว้
MEAL_NUMBERS = range(1, 7)
ALLOWANCE_FIELDS = ("allowance_type", "allowance_days", "allowance_amount")
OTHER_FIELDS = ("memo_number", "memo_date", "lodging_days", "lodging_amount", "vehicle_cost", "evidence_count")


def _meals(doc):
    items = []
    for n in MEAL_NUMBERS:
        item = {"name": MEAL_LABEL}
        for name in ("rate", "days"):
            if doc.get(f"meal_{name}_{n}"):
                item[name] = doc[f"meal_{name}_{n}"]
        if len(item) > 1:
            items.append(item)
    return items


def _first(name, *docs):
    """ค่าแรกที่กรอกไว้ 0 ใช้ต่อเมื่อไม่มีใบไหนกรอกค่าอื่น"""
    values = [doc[name] for doc in docs if doc.get(name) not in (None, "")]
    return next((value for value in values if value), values[0] if values else None)


def merge(travel, allowance):
    """ค่าของใบเบิกใบเดียวจากสองใบเดิม (ใบที่ไม่มี = {})"""
    values = {name: _first(name, travel, allowance) for name in OTHER_FIELDS}
    source = allowance if allowance.get("allowance_amount") or not travel else travel
    values.update({name: source.get(name) for name in ALLOWANCE_FIELDS})
    meals = _meals(travel) or _meals(allowance)
    if meals:
        values["other_expenses"] = {"heading": MEAL_LABEL, "items": meals}
    for name in ("memo_number", "allowance_type"):
        values[name] = values[name] or ""
    newest = max((d for d in (travel, allowance) if d), key=lambda d: d["updated_date"])
    values.update({name: newest[name] for name in ("updated_by", "updated_date") if name in newest})
    return {name: value for name, value in values.items() if value is not None}


def _conflicts(travel, allowance, merged):
    for name in (*OTHER_FIELDS, *ALLOWANCE_FIELDS):
        a, b = travel.get(name), allowance.get(name)
        if a not in (None, "") and b not in (None, "") and a != b:
            yield f"{name}: travel={a!r} allowance={b!r}, kept {merged.get(name)!r}"
    if _meals(travel) and _meals(allowance) and _meals(travel) != _meals(allowance):
        yield f"meals: kept travel, dropped {_meals(allowance)}"


def _migrate_claims(collection, prefix, dry_run, log):
    groups = {}
    for doc in collection.find({"doc": {"$exists": True}}):
        groups.setdefault(doc["reservation"].id, {})[doc["doc"]] = doc
    for reservation_id, docs in groups.items():
        travel, allowance = docs.get("travel", {}), docs.get("allowance", {})
        kept = travel or allowance
        old_ids = [doc["_id"] for doc in docs.values()]
        if collection.find_one({"reservation": kept["reservation"], "doc": {"$exists": False}}):
            # รันครั้งก่อนหยุดกลางคัน: รวมไปแล้ว เหลือแค่ใบเก่าที่ยังไม่ได้ลบ
            log(f"{prefix}request {reservation_id}: already has a merged claim, delete {len(old_ids)} old document(s)")
        else:
            merged = merge(travel, allowance)
            log(f"{prefix}request {reservation_id}: merge {sorted(docs)} into 1 claim")
            for conflict in _conflicts(travel, allowance, merged):
                log(f"{prefix}  {conflict}")
            meal_fields = {f"meal_{name}_{n}": "" for n in MEAL_NUMBERS for name in ("rate", "days")}
            if not dry_run:
                collection.update_one({"_id": kept["_id"]}, {"$set": merged, "$unset": {"doc": "", **meal_fields}})
            old_ids.remove(kept["_id"])
        if old_ids and not dry_run:
            collection.delete_many({"_id": {"$in": old_ids}})
    log(f"{prefix}{len(groups)} request(s) migrated")


def _drop_old_index(collection, prefix, dry_run, log):
    for name, info in list(collection.index_information().items()):
        if [key for key, _ in info["key"]] == ["reservation", "doc"]:
            log(f"{prefix}drop old index {name}")
            if not dry_run:
                collection.drop_index(name)


def migrate(db, dry_run=False, log=print):
    prefix = "[dry-run] " if dry_run else ""
    if COLLECTION not in db.list_collection_names():
        log(f"{prefix}no {COLLECTION} collection, nothing to do")
        return
    _migrate_claims(db[COLLECTION], prefix, dry_run, log)
    _drop_old_index(db[COLLECTION], prefix, dry_run, log)


def main():
    from pymongo import MongoClient

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="mongodb://localhost:27017")
    parser.add_argument("--db", default="kampandb")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    migrate(MongoClient(args.host)[args.db], dry_run=args.dry_run)


if __name__ == "__main__":
    main()
