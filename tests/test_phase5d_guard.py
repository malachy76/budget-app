# Phase 5D, Batch 3 — permissions enforced in the SERVICE layer (guard.py).
# Real application code against a real throw-away PostgreSQL.
#
# The matrix test calls EVERY guarded service function as: a staff member with no permission,
# one with exactly the needed permission, a deactivated one, a staff member of another business,
# and the owner. The guard runs before the function body, so the calls use placeholder
# arguments: the question is only "was the caller allowed in?".
import inspect
import os
import sys
import threading
from decimal import Decimal as D

import pytest

import access
import guard
import permissions as P
from access import AccessDenied, MissingPermission, NotAMember
from guard import authorize, clear_acting, current_actor, guarded, set_acting
from helpers import World, q, one, make_user, make_business
import baddebt, business, customers, daily_report, inventory, reconcile, returns, sales, treatments

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase5d_access import make_staff            # noqa: E402

SERVICE_MODULES = [business, sales, inventory, customers, baddebt, treatments, returns, daily_report, reconcile]

# Public functions that are deliberately NOT guarded, and why.
EXEMPT = {
    "business.default_treatment_setting": "pure lookup by business type",
    "business.create_business": "creates the caller's own business; staff accounts are barred at the database",
    "business.get_user_businesses": "lists businesses by owner id; staff are never owners",
    "business.get_business": "ownership check used by every guarded function",
    "business.is_treatment_management_enabled": "a yes/no used to build menus; ownership-checked",
    "inventory.stock_status": "pure function on a product row",
    "inventory.expiry_status": "pure function on a product row",
    "baddebt.active_write_off_sql": "returns an SQL fragment",
    "returns.return_credit_sql": "returns an SQL fragment",
    "returns.split_return": "pure money rule",
    "daily_report.business_today": "pure date helper",
    "daily_report.day_bounds": "pure date helper",
    "daily_report.allocate_treatment_payments": "pure allocation maths",
    "daily_report.allocate_sale_events": "pure allocation maths",
}


@pytest.fixture(autouse=True)
def _no_acting_user_leaks_between_tests():
    clear_acting()
    yield
    clear_acting()


def staff_with(w, grants, **kw):
    uid, mid = make_staff(w.bid, "employee", grants=grants, **kw)
    return uid, mid


def counts(bid):
    return {t: one(f"SELECT COUNT(*) AS n FROM {t} WHERE business_id=%s", (bid,))["n"] for t in
            ("sales", "sale_items", "payments", "inventory_movements", "sale_returns", "products", "customers")}


def guarded_functions():
    out = []
    for mod in SERVICE_MODULES:
        for name, fn in inspect.getmembers(mod, inspect.isfunction):
            if fn.__module__ == mod.__name__ and not name.startswith("_"):
                out.append((f"{mod.__name__}.{name}", fn))
    return out


def call_with_placeholders(fn, w, owner, actor):
    kwargs = {}
    for name, p in inspect.signature(fn).parameters.items():
        if name == "business_id":
            kwargs[name] = w.bid
        elif name == "owner_user_id":
            kwargs[name] = owner
        elif name == "created_by_user_id":
            kwargs[name] = actor
        elif p.default is not inspect.Parameter.empty:
            continue
        elif name.endswith("_id") or name == "transaction_id":
            kwargs[name] = 1
        else:
            kwargs[name] = None
    return fn(**kwargs)


def passes_the_guard(fn, w, owner, actor):
    """True if the guard let the call in (whatever the function body then did)."""
    try:
        call_with_placeholders(fn, w, owner, actor)
    except AccessDenied:
        return False
    except Exception:
        return True                                   # got past the guard and failed later on the dummy arguments
    return True


# ══ coverage: nothing was forgotten ══════════════════════════════════════════

