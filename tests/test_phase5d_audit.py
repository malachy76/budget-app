# Phase 5D, Batch 6 — the activity history (business_audit_log).
# Real application code against a real throw-away PostgreSQL. The test database runs with
# app.audit_strict = 'on', so any fault inside the audit triggers fails a test instead of being logged.
import inspect
import json
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal as D

import psycopg2
import pytest

import access
import audit
import baddebt, customers, inventory, returns, sales, treatments
import guard
import permissions as P
import schema_5d
import staff
from access import MissingPermission, NotAMember
from business import set_treatment_management
from db import get_db
from guard import clear_acting, set_acting
from helpers import World, q, one, make_user, make_product

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase5d_access import make_staff            # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEEN = set()                                           # every action this module has actually produced


@pytest.fixture(autouse=True)
def _clean_acting():
    clear_acting()
    yield
    clear_acting()


def log(bid, action=None, since_id=0):
    rows = q("SELECT * FROM business_audit_log WHERE business_id=%s AND id>%s ORDER BY id", (bid, since_id))
    rows = [dict(r) for r in rows]
    for r in rows:
        SEEN.add(r["action"])
    return [r for r in rows if action is None or r["action"] == action]


def last_id(bid):
    r = one("SELECT COALESCE(MAX(id),0) AS m FROM business_audit_log WHERE business_id=%s", (bid,))
    return r["m"]


def only(rows):
    assert len(rows) == 1, rows
    return rows[0]


def item_id(sale_id):
    return one("SELECT id FROM sale_items WHERE sale_id=%s ORDER BY id LIMIT 1", (sale_id,))["id"]


# ══ coverage: nothing emitted that cannot be described, nothing described that is never emitted ═══

def test_every_action_the_database_or_staff_service_can_emit_is_known_and_labelled():
    sql = "\n".join(schema_5d.statements())
    emitted = set(re.findall(r"v_action := '([a-z_.]+)'", sql))
    staff_src = open(os.path.join(ROOT, "staff.py"), encoding="utf-8").read()
    emitted |= set(re.findall(r'"(staff\.[a-z_]+)",\s*"staff"', staff_src))      # audit.record(..., action, "staff", ...)
    assert emitted and emitted <= set(audit.ACTIONS), emitted - set(audit.ACTIONS)
    assert set(audit.ACTIONS) <= emitted, set(audit.ACTIONS) - emitted         # no label for an action that never happens
    assert {g for g, _ in audit.ACTIONS.values()} == set(audit.GROUPS)


def test_the_phase_5d_brief_priorities_are_all_recorded():
    need = {"sale.create", "payment.receive", "payment.reverse", "return.create", "stock.adjust", "product.delete",
            "debt.write_off", "debt.write_off_reverse", "debt.recovery", "treatment.create", "treatment.dispense",
            "treatment.payment", "staff.permissions_change", "staff.deactivate", "staff.reactivate"}
    assert need <= set(audit.ACTIONS)


# ══ sales, payments, returns ═════════════════════════════════════════════════

def test_an_owner_sale_is_recorded_under_the_owner():
    w = World()
    before = last_id(w.bid)
    s = w.sale(2, "500")
    rows = log(w.bid, since_id=before)
    sale = only([r for r in rows if r["action"] == "sale.create"])
    assert (sale["actor_user_id"], sale["actor_role"], sale["entity_type"], sale["entity_id"], sale["reference"]) == \
        (w.uid, "owner", "sale", s, f"Sale #{s}")
    assert D(str(sale["detail"]["total_amount"])) == D("2000") and D(str(sale["detail"]["amount_paid"])) == D("500")
    pay = only([r for r in rows if r["action"] == "payment.receive"])
    assert pay["actor_user_id"] == w.uid and D(str(pay["detail"]["amount"])) == D("500") and pay["reference"] == f"Sale #{s}"
    assert sale["actor_member_id"] is None and sale["created_at"] is not None


