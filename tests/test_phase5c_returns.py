# Phase 5C regression tests — sales returns, refunds and corrections.
# Real application code against a real throw-away PostgreSQL (see conftest.py).
# These pin the CURRENT behaviour so Phase 5D (staff permissions) cannot change it unnoticed.
import threading
from datetime import date, timedelta

import pytest

from helpers import World, q, one, key, make_user, make_business, make_product, D
from returns import (
    ReturnError, split_return, preview_return, create_sale_return, get_sale_for_return,
    get_returns, get_return, get_recent_sales,
)
from sales import create_sale, get_stock_sales_profit_summary
from customers import get_customers_with_balance, get_credit_summary, record_payment
from inventory import adjust_stock
from baddebt import write_off_debt, reverse_write_off, SOURCE_SALE, WRITE_OFF_REASONS
from daily_report import get_cash_basis_report
from reconcile import reconcile_business

REASON = "Customer changed their mind"


def W(**kw):
    kw.setdefault("price", "1000")
    kw.setdefault("cost", "600")
    kw.setdefault("stock", "100")
    return World(**kw)


def item_ids(sale_id):
    return [r["id"] for r in q("SELECT id FROM sale_items WHERE sale_id=%s ORDER BY id", (sale_id,))]


def line(item_id, qty, cond="saleable"):
    return {"sale_item_id": item_id, "quantity": qty, "condition": cond}


def stock(pid):
    return one("SELECT current_stock FROM products WHERE id=%s", (pid,))["current_stock"]


def n_returns(bid):
    return one("SELECT COUNT(*) AS n FROM sale_returns WHERE business_id=%s", (bid,))["n"]


def n_movements(bid, mtype):
    return one("SELECT COUNT(*) AS n FROM inventory_movements WHERE business_id=%s AND movement_type=%s",
               (bid, mtype))["n"]


def do_return(w, sale, lines, method=None, k=None, reason=REASON, actor=None, note=None):
    return create_sale_return(w.bid, w.uid, actor or w.uid, sale, lines, reason, method, note, k)


def owed(w):
    return get_credit_summary(w.bid, w.uid)["total_outstanding"]


# ── the money rule, in isolation ─────────────────────────────────────────────

@pytest.mark.parametrize("total,paid,prior,value,expect", [
    ("3000", "0", "0", "1000", ("1000", "0")),        # credit sale: reduces debt, no cash back
    ("3000", "3000", "0", "1000", ("0", "1000")),     # fully paid: all cash back
    ("3000", "2000", "0", "2000", ("1000", "1000")),  # part paid: debt first, rest refunded
    ("3000", "1000", "2000", "1000", ("0", "1000")),  # debt already cleared by an earlier return
    ("3000", "0", "0", "3000", ("3000", "0")),
])
def test_split_return_rule(total, paid, prior, value, expect):
    d, r = split_return(D(total), D(paid), D(prior), D(value))
    assert (d, r) == (D(expect[0]), D(expect[1]))
    assert d + r == D(value)


def test_split_return_rejects_inconsistent_sale():
    with pytest.raises(ReturnError):
        split_return(D("1000"), D("900"), D("200"), D("100"))      # paid + credit > total


# ── full and partial returns, refunds and debt reduction ────────────────────

def test_full_return_of_fully_paid_sale_refunds_cash_and_restores_stock():
    w = W()
    s = w.sale(2, "2000")
    assert stock(w.pid) == D("98")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 2)], method="Cash")
    assert rid, msg
    r = one("SELECT * FROM sale_returns WHERE id=%s", (rid,))
    assert (r["return_value"], r["debt_reduction"], r["refund_amount"]) == (D("2000"), D("0"), D("2000"))
    assert r["refund_method"] == "Cash"
    assert stock(w.pid) == D("100")
    mv = one("SELECT * FROM inventory_movements WHERE business_id=%s AND movement_type='sale_return'", (w.bid,))
    assert (mv["quantity"], mv["quantity_before"], mv["quantity_after"]) == (D("2"), D("98"), D("100"))
    assert "Refund of" in msg and "Cash" in msg