def test_every_public_service_function_is_guarded_or_explicitly_exempt_with_a_reason():
    unguarded = [n for n, fn in guarded_functions() if not hasattr(fn, "__guard__") and n not in EXEMPT]
    assert unguarded == [], f"public service functions with no permission guard: {unguarded}"
    stale = [n for n in EXEMPT if n not in dict(guarded_functions())]
    assert stale == [], f"EXEMPT lists functions that do not exist: {stale}"
    still_guarded = [n for n in EXEMPT if hasattr(dict(guarded_functions())[n], "__guard__")]
    assert still_guarded == [], f"exempt but guarded: {still_guarded}"
    assert all(EXEMPT.values())


def test_guard_permission_names_are_real_and_owner_only_ones_are_used_only_for_settings():
    seen = {}
    for name, fn in guarded_functions():
        g = getattr(fn, "__guard__", None)
        if not g:
            continue
        assert g["permissions"], f"{name} has no permission"
        for p in g["permissions"]:
            assert P.is_valid_permission(p), (name, p)
            if p in P.OWNER_ONLY_PERMISSIONS:
                seen[name] = p
        for perm, fields in g["redact"]:
            assert P.is_valid_permission(perm) and fields
    assert seen == {"business.set_treatment_management": "manage_settings"}


def test_the_financial_actions_demanded_by_the_brief_are_each_guarded_by_their_own_permission():
    want = {
        sales.create_sale: "record_sales", returns.create_sale_return: "process_returns",
        customers.record_payment: "receive_debt_payments", customers.reverse_payment: "reverse_payments",
        inventory.adjust_stock: "adjust_stock", inventory.set_product_cost: "set_product_cost",
        inventory.delete_product: "delete_products", inventory.create_product: "add_products",
        treatments.record_dispensing: "dispense_treatments",
        treatments.record_treatment_payment: "receive_treatment_payments",
        treatments.reverse_treatment_payment: "reverse_payments", treatments.create_treatment: "record_treatments",
        baddebt.write_off_debt: "manage_bad_debts", baddebt.reverse_write_off: "manage_bad_debts",
        baddebt.record_recovery: "manage_bad_debts", sales.get_stock_sales_profit_summary: "view_profit",
        daily_report.get_cash_basis_report: "view_daily_reports", reconcile.reconcile_business: "view_financial_summaries",
        customers.get_credit_summary: "view_customer_debts", sales.get_today_sales_summary: "view_sales_totals",
    }
    for fn, perm in want.items():
        assert fn.__guard__["permissions"] == (perm,) and not fn.__guard__["any_of"], fn.__name__


def test_guarded_functions_keep_their_names_docs_and_signatures():
    assert sales.create_sale.__name__ == "create_sale" and "Phase" in (sales.create_sale.__doc__ or "Phase")
    assert list(inspect.signature(sales.create_sale).parameters)[:3] == ["business_id", "owner_user_id", "created_by_user_id"]


def test_the_decorator_refuses_a_function_that_cannot_be_checked():
    with pytest.raises(TypeError, match="business_id"):
        @guarded("view_sales")
        def nope(owner_user_id):
            pass
    with pytest.raises(TypeError, match="owner_user_id"):
        @guarded("view_sales")
        def nope2(business_id):
            pass


# ══ the matrix: every guarded function × five kinds of caller ═════════════════

GUARDED = [(n, f) for n, f in guarded_functions() if hasattr(f, "__guard__")]


@pytest.mark.parametrize("name,fn", GUARDED, ids=[n for n, _ in GUARDED])
def test_matrix_staff_without_the_permission_are_refused_before_anything_happens(name, fn):
    w = World()
    uid, _ = staff_with(w, grants=[])
    other = World()
    other_staff, _ = staff_with(other, grants=list(P.GRANTABLE_PERMISSIONS))
    before = counts(w.bid)
    set_acting(uid)
    with pytest.raises(MissingPermission):                        # (a) a member with nothing
        call_with_placeholders(fn, w, w.uid, uid)
    set_acting(other_staff)
    with pytest.raises(NotAMember):                               # (b) a member of ANOTHER business, however powerful
        call_with_placeholders(fn, w, w.uid, other_staff)
    assert counts(w.bid) == before