def test_a_cashiers_sale_and_payments_are_recorded_under_the_cashier_never_the_owner():
    w = World()
    cashier, mid = make_staff(w.bid, "cashier")
    set_acting(cashier)
    before = last_id(w.bid)
    sid, msg = sales.create_sale(w.bid, w.uid, cashier, [{"product_id": w.pid, "quantity": 3}], None, "1000", "Cash",
                                 customer_name="Brand New Walk-in", customer_phone="08012345678")
    assert sid, msg
    ok, msg = customers.record_payment(sid, w.bid, w.uid, cashier, "500", "Cash", None)
    assert ok, msg
    rows = log(w.bid, since_id=before)
    for r in rows:
        assert r["actor_user_id"] == cashier and r["actor_user_id"] != w.uid, r
        assert (r["actor_role"], r["actor_member_id"], r["actor_name"]) == ("cashier", mid, "Staff Member")
    assert {r["action"] for r in rows} >= {"sale.create", "payment.receive", "customer.create"}
    assert len([r for r in rows if r["action"] == "payment.receive"]) == 2          # the sale's own payment + the later one
    assert all(r["actor_role"] != "owner" for r in rows)


def test_a_payment_reversal_is_recorded_with_what_it_reverses():
    w = World()
    mgr, _ = make_staff(w.bid, "manager", grants=["record_sales", "receive_debt_payments", "reverse_payments", "view_customer_debts"])
    s = w.sale(2, "1000")
    pay = one("SELECT id FROM payments WHERE sale_id=%s", (s,))["id"]
    set_acting(mgr)
    before = last_id(w.bid)
    ok, msg = customers.reverse_payment(pay, w.bid, w.uid, mgr, "Entered twice", None)
    assert ok, msg
    r = only(log(w.bid, "payment.reverse", before))
    assert r["actor_user_id"] == mgr and r["detail"]["reverses_payment_id"] == pay and D(str(r["detail"]["amount"])) == D("-1000")


def test_a_return_and_refund_is_recorded_with_the_money_split():
    w = World()
    mgr, _ = make_staff(w.bid, "manager")
    s = w.sale(3, "2000")
    set_acting(mgr)
    before = last_id(w.bid)
    rid, msg = returns.create_sale_return(w.bid, w.uid, mgr, s, [{"sale_item_id": item_id(s), "quantity": 2, "condition": "saleable"}],
                                          "Wrong size", "Cash", None, None)
    assert rid, msg
    r = only(log(w.bid, "return.create", before))
    assert (r["actor_user_id"], r["actor_role"], r["entity_id"]) == (mgr, "manager", rid)
    assert (D(str(r["detail"]["return_value"])), D(str(r["detail"]["debt_reduction"])), D(str(r["detail"]["refund_amount"]))) == \
        (D("2000"), D("1000"), D("1000"))
    assert r["reference"] == f"Return #{rid} (Sale #{s})" and r["detail"]["refund_method"] == "Cash"
    assert "Wrong size" not in json.dumps(r["detail"])                                # free text is never copied


# ══ stock, products, cost ════════════════════════════════════════════════════

def test_stock_adjustments_and_cost_changes_are_recorded_under_the_person_who_made_them():
    w = World(price="1000", cost="600", stock="50")
    keeper, _ = make_staff(w.bid, "employee", grants=["view_inventory", "adjust_stock", "set_product_cost", "view_cost_prices"])
    set_acting(keeper)
    before = last_id(w.bid)
    ok, m = inventory.adjust_stock(w.pid, w.bid, w.uid, keeper, "remove", 4, "Damaged", None, None); assert ok, m
    ok, m = inventory.adjust_stock(w.pid, w.bid, w.uid, keeper, "add", 10, "New delivery / Purchase", "700", None); assert ok, m
    ok, m = inventory.set_product_cost(w.pid, w.bid, w.uid, keeper, "650", None); assert ok, m
    rows = log(w.bid, since_id=before)
    adj = [r for r in rows if r["action"] == "stock.adjust"]
    assert [r["detail"]["movement_type"] for r in adj] == ["damaged", "purchase"]
    assert all(r["actor_user_id"] == keeper and r["reference"] == f"Product #{w.pid}" and r["entity_id"] == w.pid for r in adj)
    assert D(str(adj[0]["detail"]["quantity"])) == D("-4") and D(str(adj[0]["detail"]["quantity_before"])) == D("50")
    cost = only([r for r in rows if r["action"] == "product.cost_set"])
    assert cost["actor_user_id"] == keeper and D(str(cost["detail"]["unit_cost"])) == D("650")
    assert not [r for r in rows if r["action"] in ("sale.create",)]                    # no noise from other movement types