def test_refund_requires_a_method_and_failure_writes_nothing():
    w = W()
    s = w.sale(2, "2000")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method=None)
    assert rid is None and "how the refund" in msg
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method="Barter")
    assert rid is None
    assert n_returns(w.bid) == 0
    assert stock(w.pid) == D("98")
    assert n_movements(w.bid, "sale_return") == 0


def test_credit_sale_return_reduces_debt_and_never_pays_cash():
    w = W()
    s = w.sale(3, "0")
    assert owed(w) == D("3000")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)])           # no refund method needed
    assert rid, msg
    r = one("SELECT * FROM sale_returns WHERE id=%s", (rid,))
    assert (r["debt_reduction"], r["refund_amount"], r["refund_method"]) == (D("1000"), D("0"), None)
    assert owed(w) == D("2000")
    rid2, _ = do_return(w, s, [line(item_ids(s)[0], 2)])
    assert rid2
    assert owed(w) == D("0")
    assert [c for c in get_customers_with_balance(w.bid, w.uid) if c["total_outstanding"] > 0] == []


def test_part_paid_sale_splits_between_debt_and_refund_and_never_overrefunds():
    w = W()
    s = w.sale(3, "2000")                       # total 3000, paid 2000, owes 1000
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 2)], method="Bank Transfer")
    assert rid, msg
    r = one("SELECT * FROM sale_returns WHERE id=%s", (rid,))
    assert (r["return_value"], r["debt_reduction"], r["refund_amount"]) == (D("2000"), D("1000"), D("1000"))
    assert owed(w) == D("0")
    rid2, msg2 = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")   # last unit: pure refund
    assert rid2, msg2
    totals = one("SELECT SUM(return_value) AS v, SUM(refund_amount) AS r, SUM(debt_reduction) AS d "
                 "FROM sale_returns WHERE business_id=%s", (w.bid,))
    assert totals["v"] == D("3000")
    assert totals["d"] == D("1000")
    assert totals["r"] == D("2000")              # exactly what the customer actually paid
    assert totals["r"] <= D("2000")
    assert stock(w.pid) == D("100")


def test_partial_returns_track_what_is_still_eligible():
    w = W()
    s = w.sale(2, "2000")
    iid = item_ids(s)[0]
    assert do_return(w, s, [line(iid, 1)], method="Cash")[0]
    info = get_sale_for_return(w.bid, w.uid, s)
    it = info["items"][0]
    assert (it["sold"], it["returned"], it["eligible"]) == (D("2"), D("1"), D("1"))
    assert info["money"]["refunded"] == D("1000")
    rid, msg = do_return(w, s, [line(iid, 2)], method="Cash")      # only 1 left
    assert rid is None and "Only 1" in msg
    assert do_return(w, s, [line(iid, 1)], method="Cash")[0]
    rid, msg = do_return(w, s, [line(iid, 1)], method="Cash")      # nothing left
    assert rid is None and "Only 0" in msg
    assert n_returns(w.bid) == 2


def test_fractional_partial_returns_sum_exactly_to_the_original_line_total():
    w = W()
    s = w.sale(3, "3000")
    iid = item_ids(s)[0]
    for qty in ("1.001", "1.001", "0.998"):
        assert do_return(w, s, [line(iid, qty)], method="Cash")[0]
    v = one("SELECT SUM(sri.line_value) AS v, SUM(sri.quantity) AS q FROM sale_return_items sri "
            "WHERE sri.business_id=%s", (w.bid,))
    assert (v["v"], v["q"]) == (D("3000.00"), D("3.000"))           # no rounding-cent drift
    assert stock(w.pid) == D("100")


def test_duplicate_lines_in_one_return_are_merged():
    w = W()
    s = w.sale(3, "3000")
    iid = item_ids(s)[0]
    rid, msg = do_return(w, s, [line(iid, 1), line(iid, 1)], method="Cash")
    assert rid, msg
    rows = q("SELECT quantity FROM sale_return_items WHERE return_id=%s", (rid,))
    assert [r["quantity"] for r in rows] == [D("2")]


# ── damaged goods ────────────────────────────────────────────────────────────