@pytest.mark.parametrize("name,fn", GUARDED, ids=[n for n, _ in GUARDED])
def test_matrix_staff_with_exactly_the_needed_permission_get_in_and_others_still_do_not(name, fn):
    w = World()                                                    # a pharmacy: Treatment Management is on
    g = fn.__guard__
    for needed in g["permissions"]:
        if needed in P.OWNER_ONLY_PERMISSIONS:
            continue                                               # nobody but the owner may hold these
        uid, _ = staff_with(w, grants=[needed])
        set_acting(uid)
        assert passes_the_guard(fn, w, w.uid, uid), (name, needed)
        if not g["any_of"] and len(g["permissions"]) > 1:
            pytest.fail("multi-permission guards must be any_of")
    # holding a DIFFERENT permission is not enough
    unrelated = next(p for p in P.GRANTABLE_PERMISSIONS if p not in g["permissions"])
    uid, _ = staff_with(w, grants=[unrelated])
    set_acting(uid)
    assert not passes_the_guard(fn, w, w.uid, uid), name


@pytest.mark.parametrize("name,fn", GUARDED, ids=[n for n, _ in GUARDED])
def test_matrix_deactivated_staff_are_refused_and_the_owner_is_always_let_in(name, fn):
    w = World()
    g = fn.__guard__
    perm = next(p for p in g["permissions"] if p not in P.OWNER_ONLY_PERMISSIONS) if any(
        p not in P.OWNER_ONLY_PERMISSIONS for p in g["permissions"]) else None
    if perm:
        uid, mid = staff_with(w, grants=[perm])
        set_acting(uid)
        assert passes_the_guard(fn, w, w.uid, uid)
        q("UPDATE business_members SET status='inactive' WHERE id=%s", (mid,))
        with pytest.raises(NotAMember):                            # the very next call
            call_with_placeholders(fn, w, w.uid, uid)
    clear_acting()
    assert passes_the_guard(fn, w, w.uid, w.uid), name             # the owner


# ══ authorize(): the rules themselves ════════════════════════════════════════

def test_owner_path_is_untouched_and_costs_no_extra_work():
    w = World()
    assert authorize(("record_sales",), w.bid, w.uid) is None
    assert authorize(("record_sales",), w.bid, w.uid, created_by_user_id=w.uid) is None
    assert authorize(("manage_settings",), w.bid, w.uid, w.uid) is None


def test_staff_must_belong_to_the_business_and_name_the_real_owner():
    w, other = World(), World()
    uid, _ = staff_with(w, grants=["record_sales"])
    set_acting(uid)
    assert authorize(("record_sales",), w.bid, w.uid).user_id == uid
    with pytest.raises(NotAMember):
        authorize(("record_sales",), other.bid, other.uid)         # their own owner id, someone else's business
    with pytest.raises(NotAMember):
        authorize(("record_sales",), w.bid, other.uid)             # right business, wrong owner id
    with pytest.raises(NotAMember):
        authorize(("record_sales",), w.bid, None)
    with pytest.raises(NotAMember):
        authorize(("record_sales",), 10 ** 12, w.uid)
    with pytest.raises(NotAMember):
        authorize(("record_sales",), w.bid + 0.5, w.uid)           # strict ids


def test_any_of_versus_all_of_and_membership_only():
    w = World()
    uid, _ = staff_with(w, grants=["view_sales"])
    set_acting(uid)
    assert authorize(("view_sales", "view_profit"), w.bid, w.uid, any_of=True)
    with pytest.raises(MissingPermission):
        authorize(("view_sales", "view_profit"), w.bid, w.uid)
    assert authorize((), w.bid, w.uid)                              # any active member
    with pytest.raises(access.UnknownPermission):
        authorize(("view_everything",), w.bid, w.uid)


def test_without_an_ambient_user_a_named_creator_is_checked_as_the_actor():
    w = World()
    cashier, _ = staff_with(w, grants=["record_sales"])
    nobody = make_user()
    assert authorize(("record_sales",), w.bid, w.uid, created_by_user_id=cashier).user_id == cashier
    with pytest.raises(MissingPermission):
        authorize(("adjust_stock",), w.bid, w.uid, created_by_user_id=cashier)
    with pytest.raises(NotAMember):                                 # a plain user is neither owner nor staff
        authorize(("record_sales",), w.bid, w.uid, created_by_user_id=nobody)