def test_creating_a_product_is_recorded_and_a_staff_member_is_named_even_though_the_row_has_no_creator():
    w = World()
    keeper, _ = make_staff(w.bid, "employee", grants=["view_inventory", "add_products"])
    set_acting(keeper)
    before = last_id(w.bid)
    pid, m = inventory.create_product(w.bid, w.uid, keeper, "Vitamin C", None, None, "piece", "100", "250", "20", 2, None)
    assert pid, m
    r = only(log(w.bid, "product.create", before))
    assert r["actor_user_id"] == keeper and r["actor_role"] == "employee" and r["detail"]["name"] == "Vitamin C"
    clear_acting()
    before = last_id(w.bid)
    pid2, m = inventory.create_product(w.bid, w.uid, w.uid, "Zinc", None, None, "piece", "100", "250", "0", 2, None)
    r = only(log(w.bid, "product.create", before))
    assert r["actor_user_id"] == w.uid and r["actor_role"] == "owner"


def test_deleting_or_archiving_a_product_names_the_staff_member_who_did_it():
    w = World()
    cleaner, _ = make_staff(w.bid, "employee", grants=["view_inventory", "delete_products"])
    fresh = make_product(w.bid, w.uid, name="Never sold", price="10", cost="5", stock="0")
    set_acting(cleaner)
    before = last_id(w.bid)
    ok, m = inventory.delete_product(fresh, w.bid, w.uid)
    assert ok, m
    gone = log(w.bid, since_id=before)
    r = only([x for x in gone if x["action"] in ("product.delete", "product.archive")])
    assert r["actor_user_id"] == cleaner and r["actor_role"] == "employee" and r["entity_id"] == fresh
    clear_acting()
    w.sale(1, "1000")                                                                  # a product with history is archived, not erased
    set_acting(cleaner)
    before = last_id(w.bid)
    ok, m = inventory.delete_product(w.pid, w.bid, w.uid)
    assert ok, m
    r = only([x for x in log(w.bid, since_id=before) if x["action"] in ("product.delete", "product.archive")])
    assert r["action"] == "product.archive" and r["actor_user_id"] == cleaner
    clear_acting()
    before = last_id(w.bid)
    q("UPDATE products SET is_active=1 WHERE id=%s", (w.pid,))                         # restoring is recorded too
    r = only(log(w.bid, "product.restore", before))
    assert r["entity_id"] == w.pid and r["actor_role"] == "owner"
    ok, m = inventory.delete_product(make_product(w.bid, w.uid, name="Owner deletes", price="1", cost="1", stock="0"), w.bid, w.uid)
    last = [x for x in log(w.bid) if x["action"] in ("product.delete", "product.archive")][-1]
    assert last["actor_user_id"] == w.uid and last["actor_role"] == "owner"


def test_the_acting_user_setting_is_confined_to_one_transaction():
    w = World()
    uid, _ = make_staff(w.bid, "employee", grants=["view_inventory"])
    set_acting(uid)
    with get_db() as (c, cur):
        cur.execute("SELECT current_setting('app.actor_user_id', true) AS v")
        assert cur.fetchone()["v"] == str(uid)
    clear_acting()
    for _ in range(3):                                   # whichever pooled connection comes back, nothing lingers
        with get_db() as (c, cur):
            cur.execute("SELECT current_setting('app.actor_user_id', true) AS v")
            assert cur.fetchone()["v"] in (None, "")


# ══ customers, debts, bad debts ══════════════════════════════════════════════

def test_customer_changes_record_that_a_phone_changed_but_never_the_number():
    w = World()
    clerk, _ = make_staff(w.bid, "employee", grants=["view_customers", "add_customers"])
    set_acting(clerk)
    before = last_id(w.bid)
    ok, m = customers.update_customer_phone(w.cid, w.bid, w.uid, "08099887766")
    assert ok, m
    r = only(log(w.bid, "customer.phone_change", before))
    assert r["actor_user_id"] == clerk and r["reference"] == f"Customer #{w.cid}" and r["detail"] == {"had_phone": True}
    assert "0809" not in json.dumps(r, default=str) and "8099887766" not in json.dumps(r, default=str)