def test_damaged_return_does_not_restock_but_still_settles_the_money():
    w = W()
    s = w.sale(2, "2000")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1, "damaged")], method="Cash")
    assert rid, msg
    assert stock(w.pid) == D("98")                                   # unchanged
    mv = one("SELECT * FROM inventory_movements WHERE business_id=%s AND movement_type='return_damaged'", (w.bid,))
    assert (mv["quantity"], mv["quantity_before"], mv["quantity_after"]) == (D("0"), D("98"), D("98"))
    assert n_movements(w.bid, "sale_return") == 0
    assert one("SELECT refund_amount FROM sale_returns WHERE id=%s", (rid,))["refund_amount"] == D("1000")
    assert one("SELECT condition FROM sale_return_items WHERE return_id=%s", (rid,))["condition"] == "damaged"


def test_mixed_saleable_and_damaged_lines_in_one_return():
    w = W()
    p2 = make_product(w.bid, w.uid, name="Vitamin C", price="500", cost="200", stock="50")
    sid, msg = create_sale(w.bid, w.uid, w.uid,
                           [{"product_id": w.pid, "quantity": 2}, {"product_id": p2, "quantity": 4}],
                           w.cid, "3000", "Cash")
    assert sid, msg
    a, b = item_ids(sid)
    rid, msg = do_return(w, sid, [line(a, 1, "saleable"), line(b, 2, "damaged")], method="Cash")
    assert rid, msg
    assert stock(w.pid) == D("99")            # 98 + 1 restocked
    assert stock(p2) == D("46")               # damaged: not restocked
    assert one("SELECT return_value FROM sale_returns WHERE id=%s", (rid,))["return_value"] == D("2000")


def test_same_item_cannot_be_returned_in_two_conditions_at_once():
    w = W()
    s = w.sale(3, "3000")
    iid = item_ids(s)[0]
    rid, msg = do_return(w, s, [line(iid, 1, "saleable"), line(iid, 1, "damaged")], method="Cash")
    assert rid is None and "two different conditions" in msg
    assert n_returns(w.bid) == 0


# ── costing ──────────────────────────────────────────────────────────────────

def test_returned_lines_carry_the_original_cost_snapshot_and_do_not_recost_the_product():
    w = W(cost="600")
    s = w.sale(2, "2000")
    orig = one("SELECT unit_cost, cost_known FROM sale_items WHERE sale_id=%s", (s,))
    # a later, dearer delivery changes the product's average cost…
    ok, m = adjust_stock(w.pid, w.bid, w.uid, w.uid, "add", 10, "New delivery / Purchase", "1000")
    assert ok, m
    avg_before = one("SELECT purchase_price FROM products WHERE id=%s", (w.pid,))["purchase_price"]
    assert avg_before != D("600")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")
    assert rid, msg
    got = one("SELECT unit_cost, cost_known FROM sale_return_items WHERE return_id=%s", (rid,))
    assert (got["unit_cost"], got["cost_known"]) == (orig["unit_cost"], orig["cost_known"])
    assert got["unit_cost"] == D("600")                                # NOT re-derived from the new average
    # …and the return itself never changes the product's cost
    assert one("SELECT purchase_price FROM products WHERE id=%s", (w.pid,))["purchase_price"] == avg_before


def test_profit_summary_removes_returned_revenue_and_exactly_the_cost_that_was_charged():
    w = W(price="1000", cost="600")
    s = w.sale(2, "2000")
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    before = get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)
    assert (before["net_revenue"], before["cogs"], before["gross_profit"]) == (D("2000"), D("1200"), D("800"))
    assert do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")[0]
    mid = get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)
    assert mid["returns_value"] == D("1000")
    assert (mid["net_revenue"], mid["cogs"], mid["gross_profit"]) == (D("1000"), D("600"), D("400"))
    assert do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")[0]
    after = get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)
    assert (after["net_revenue"], after["cogs"], after["gross_profit"]) == (D("0"), D("0"), D("0"))