# ══ the ambient acting user ═════════════════════════════════════════════════

def test_ambient_actor_binds_every_call_even_if_the_caller_passes_the_owners_id_everywhere():
    w = World()
    uid, _ = staff_with(w, grants=["view_sales"])
    set_acting(uid)
    assert current_actor() == uid
    # a page that wrongly hands the owner's id as the creator cannot make staff act AS the owner
    with pytest.raises(MissingPermission):
        authorize(("view_sales",), w.bid, w.uid, created_by_user_id=w.uid)
    # and reads that name nobody are still checked against the staff member, not treated as the owner's
    with pytest.raises(MissingPermission):
        sales.get_stock_sales_profit_summary(w.bid, w.uid, None, None)
    clear_acting()
    assert current_actor() is None
    assert authorize(("view_profit",), w.bid, w.uid) is None        # the owner again


def test_ambient_actor_does_not_leak_into_other_threads_or_survive_clear():
    w = World()
    uid, _ = staff_with(w, grants=[])
    set_acting(uid)
    seen = {}
    t = threading.Thread(target=lambda: seen.setdefault("actor", current_actor()))
    t.start(); t.join()
    assert seen["actor"] is None                                    # another run/thread starts with nobody acting
    clear_acting()
    assert current_actor() is None


def test_permission_and_status_changes_apply_to_the_very_next_call():
    w = World()
    uid, mid = staff_with(w, grants=["view_sales_totals"])
    set_acting(uid)
    assert sales.get_today_sales_summary(w.bid, w.uid) is not None
    q("DELETE FROM business_member_permissions WHERE member_id=%s", (mid,))
    with pytest.raises(MissingPermission):
        sales.get_today_sales_summary(w.bid, w.uid)
    q("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'view_sales_totals')", (mid, w.bid))
    assert sales.get_today_sales_summary(w.bid, w.uid) is not None
    q("UPDATE business_members SET status='inactive' WHERE id=%s", (mid,))
    with pytest.raises(NotAMember):
        sales.get_today_sales_summary(w.bid, w.uid)


# ══ staff doing real financial work: allowed, recorded under THEIR name ══════

def test_a_cashier_records_a_sale_and_a_payment_recorded_under_their_own_name():
    w = World(price="1000", cost="600", stock="50")
    cashier, _ = make_staff(w.bid, "cashier")
    set_acting(cashier)
    sid, msg = sales.create_sale(w.bid, w.uid, cashier, [{"product_id": w.pid, "quantity": 3}], None, "1000", "Cash",
                                 customer_name="Ada Obi", customer_phone="08012345678")
    assert sid, msg
    assert one("SELECT created_by FROM sales WHERE id=%s", (sid,))["created_by"] == cashier
    assert one("SELECT created_by FROM payments WHERE sale_id=%s", (sid,))["created_by"] == cashier
    assert one("SELECT created_by FROM inventory_movements WHERE business_id=%s AND movement_type='sale'", (w.bid,))["created_by"] == cashier
    ok, msg = customers.record_payment(sid, w.bid, w.uid, cashier, "500", "Cash", None)
    assert ok, msg
    assert one("SELECT created_by FROM payments WHERE sale_id=%s ORDER BY id DESC", (sid,))["created_by"] == cashier
    assert all(r["created_by"] != w.uid for r in q("SELECT created_by FROM payments WHERE sale_id=%s", (sid,)))
    assert customers.get_credit_summary(w.bid, w.uid)["total_outstanding"] == D("1500")


def test_recording_a_sale_under_the_owners_name_while_staff_is_acting_is_refused():
    w = World()
    cashier, _ = make_staff(w.bid, "cashier")
    set_acting(cashier)
    before = counts(w.bid)
    with pytest.raises(MissingPermission):
        sales.create_sale(w.bid, w.uid, w.uid, [{"product_id": w.pid, "quantity": 1}], None, "1000", "Cash")
    assert counts(w.bid) == before