def test_bad_debt_write_off_reversal_and_recovery_are_recorded():
    w = World()
    s = w.sale(2, "0")
    mgr, _ = make_staff(w.bid, "employee", grants=["manage_bad_debts", "view_bad_debts"])
    set_acting(mgr)
    before = last_id(w.bid)
    wid, m = baddebt.write_off_debt(baddebt.SOURCE_SALE, s, w.bid, w.uid, mgr, "1500", baddebt.WRITE_OFF_REASONS[0], "Customer moved away", "wo-1")
    assert wid, m
    ok, m = baddebt.reverse_write_off(wid, w.bid, w.uid, mgr, "Entered in error")
    assert ok, m
    wid2, m = baddebt.write_off_debt(baddebt.SOURCE_SALE, s, w.bid, w.uid, mgr, "500", baddebt.WRITE_OFF_REASONS[0], "", "wo-2")
    assert wid2, m
    rid, m = baddebt.record_recovery(baddebt.SOURCE_SALE, s, w.bid, w.uid, mgr, "200", "Cash", "paid back", "rec-1")
    assert rid, m
    rows = log(w.bid, since_id=before)
    assert [r["action"] for r in rows if r["action"].startswith("debt.")] == ["debt.write_off", "debt.write_off_reverse", "debt.write_off", "debt.recovery"]
    assert all(r["actor_user_id"] == mgr for r in rows if r["action"].startswith("debt."))
    first = [r for r in rows if r["action"] == "debt.write_off"][0]
    assert D(str(first["detail"]["amount"])) == D("1500") and first["detail"]["reason_category"] == baddebt.WRITE_OFF_REASONS[0]
    assert "Customer moved away" not in json.dumps(first["detail"]) and "paid back" not in json.dumps(rows, default=str)


# ══ treatments and settings ══════════════════════════════════════════════════

def test_treatment_records_dispensing_payments_and_status_changes_are_recorded_without_patient_details():
    w = World(price="1000", cost="600", stock="100")
    nurse, _ = make_staff(w.bid, "employee", grants=["view_treatments", "record_treatments", "dispense_treatments",
                                                      "receive_treatment_payments", "reverse_payments", "view_inventory"])
    set_acting(nurse)
    before = last_id(w.bid)
    tid, m = treatments.create_treatment(
        w.bid, w.uid, nurse, "Patient Zero Secretname", "08055554444", None, date.today(), 5, None,
        [{"product_id": w.pid, "quantity_per_administration": 1, "administrations_per_day": 1, "duration_days": 5}], "500")
    assert tid, m
    iid = treatments.get_treatment_items(tid, w.bid, w.uid)[0]["id"]
    ok, m = treatments.record_dispensing(iid, w.bid, w.uid, nurse, 2, "first dose"); assert ok, m
    ok, m = treatments.record_treatment_payment(tid, w.bid, w.uid, nurse, "300", "Cash", None); assert ok, m
    pay = one("SELECT id FROM treatment_payments WHERE treatment_id=%s ORDER BY id LIMIT 1", (tid,))["id"]
    ok, m = treatments.reverse_treatment_payment(pay, w.bid, w.uid, nurse, "wrong", None); assert ok, m
    ok, m = treatments.update_treatment_status(tid, w.bid, w.uid, "in_progress"); assert ok, m
    rows = log(w.bid, since_id=before)
    acts = [r["action"] for r in rows]
    assert {"treatment.create", "treatment.dispense", "treatment.payment", "treatment.payment_reverse", "treatment.status"} <= set(acts)
    assert all(r["actor_user_id"] == nurse for r in rows)
    text = json.dumps(rows, default=str)
    assert "Secretname" not in text and "08055554444" not in text and "first dose" not in text and "Patient" not in text
    st_row = [r for r in rows if r["action"] == "treatment.status"][0]
    assert st_row["detail"] == {"from": "planned", "to": "in_progress"} and st_row["reference"] == f"Treatment #{tid}"