def test_unknown_cost_stays_unknown_on_a_return():
    w = W(cost=None)                                  # blank purchase price => cost UNKNOWN (Phase 5B-2)
    s = w.sale(2, "2000")
    orig = one("SELECT unit_cost, cost_known FROM sale_items WHERE sale_id=%s", (s,))
    assert orig["cost_known"] is False
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")
    assert rid, msg
    got = one("SELECT unit_cost, cost_known FROM sale_return_items WHERE return_id=%s", (rid,))
    assert (got["unit_cost"], got["cost_known"]) == (orig["unit_cost"], orig["cost_known"])
    assert got["cost_known"] is False
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    summ = get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)
    assert summ["cogs"] == D("0")                    # no invented cost reversed
    assert summ["gross_profit"] == D("0")            # nothing known to report profit on
    assert summ["incomplete"] is True                # the unknown-cost sale line is still flagged


def test_an_explicit_zero_cost_is_a_known_cost_and_stays_known_on_a_return():
    w = W(cost="0")                                   # owner states it genuinely costs nothing
    s = w.sale(2, "2000")
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")
    assert rid, msg
    got = one("SELECT unit_cost, cost_known FROM sale_return_items WHERE return_id=%s", (rid,))
    assert (got["unit_cost"], got["cost_known"]) == (D("0"), True)
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    summ = get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)
    assert (summ["net_revenue"], summ["cogs"], summ["gross_profit"]) == (D("1000"), D("0"), D("1000"))
    assert summ["incomplete"] is False


# ── duplicate submissions ────────────────────────────────────────────────────

def test_same_submission_reference_returns_the_original_and_changes_nothing_twice():
    w = W()
    s = w.sale(2, "2000")
    iid, k = item_ids(s)[0], key()
    rid1, _ = do_return(w, s, [line(iid, 1)], method="Cash", k=k)
    rid2, msg2 = do_return(w, s, [line(iid, 1)], method="Cash", k=k)
    assert rid1 and rid2 == rid1
    assert "already recorded" in msg2
    assert n_returns(w.bid) == 1
    assert n_movements(w.bid, "sale_return") == 1
    assert stock(w.pid) == D("99")                   # restocked once, not twice


def test_reusing_a_reference_for_a_different_return_is_refused():
    w = W()
    s = w.sale(3, "3000")
    iid, k = item_ids(s)[0], key()
    assert do_return(w, s, [line(iid, 1)], method="Cash", k=k)[0]
    rid, msg = do_return(w, s, [line(iid, 2)], method="Cash", k=k)
    assert rid is None and "already used for a different" in msg
    s2 = w.sale(1, "1000")
    rid, msg = do_return(w, s2, [line(item_ids(s2)[0], 1)], method="Cash", k=k)
    assert rid is None and "already used for a different" in msg
    assert n_returns(w.bid) == 1


def test_two_simultaneous_submissions_with_the_same_reference_record_one_return():
    w = W()
    s = w.sale(2, "2000")
    iid, k = item_ids(s)[0], key()
    out, gate = [], threading.Barrier(2)

    def go():
        gate.wait()
        out.append(do_return(w, s, [line(iid, 2)], method="Cash", k=k))

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ids = {rid for rid, _ in out}
    assert len(ids) == 1 and None not in ids
    assert n_returns(w.bid) == 1
    assert stock(w.pid) == D("100")


def test_two_simultaneous_different_returns_cannot_return_more_than_was_sold():
    w = W()
    s = w.sale(2, "2000")
    iid = item_ids(s)[0]
    out, gate = [], threading.Barrier(2)

    def go():
        gate.wait()
        out.append(do_return(w, s, [line(iid, 2)], method="Cash", k=key()))

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(rid is not None for rid, _ in out) == [False, True]
    assert n_returns(w.bid) == 1
    assert stock(w.pid) == D("100")
    assert one("SELECT SUM(refund_amount) AS r FROM sale_returns WHERE business_id=%s", (w.bid,))["r"] == D("2000")


# ── validation: nothing is written on failure ────────────────────────────────