def test_a_cashier_cannot_do_what_the_cashier_role_does_not_include():
    w = World()
    s = w.sale(2, "2000")
    cashier, _ = make_staff(w.bid, "cashier")
    set_acting(cashier)
    iid = one("SELECT id FROM sale_items WHERE sale_id=%s", (s,))["id"]
    pay = one("SELECT id FROM payments WHERE sale_id=%s", (s,))["id"]
    before, stock = counts(w.bid), one("SELECT current_stock FROM products WHERE id=%s", (w.pid,))["current_stock"]
    attempts = [
        lambda: returns.create_sale_return(w.bid, w.uid, cashier, s, [{"sale_item_id": iid, "quantity": 1, "condition": "saleable"}], "x", "Cash", None, None),
        lambda: customers.reverse_payment(pay, w.bid, w.uid, cashier, "mistake", None),
        lambda: inventory.adjust_stock(w.pid, w.bid, w.uid, cashier, "add", 5, "New delivery / Purchase", "100", None),
        lambda: inventory.set_product_cost(w.pid, w.bid, w.uid, cashier, "1", None),
        lambda: inventory.delete_product(w.pid, w.bid, w.uid),
        lambda: inventory.create_product(w.bid, w.uid, cashier, "Hack", None, None, "piece", "1", "2", "3", 0, None),
        lambda: baddebt.write_off_debt(baddebt.SOURCE_SALE, s, w.bid, w.uid, cashier, "1", baddebt.WRITE_OFF_REASONS[0], "", None),
        lambda: sales.get_stock_sales_profit_summary(w.bid, w.uid, None, None),
        lambda: inventory.get_movement_history(w.pid, w.bid, w.uid),        # cashier template has view_inventory: allowed...
        lambda: reconcile.reconcile_business(w.bid, w.uid),
        lambda: business.set_treatment_management(w.bid, w.uid, False),
        lambda: treatments.record_dispensing(1, w.bid, w.uid, cashier, 1, None, None),
    ]
    results = []
    for a in attempts:
        try:
            a()
            results.append("allowed")
        except MissingPermission:
            results.append("refused")
    # return, reverse payment, adjust stock, set cost, delete, add product, write-off, profit: all refused;
    # movement history is allowed (the cashier template has view_inventory); records check, settings, dispensing: refused
    assert results == ["refused"] * 8 + ["allowed", "refused", "refused", "refused"]
    assert counts(w.bid) == before
    assert one("SELECT current_stock FROM products WHERE id=%s", (w.pid,))["current_stock"] == stock
    assert one("SELECT purchase_price FROM products WHERE id=%s", (w.pid,))["purchase_price"] == D("600")


def test_a_manager_can_process_returns_and_adjust_stock_under_their_own_name_but_not_see_profit():
    w = World()
    s = w.sale(2, "2000")
    mgr, _ = make_staff(w.bid, "manager")
    set_acting(mgr)
    iid = one("SELECT id FROM sale_items WHERE sale_id=%s", (s,))["id"]
    rid, msg = returns.create_sale_return(w.bid, w.uid, mgr, s, [{"sale_item_id": iid, "quantity": 1, "condition": "saleable"}], "Wrong size", "Cash", None, None)
    assert rid, msg
    assert one("SELECT created_by FROM sale_returns WHERE id=%s", (rid,))["created_by"] == mgr
    ok, msg = inventory.adjust_stock(w.pid, w.bid, w.uid, mgr, "remove", 1, "Damaged", None, None)
    assert ok, msg
    assert one("SELECT created_by FROM inventory_movements WHERE business_id=%s AND movement_type='damaged'", (w.bid,))["created_by"] == mgr
    with pytest.raises(MissingPermission):
        sales.get_stock_sales_profit_summary(w.bid, w.uid, None, None)
    with pytest.raises(MissingPermission):
        inventory.delete_product(w.pid, w.bid, w.uid)
    with pytest.raises(MissingPermission):
        inventory.set_product_cost(w.pid, w.bid, w.uid, mgr, "1", None)