def test_switching_treatment_management_is_recorded_under_the_owner():
    w = World()
    before = last_id(w.bid)
    assert set_treatment_management(w.bid, w.uid, False)[0]
    assert set_treatment_management(w.bid, w.uid, False)[0]                            # no change => no record
    assert set_treatment_management(w.bid, w.uid, True)[0]
    rows = log(w.bid, "settings.treatment_management", before)
    assert [r["detail"]["enabled"] for r in rows] == [False, True] and all(r["actor_role"] == "owner" and r["actor_user_id"] == w.uid for r in rows)


# ══ staff management events ══════════════════════════════════════════════════

def test_staff_management_actions_are_recorded_in_order_without_any_secret():
    w = World()
    before = last_id(w.bid)
    res, _ = staff.create_staff(w.uid, w.bid, "Ngozi Okafor", "08012345678", "cashier", "ngozi.aud1", temp_password="Str0ng!Pass")
    mid, suid = res["member_id"], res["user_id"]
    assert staff.update_staff_details(w.uid, w.bid, mid, "Ngozi A. Okafor", "07011112222")[0]
    assert staff.update_staff_details(w.uid, w.bid, mid, "Ngozi A. Okafor", "07011112222")[0]       # nothing changed => nothing recorded
    assert staff.set_staff_permissions(w.uid, w.bid, mid, ["view_sales", "view_profit"])[0]
    assert staff.set_staff_permissions(w.uid, w.bid, mid, ["view_sales", "view_profit"])[0]          # nothing changed => nothing recorded
    assert staff.set_staff_role(w.uid, w.bid, mid, "manager")[0]
    assert staff.deactivate_staff(w.uid, w.bid, mid)[0]
    assert staff.deactivate_staff(w.uid, w.bid, mid)[0]                                              # a repeat records nothing
    back, _ = staff.reactivate_staff(w.uid, w.bid, mid)
    assert staff.staff_change_own_password(suid, back["temp_password"], "N3w!Passw0rd")[0]
    new, _ = staff.reset_staff_password(w.uid, w.bid, mid)
    rows = log(w.bid, since_id=before)
    assert [r["action"] for r in rows] == ["staff.create", "staff.details_update", "staff.permissions_change", "staff.role_change",
                                           "staff.deactivate", "staff.reactivate", "staff.password_change", "staff.password_reset"]
    by = {r["action"]: r for r in rows}
    assert all(r["entity_type"] == "staff" and r["entity_id"] == mid and r["reference"] == f"Staff #{mid}" for r in rows)
    assert all(r["actor_user_id"] == w.uid and r["actor_role"] == "owner" for r in rows if r["action"] != "staff.password_change")
    own = by["staff.password_change"]
    assert own["actor_user_id"] == suid and own["actor_role"] == "manager" and own["actor_member_id"] == mid        # the staff member is the actor
    assert by["staff.details_update"]["detail"] == {"name_changed": True, "number_changed": True}
    assert set(by["staff.permissions_change"]["detail"]["added"]) == {"view_profit"}
    assert by["staff.role_change"]["detail"]["role_before"] == "cashier" and by["staff.role_change"]["detail"]["role_after"] == "manager"
    assert by["staff.deactivate"]["detail"]["sessions_revoked"] == 0
    text = json.dumps(rows, default=str)
    for secret in ("Str0ng!Pass", "N3w!Passw0rd", back["temp_password"], new["temp_password"], "$2b$", "staff.invalid", "07011112222", "08012345678"):
        assert secret not in text, secret


# ══ atomic with the action; never blocks it ══════════════════════════════════

def test_a_failed_action_leaves_no_activity_record_and_a_rolled_back_one_neither():
    w = World(stock="2")
    before, n_sales = last_id(w.bid), one("SELECT COUNT(*) AS n FROM sales WHERE business_id=%s", (w.bid,))["n"]
    sid, msg = sales.create_sale(w.bid, w.uid, w.uid, [{"product_id": w.pid, "quantity": 5}], None, "5000", "Cash")
    assert sid is None
    assert log(w.bid, since_id=before) == []
    with pytest.raises(RuntimeError):
        with get_db() as (c, cur):
            cur.execute("INSERT INTO customers (business_id, name) VALUES (%s, 'Rolled Back')", (w.bid,))
            cur.execute("SELECT COUNT(*) AS n FROM business_audit_log WHERE business_id=%s AND id>%s", (w.bid, before))
            assert cur.fetchone()["n"] == 1                                            # visible inside the transaction...
            raise RuntimeError("boom")
    assert log(w.bid, since_id=before) == []                                           # ...gone with it
    assert one("SELECT COUNT(*) AS n FROM sales WHERE business_id=%s", (w.bid,))["n"] == n_sales