@pytest.mark.parametrize("lines_fn,reason,needle", [
    (lambda i: [], REASON, "at least one"),
    (lambda i: [line(i, 0)], REASON, "greater than zero"),
    (lambda i: [line(i, -1)], REASON, "greater than zero"),
    (lambda i: [line(i, "1.0001")], REASON, ""),                      # more than 3 decimals
    (lambda i: [line(i, 1, "lost")], REASON, "saleable or damaged"),
    (lambda i: [{"quantity": 1, "condition": "saleable"}], REASON, "not valid"),
    (lambda i: [line(i, 1)], "   ", "reason"),
    (lambda i: [line(10 ** 9, 1)], REASON, "not part of this sale"),
])
def test_invalid_returns_are_rejected_and_write_nothing(lines_fn, reason, needle):
    w = W()
    s = w.sale(2, "2000")
    rid, msg = do_return(w, s, lines_fn(item_ids(s)[0]), method="Cash", reason=reason)
    assert rid is None and needle.lower() in msg.lower()
    assert n_returns(w.bid) == 0 and stock(w.pid) == D("98")
    assert n_movements(w.bid, "sale_return") == 0


def test_item_from_another_sale_cannot_be_returned_against_this_sale():
    w = W()
    s1, s2 = w.sale(1, "1000"), w.sale(1, "1000")
    rid, msg = do_return(w, s1, [line(item_ids(s2)[0], 1)], method="Cash")
    assert rid is None and "not part of this sale" in msg


def test_preview_writes_nothing_and_matches_the_real_return():
    w = W()
    s = w.sale(3, "2000")
    iid = item_ids(s)[0]
    pv, err = preview_return(w.bid, w.uid, s, [line(iid, 2)])
    assert err is None
    assert (pv["return_value"], pv["debt_reduction"], pv["refund_amount"]) == (D("2000"), D("1000"), D("1000"))
    assert (pv["outstanding_before"], pv["outstanding_after"]) == (D("1000"), D("0"))
    assert n_returns(w.bid) == 0 and stock(w.pid) == D("97")
    rid, _ = do_return(w, s, [line(iid, 2)], method="Cash")
    r = one("SELECT return_value, debt_reduction, refund_amount FROM sale_returns WHERE id=%s", (rid,))
    assert (r["return_value"], r["debt_reduction"], r["refund_amount"]) == (D("2000"), D("1000"), D("1000"))
    bad, err2 = preview_return(w.bid, w.uid, s, [line(iid, 9)])
    assert bad is None and "Only" in err2


# ── interplay with write-offs, payments and the original records ─────────────

def test_a_written_off_sale_must_have_its_write_off_reversed_before_a_return():
    w = W()
    s = w.sale(2, "0")
    wid, m = write_off_debt(SOURCE_SALE, s, w.bid, w.uid, w.uid, "1000", WRITE_OFF_REASONS[0], "", key())
    assert wid, m
    iid = item_ids(s)[0]
    rid, msg = do_return(w, s, [line(iid, 1)])
    assert rid is None and "written-off" in msg
    ok, m = reverse_write_off(wid, w.bid, w.uid, w.uid, "Entered in error")
    assert ok, m
    rid, msg = do_return(w, s, [line(iid, 1)])
    assert rid, msg


def test_a_payment_cannot_exceed_what_is_still_owed_after_a_return():
    w = W()
    s = w.sale(2, "0")
    assert do_return(w, s, [line(item_ids(s)[0], 1)])[0]            # owes 1000 now
    ok, msg = record_payment(s, w.bid, w.uid, w.uid, "1500", "Cash", None)
    assert not ok
    ok, msg = record_payment(s, w.bid, w.uid, w.uid, "1000", "Cash", None)
    assert ok, msg
    assert owed(w) == D("0")


def test_a_return_never_edits_the_original_sale_items_or_payments():
    w = W()
    s = w.sale(3, "2000")
    snap = lambda: (
        [dict(r) for r in q("SELECT * FROM sales WHERE id=%s", (s,))],
        [dict(r) for r in q("SELECT * FROM sale_items WHERE sale_id=%s ORDER BY id", (s,))],
        [dict(r) for r in q("SELECT * FROM payments WHERE sale_id=%s ORDER BY id", (s,))],
    )
    before = snap()
    assert do_return(w, s, [line(item_ids(s)[0], 2)], method="Cash")[0]
    assert snap() == before