def test_duplicate_submission_protection_still_works_for_staff():
    w = World()
    cashier, _ = make_staff(w.bid, "cashier")
    set_acting(cashier)
    args = (w.bid, w.uid, cashier, [{"product_id": w.pid, "quantity": 1}], None, "1000", "Cash")
    s1, _ = sales.create_sale(*args, idempotency_key="dup-key-1")
    s2, msg = sales.create_sale(*args, idempotency_key="dup-key-1")
    assert s1 and s1 == s2
    assert one("SELECT COUNT(*) AS n FROM sales WHERE business_id=%s", (w.bid,))["n"] == 1


def test_treatment_work_follows_both_the_permission_and_the_businesss_treatment_setting():
    w = World()                                                      # pharmacy: Treatment Management on
    nurse, _ = make_staff(w.bid, "employee", grants=["view_treatments", "record_treatments"])
    set_acting(nurse)
    assert treatments.get_treatments(w.bid, w.uid) is not None
    with pytest.raises(MissingPermission):
        treatments.record_dispensing(1, w.bid, w.uid, nurse, 1, None, None)         # not granted
    assert business.set_treatment_management.__guard__["permissions"] == ("manage_settings",)
    clear_acting()
    assert business.set_treatment_management(w.bid, w.uid, False)[0]
    set_acting(nurse)
    with pytest.raises(MissingPermission):                                         # the feature is off: treatment permissions vanish
        treatments.get_treatments(w.bid, w.uid)


def test_staff_can_never_change_business_settings_even_a_manager_with_every_grantable_permission():
    w = World()
    mgr, _ = make_staff(w.bid, "manager", grants=list(P.GRANTABLE_PERMISSIONS))
    set_acting(mgr)
    with pytest.raises(MissingPermission):
        business.set_treatment_management(w.bid, w.uid, False)
    assert one("SELECT treatment_management_enabled FROM businesses WHERE id=%s", (w.bid,))["treatment_management_enabled"] is True


# ══ redaction: allowed to look, but money fields stay hidden ═════════════════

def test_cost_prices_are_hidden_from_staff_who_may_not_see_them():
    w = World(price="1000", cost="600", stock="50")
    s = w.sale(2, "2000")
    clerk, _ = staff_with(w, grants=["view_inventory", "view_sales"])
    set_acting(clerk)
    p = inventory.get_product(w.pid, w.bid, w.uid)
    assert (p["name"], p["selling_price"], p["current_stock"]) == ("Paracetamol", D("1000"), D("48"))
    assert p["purchase_price"] is None and p["cost_known"] is None
    assert all(r["purchase_price"] is None for r in inventory.get_products(w.bid, w.uid))
    summ = inventory.get_inventory_summary(w.bid, w.uid)
    assert summ["inventory_value"] is None and summ["unknown_cost_products"] is None and summ["total_products"] == 1
    assert all(m["unit_cost"] is None for m in inventory.get_movement_history(w.pid, w.bid, w.uid))
    assert all(i["unit_cost"] is None and i["cost_known"] is None for i in customers.get_sale_items(s, w.bid, w.uid))
    assert one("SELECT purchase_price FROM products WHERE id=%s", (w.pid,))["purchase_price"] == D("600")   # database untouched


def test_cost_prices_are_visible_to_staff_who_may_see_them_and_to_the_owner():
    w = World(price="1000", cost="600", stock="50")
    s = w.sale(2, "2000")
    boss_of_stock, _ = staff_with(w, grants=["view_inventory", "view_cost_prices", "view_sales"])
    set_acting(boss_of_stock)
    assert inventory.get_product(w.pid, w.bid, w.uid)["purchase_price"] == D("600")
    assert inventory.get_inventory_summary(w.bid, w.uid)["inventory_value"] == D("28800.00")
    assert any(i["unit_cost"] == D("600") for i in customers.get_sale_items(s, w.bid, w.uid))
    clear_acting()
    assert inventory.get_product(w.pid, w.bid, w.uid)["purchase_price"] == D("600")                          # owner