def test_a_fault_in_the_activity_log_never_stops_the_action_in_production_mode_but_fails_in_strict_mode():
    w = World()
    n_before = one("SELECT COUNT(*) AS n FROM business_audit_log WHERE business_id=%s AND action='customer.create'", (w.bid,))["n"]
    q("ALTER TABLE business_audit_log ADD CONSTRAINT zz_always_fails CHECK (false) NOT VALID")
    try:
        with pytest.raises(psycopg2.Error):                                            # strict (the test database default)
            q("INSERT INTO customers (business_id, name) VALUES (%s, 'Strict')", (w.bid,))
        with get_db() as (c, cur):                                                     # production behaviour
            cur.execute("SET LOCAL app.audit_strict = 'off'")
            cur.execute("INSERT INTO customers (business_id, name) VALUES (%s, 'Production Mode') RETURNING id", (w.bid,))
            cid = cur.fetchone()["id"]
            warned = " ".join(getattr(c, "notices", []))
        assert one("SELECT name FROM customers WHERE id=%s", (cid,))["name"] == "Production Mode"      # the action succeeded
        assert "business_audit_capture failed" in warned
        assert one("SELECT COUNT(*) AS n FROM business_audit_log WHERE business_id=%s AND action='customer.create'", (w.bid,))["n"] == n_before
    finally:
        q("ALTER TABLE business_audit_log DROP CONSTRAINT zz_always_fails")


# ══ privacy: what is never written ═══════════════════════════════════════════

def test_scrub_refuses_anything_that_looks_like_a_secret_or_personal_data():
    for bad in ("password", "temp_password", "pwd_hash", "access_token", "secret_key", "email", "customer_phone", "note",
                "free_text", "message", "pin"):
        with pytest.raises(ValueError):
            audit.scrub({bad: "x"})
    with pytest.raises(ValueError):
        audit.scrub({"ok": {"nested": object()}})
    with pytest.raises(ValueError):
        audit.scrub({"ok": "x" * 500})
    assert audit.scrub({"reason_category": "Customer moved", "amount": D("12.50"), "ids": {3, 1}, "flag": True, "n": None}) == \
        {"reason_category": "Customer moved", "amount": "12.50", "ids": [1, 3], "flag": True, "n": None}
    with pytest.raises(ValueError):
        audit.record(None, 1, 1, "not.an.action")


def test_nothing_sensitive_appears_anywhere_in_the_history_after_a_busy_day():
    w = World()
    cashier, _ = make_staff(w.bid, "cashier")
    set_acting(cashier)
    sid, _m = sales.create_sale(w.bid, w.uid, cashier, [{"product_id": w.pid, "quantity": 1}], None, "100", "Cash",
                                customer_name="Chinedu Eze", customer_phone="08033332222")
    clear_acting()
    staff.create_staff(w.uid, w.bid, "Kemi Ade", "08077776666", "employee", "kemi.aud2", temp_password="Typed!Pass9")
    text = json.dumps([dict(r) for r in q("SELECT * FROM business_audit_log WHERE business_id=%s", (w.bid,))], default=str).lower()
    for token in ("password", "typed!pass9", "$2b$", "staff.invalid", "@", "chinedu", "08033332222", "08077776666", "+23480"):
        assert token not in text, token


# ══ reading: owner only ══════════════════════════════════════════════════════