def test_the_actor_recorded_is_the_person_who_processed_the_return_not_the_owner():
    from test_phase5d_access import make_staff          # a real, active staff member who may process returns
    w = W()
    s = w.sale(2, "2000")
    actor, _mid = make_staff(w.bid, "manager")
    assert actor != w.uid
    rid, msg = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash", actor=actor)
    assert rid, msg
    assert one("SELECT created_by FROM sale_returns WHERE id=%s", (rid,))["created_by"] == actor
    assert one("SELECT created_by FROM inventory_movements WHERE business_id=%s AND movement_type='sale_return'",
               (w.bid,))["created_by"] == actor
    assert get_return(w.bid, w.uid, rid)["return"]["processed_by"] == \
        one("SELECT username FROM users WHERE id=%s", (actor,))["username"]


# ── reading, reports and reconciliation ──────────────────────────────────────

def test_returns_can_be_listed_and_read_back_with_items():
    w = W()
    s = w.sale(2, "2000")
    rid, _ = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash", note="Box was open")
    listed = get_returns(w.bid, w.uid)
    assert [r["id"] for r in listed] == [rid]
    assert get_returns(w.bid, w.uid, sale_id=s)[0]["reason"] == REASON
    rec = get_return(w.bid, w.uid, rid)
    assert rec["return"]["note"] == "Box was open" and rec["return"]["refund_amount"] == D("1000")
    assert [(i["product_name"], i["quantity"], i["condition"]) for i in rec["items"]] == [("Paracetamol", D("1"), "saleable")]
    assert get_return(w.bid, w.uid, 10 ** 9) is None
    assert any(r["id"] == s and r["has_returns"] for r in get_recent_sales(w.bid, w.uid))


def test_end_of_day_report_shows_refunds_but_not_debt_reductions_as_cash():
    w = W()
    paid = w.sale(2, "2000")
    credit = w.sale(2, "0")
    assert do_return(w, paid, [line(item_ids(paid)[0], 1)], method="Cash")[0]      # real cash refund
    assert do_return(w, credit, [line(item_ids(credit)[0], 1)])[0]                  # debt reduction only
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    rep = get_cash_basis_report(w.bid, w.uid, lo, hi)
    assert rep["refunds_paid"] == D("1000")
    assert rep["refunds_by_method"] == {"Cash": D("1000")}
    assert rep["net_cash_after_refunds"] == rep["operating_collected"] - D("1000")


def test_records_check_passes_after_returns():
    w = W()
    s1, s2, s3 = w.sale(3, "3000"), w.sale(3, "1000"), w.sale(2, "0")
    assert do_return(w, s1, [line(item_ids(s1)[0], 2)], method="Cash")[0]
    assert do_return(w, s2, [line(item_ids(s2)[0], 3, "damaged")], method="Cash")[0]
    assert do_return(w, s3, [line(item_ids(s3)[0], 2)])[0]
    res = reconcile_business(w.bid, w.uid)
    assert res["all_ok"], res["failed"]


# ── isolation between businesses ─────────────────────────────────────────────

def test_another_owner_cannot_read_or_create_returns_for_this_business():
    w = W()
    s = w.sale(2, "2000")
    rid, _ = do_return(w, s, [line(item_ids(s)[0], 1)], method="Cash")
    other = make_user()
    with pytest.raises(ReturnError):
        create_sale_return(w.bid, other, other, s, [line(item_ids(s)[0], 1)], REASON, "Cash", None, None)
    for fn in (lambda: get_returns(w.bid, other), lambda: get_return(w.bid, other, rid),
               lambda: get_sale_for_return(w.bid, other, s), lambda: preview_return(w.bid, other, s, [line(1, 1)]),
               lambda: get_recent_sales(w.bid, other)):
        with pytest.raises(ReturnError):
            fn()
    assert n_returns(w.bid) == 1


def test_a_sale_of_one_business_cannot_be_returned_through_another_business_of_the_same_owner():
    w = W()
    s = w.sale(2, "2000")
    bid2 = make_business(w.uid, "Second Shop")
    rid, msg = create_sale_return(bid2, w.uid, w.uid, s, [line(item_ids(s)[0], 1)], REASON, "Cash", None, None)
    assert rid is None and "Sale not found" in msg
    assert get_sale_for_return(bid2, w.uid, s) is None
    assert n_returns(w.bid) == 0 and n_returns(bid2) == 0
    assert stock(w.pid) == D("98")