def test_profit_figures_are_hidden_from_the_daily_report_unless_view_profit_is_granted():
    from datetime import date, timedelta
    w = World(price="1000", cost="600")
    w.sale(2, "2000")
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    secret = ("cogs_on_collected", "gross_margin_pct", "realised_gross_profit", "profit_incomplete",
              "revenue_with_unknown_cost", "unknown_cost_items", "unknown_cost_sales", "unknown_cost_treatments")
    owner_view = daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)
    assert owner_view["realised_gross_profit"] == D("800") and owner_view["cogs_on_collected"] == D("1200")
    plain, _ = staff_with(w, grants=["view_daily_reports"])
    set_acting(plain)
    rep = daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)
    assert rep["operating_collected"] == owner_view["operating_collected"] and rep["sales_count"] == 1
    assert all(rep[k] is None for k in secret)
    withp, _ = staff_with(w, grants=["view_daily_reports", "view_profit"])
    set_acting(withp)
    assert daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)["realised_gross_profit"] == D("800")


def test_what_customers_owe_is_hidden_from_staff_who_may_only_see_customers():
    w = World()
    w.sale(3, "0")
    names_only, _ = staff_with(w, grants=["view_customers"])
    set_acting(names_only)
    rows = customers.get_customers_with_balance(w.bid, w.uid)
    assert len(rows) == 1 and rows[0]["name"]
    assert all(r["total_outstanding"] is None and r["stock_sale_outstanding"] is None and r["unpaid_sales_count"] is None for r in rows)
    with pytest.raises(MissingPermission):
        customers.get_credit_summary(w.bid, w.uid)
    with_debts, _ = staff_with(w, grants=["view_customers", "view_customer_debts"])
    set_acting(with_debts)
    assert customers.get_customers_with_balance(w.bid, w.uid)[0]["total_outstanding"] == D("3000")
    assert customers.get_credit_summary(w.bid, w.uid)["total_outstanding"] == D("3000")


def test_the_owner_is_never_redacted():
    w = World(price="1000", cost="600")
    w.sale(1, "0")
    assert inventory.get_products(w.bid, w.uid)[0]["purchase_price"] == D("600")
    assert customers.get_customers_with_balance(w.bid, w.uid)[0]["total_outstanding"] == D("1000")
    from datetime import date, timedelta
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    assert sales.get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)["gross_profit"] is not None


def test_a_function_called_from_inside_another_guarded_function_is_authorised_once_at_the_outer_call():
    w = World()
    w.sale(2, "500")
    auditor, _ = staff_with(w, grants=["view_financial_summaries"])           # no view_customer_debts, no view_daily_reports
    set_acting(auditor)
    res = reconcile.reconcile_business(w.bid, w.uid)                          # reads the credit summary and the report internally
    assert res["all_ok"], res["failed"]
    with pytest.raises(MissingPermission):
        customers.get_credit_summary(w.bid, w.uid)                            # called directly, it is still refused
    assert guard._inside.get() is False                                       # the 'inside' flag is always reset


def test_the_inside_flag_is_reset_even_when_a_guarded_function_fails():
    w = World()
    stranger = make_user()
    with pytest.raises(returns.ReturnError):                                  # the owner-path guard lets it in; the body refuses
        returns.get_returns(w.bid, stranger)
    assert guard._inside.get() is False
    with pytest.raises(NotAMember):                                           # a refusal by the guard itself
        set_acting(stranger)
        returns.get_returns(w.bid, w.uid)
    assert guard._inside.get() is False


# ══ app.py wiring ═══════════════════════════════════════════════════════════

def test_app_clears_the_acting_user_on_every_run_and_sets_it_for_staff_before_the_staff_area():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "app.py"), encoding="utf-8").read()
    assert "from guard     import set_acting, clear_acting" in src
    clear_at, create_at = src.index("\nclear_acting()"), src.index("\ncreate_tables()")
    assert clear_at < create_at                                               # first thing each run
    gate = src.index('if user.get("account_type") == "staff":')
    assert gate < src.index("set_acting(user_id)", gate) < src.index("render_staff_area(user_id, cookies)", gate)