def test_only_the_legitimate_owner_can_read_the_history_even_staff_with_every_permission_cannot():
    w, other = World(), World()
    w.sale(1, "1000")
    boss, _ = make_staff(w.bid, "manager", grants=list(P.GRANTABLE_PERMISSIONS))
    assert audit.get_activity(w.bid, w.uid)["total"] >= 2
    set_acting(boss)
    for fn in (lambda: audit.get_activity(w.bid, w.uid), lambda: audit.get_activity_people(w.bid, w.uid)):
        with pytest.raises(MissingPermission):
            fn()
    clear_acting()
    other.sale(1, "1000")
    set_acting(make_staff(other.bid, "manager", grants=list(P.GRANTABLE_PERMISSIONS))[0])
    with pytest.raises(NotAMember):
        audit.get_activity(w.bid, w.uid)                                               # staff of ANOTHER business
    clear_acting()
    mine = audit.get_activity(w.bid, w.uid)
    assert {r["actor_user_id"] for r in mine["rows"]} == {w.uid}
    assert mine["total"] == len(mine["rows"]) and all(r["id"] for r in mine["rows"])
    assert not {r["actor_user_id"] for r in audit.get_activity(other.bid, other.uid)["rows"]} & {w.uid}


def test_an_owner_cannot_read_another_owners_history_by_naming_the_business_directly():
    """Found by the upgrade check: the service must verify ownership itself, not trust the owner id it is given."""
    w, other = World(), World()
    w.sale(1, "1000")
    stranger = make_user()
    for who in (other.uid, stranger):
        with pytest.raises(NotAMember):
            audit.get_activity(w.bid, who)
        with pytest.raises(NotAMember):
            audit.get_activity_people(w.bid, who)
    with pytest.raises(NotAMember):
        audit.get_activity(10 ** 9, w.uid)                         # no such business
    with pytest.raises(NotAMember):
        audit.get_activity(w.bid, 10 ** 9)                         # no such owner
    assert audit.get_activity(w.bid, w.uid)["total"] >= 2           # the real owner still can


def test_every_audit_function_that_reads_a_business_is_owner_guarded():
    found = []
    for name, fn in inspect.getmembers(audit, inspect.isfunction):
        params = inspect.signature(fn).parameters
        if fn.__module__ == "audit" and not name.startswith("_") and "business_id" in params and "owner_user_id" in params:
            found.append(name)
            assert hasattr(fn, "__guard__") and fn.__guard__["permissions"] == ("view_audit_log",), name
    assert sorted(found) == ["get_activity", "get_activity_people"]
    assert "view_audit_log" in P.OWNER_ONLY_PERMISSIONS                                   # so staff can never hold it


def test_the_history_is_not_editable_through_the_application_and_the_database_still_refuses_changes():
    w = World()
    w.sale(1, "1000")
    rid = audit.get_activity(w.bid, w.uid)["rows"][0]["id"]
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("UPDATE business_audit_log SET actor_user_id=%s WHERE id=%s", (make_user(), rid))
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("DELETE FROM business_audit_log WHERE id=%s", (rid,))
    for name in dir(audit):
        assert not any(w_ in name.lower() for w_ in ("delete", "update_", "edit", "remove", "purge", "clear")), name


def test_filters_order_pagination_and_people_list():
    w = World()
    cashier, _ = make_staff(w.bid, "cashier")
    w.sale(1, "1000")
    set_acting(cashier)
    for _ in range(3):
        sales.create_sale(w.bid, w.uid, cashier, [{"product_id": w.pid, "quantity": 1}], None, "1000", "Cash")
    clear_acting()
    inventory.adjust_stock(w.pid, w.bid, w.uid, w.uid, "remove", 1, "Damaged", None, None)
    allr = audit.get_activity(w.bid, w.uid, limit=200)
    ids = [r["id"] for r in allr["rows"]]
    assert ids == sorted(ids, reverse=True)                                            # newest first
    page1 = audit.get_activity(w.bid, w.uid, limit=3, offset=0)
    page2 = audit.get_activity(w.bid, w.uid, limit=3, offset=3)
    assert page1["total"] == page2["total"] == allr["total"] and [r["id"] for r in page1["rows"] + page2["rows"]] == ids[:6]
    mine = audit.get_activity(w.bid, w.uid, actor_user_id=cashier)
    assert mine["total"] > 0 and {r["actor_user_id"] for r in mine["rows"]} == {cashier}
    stock = audit.get_activity(w.bid, w.uid, group="Stock & products")
    assert {r["action"] for r in stock["rows"]} == {"stock.adjust", "product.create"}
    sales_group = audit.get_activity(w.bid, w.uid, group="Sales & payments")
    assert {r["action"] for r in sales_group["rows"]} <= {"sale.create", "payment.receive", "payment.reverse"}
    future = datetime.now(timezone.utc) + timedelta(days=1)
    assert audit.get_activity(w.bid, w.uid, since=future)["total"] == 0
    assert audit.get_activity(w.bid, w.uid, until=future)["total"] == allr["total"]
    with pytest.raises(ValueError):
        audit.get_activity(w.bid, w.uid, group="Nonsense")
    people = audit.get_activity_people(w.bid, w.uid)
    assert [p["role"] for p in people][0] == "owner" and {p["user_id"] for p in people} == {w.uid, cashier}


def test_every_recorded_action_can_be_described_in_plain_words():
    w = World()
    res, _ = staff.create_staff(w.uid, w.bid, "Ngozi Okafor", None, "cashier", "ngozi.desc1")
    staff.set_staff_permissions(w.uid, w.bid, res["member_id"], ["view_sales", "view_profit"])
    s = w.sale(2, "500")
    rows = audit.get_activity(w.bid, w.uid, limit=200)["rows"]
    for r in rows:
        head, lines = audit.describe(r, viewer_user_id=w.uid)
        assert head.startswith("You ") and isinstance(lines, list)
        head2, _ = audit.describe(r, viewer_user_id=None)
        assert not head2.startswith("You ")
    heads = {r["action"]: audit.describe(r, w.uid) for r in rows}
    assert heads["sale.create"][0] == f"You recorded a sale (Sale #{s})" and "Total \u20A62,000.00" in heads["sale.create"][1][0]
    perm_line = " ".join(heads["staff.permissions_change"][1])
    assert "Ngozi Okafor" in heads["staff.permissions_change"][0] and "See business profit" in perm_line
    assert audit.local_time(datetime(2026, 11, 25, 9, 5, tzinfo=timezone.utc), datetime(2026, 11, 25, 15, 0, tzinfo=timezone.utc)) == "Today, 10:05 AM"
    assert audit.money("1234.5") == "\u20A61,234.50"


def test_every_action_in_the_catalogue_was_actually_produced_by_this_module():
    missing = set(audit.ACTIONS) - SEEN
    assert not missing, f"never exercised: {sorted(missing)}"


# ══ the emergency switch-off script ══════════════════════════════════════════

def test_the_emergency_script_matches_the_schema_and_switches_recording_off_and_back_on_without_touching_data():
    import models
    path = os.path.join(ROOT, "migrations", "phase_5d_emergency_disable_activity_triggers.sql")
    text = open(path, encoding="utf-8").read()
    assert text == schema_5d.render_emergency_disable_sql(), "regenerate migrations/phase_5d_emergency_disable_activity_triggers.sql"
    statements = [l for l in text.splitlines() if l.strip() and not l.startswith("--")]
    assert len(statements) == 16 and all(l.startswith("DROP TRIGGER IF EXISTS trg_audit_") for l in statements)   # nothing but 16 trigger drops
    w = World()
    s = w.sale(1, "1000")
    history = [dict(r) for r in q("SELECT * FROM business_audit_log WHERE business_id=%s ORDER BY id", (w.bid,))]
    assert history
    try:
        with get_db() as (c, cur):
            cur.execute(text)
            cur.execute(text)                                                     # safe to run twice
        before = last_id(w.bid)
        s2 = w.sale(1, "1000")                                                    # actions still work...
        assert one("SELECT id FROM sales WHERE id=%s", (s2,))
        assert log(w.bid, since_id=before) == []                                  # ...but are not recorded
        assert [dict(r) for r in q("SELECT * FROM business_audit_log WHERE business_id=%s AND id<=%s ORDER BY id", (w.bid, before))] == history
        assert one("SELECT total_amount FROM sales WHERE id=%s", (s,))["total_amount"] == D("1000.00")
        assert one("SELECT COUNT(*) AS n FROM pg_trigger WHERE tgname='trg_business_audit_log_no_update_delete'")["n"] == 1   # append-only kept
    finally:
        models.create_tables.clear()                                              # restart = triggers come back
        assert models.create_tables() is True
    before = last_id(w.bid)
    w.sale(1, "1000")
    assert [r["action"] for r in log(w.bid, since_id=before)] == ["sale.create", "payment.receive"]
