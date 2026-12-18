# Phase 5D, Batch 4 — staff navigation, page gate, acting-user binding and the extra
# service-layer redactions. Real application code against a real throw-away PostgreSQL.
# (The pages themselves are exercised under real Streamlit in tests/ui_smoke_5d_batch4.py.)
import os
import sys
from datetime import date, timedelta
from decimal import Decimal as D

import pytest
import streamlit as st

import access
import guard
import page_access as pa
import permissions as P
import staff
from access import AccessDenied, MissingPermission, NotAMember
from business import create_business, set_treatment_management
from guard import clear_acting, current_actor, set_acting
from helpers import World, q, one, make_user
import customers, daily_report, treatments

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase5d_access import make_staff            # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OWNER_NAV_ORDER = ["Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns",
                   "Customers / Credit", "End-of-Day Summary", "Bad Debts", "Treatment Management", "Staff Management", "Activity History"]


@pytest.fixture(autouse=True)
def _clean_run_state():
    clear_acting()
    pa._PAGE_CTX.set(None)
    st.session_state.clear()
    st.messages.clear()
    yield
    clear_acting()
    pa._PAGE_CTX.set(None)
    st.session_state.clear()


def staff_with(w, grants, **kw):
    return make_staff(w.bid, "employee", grants=grants, **kw)


def effective(uid):
    return staff.get_staff_session_state(uid)["permissions"]


def messages(kind):
    return [m for k, m in st.messages if k == kind]


# ══ navigation is built from stored permissions ══════════════════════════════

def test_registry_uses_real_permissions_and_the_owners_existing_menu_names_in_the_same_order():
    assert list(pa.PAGE_ORDER) == OWNER_NAV_ORDER
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    owner_pages = ['"Business Home"', '"Products / Inventory"', '"Sales / Point of Sale"', '"Sales Returns"',
                   '"Customers / Credit"', '"End-of-Day Summary"', '"Bad Debts"']
    assert 'business_pages = [' + ", ".join(owner_pages) + ']' in src          # owner menu unchanged
    assert 'business_pages.append("Treatment Management")' in src
    assert 'business_pages.append("Staff Management")' in src                          # Phase 5D Batch 5: owner-only addition
    assert 'business_pages.append("Activity History")' in src                          # Phase 5D Batch 6: owner-only addition
    for page, needs in pa.PAGE_REQUIREMENTS.items():
        assert needs and all(P.is_valid_permission(n) for n in needs)


def test_cashier_manager_and_employee_templates_give_exactly_these_pages():
    w = World()
    cashier, _ = make_staff(w.bid, "cashier")
    manager, _ = make_staff(w.bid, "manager")
    employee, _ = make_staff(w.bid, "employee")
    assert pa.allowed_pages(effective(cashier)) == ["Products / Inventory", "Sales / Point of Sale", "Sales Returns",
                                                    "Customers / Credit"]          # Returns is view-only for a cashier
    assert pa.allowed_pages(effective(manager)) == ["Business Home", "Products / Inventory", "Sales / Point of Sale",
                                                    "Sales Returns", "Customers / Credit", "End-of-Day Summary",
                                                    "Treatment Management"]
    assert pa.allowed_pages(effective(employee)) == []
    for uid in (cashier, manager, employee):                                       # owner-only pages are never offered to staff
        assert not {"Staff Management", "Activity History"} & set(pa.allowed_pages(effective(uid)))
    assert not {"Staff Management", "Activity History"} & set(pa.allowed_pages(P.GRANTABLE_PERMISSIONS))


def test_navigation_follows_the_stored_permissions_not_the_role_name():
    w = World()
    # a 'cashier' whom the owner customised to nothing but reports
    uid, mid = make_staff(w.bid, "cashier", grants=["view_daily_reports"])
    assert pa.allowed_pages(effective(uid)) == ["End-of-Day Summary"]
    # an 'employee' who was given a lot
    emp, _ = make_staff(w.bid, "employee", grants=["record_sales", "view_bad_debts", "view_customer_debts"])
    assert pa.allowed_pages(effective(emp)) == ["Sales / Point of Sale", "Customers / Credit", "Bad Debts"]
    # no page without a permission that opens it
    stray, _ = make_staff(w.bid, "manager", grants=["adjust_stock", "add_products"])       # actions but no view_inventory
    assert pa.allowed_pages(effective(stray)) == []


def test_changing_permissions_changes_the_navigation_on_the_next_run():
    w = World()
    uid, mid = make_staff(w.bid, "employee", grants=["record_sales"])
    assert pa.allowed_pages(effective(uid)) == ["Sales / Point of Sale"]
    assert staff.set_staff_permissions(w.uid, w.bid, mid, ["view_inventory", "view_bad_debts"])[0]
    assert pa.allowed_pages(effective(uid)) == ["Products / Inventory", "Bad Debts"]
    assert staff.set_staff_permissions(w.uid, w.bid, mid, [])[0]
    assert pa.allowed_pages(effective(uid)) == []


def test_treatment_page_needs_both_the_permission_and_treatment_management():
    owner = make_user()
    bid, _ = create_business(owner, "Corner Mart", "Mini Mart")                    # Treatment Management OFF
    res, msg = staff.create_staff(owner, bid, "Kemi Ade", None, "employee", "kemi.treat", temp_password="Str0ng!Pass",
                                  permissions=["view_treatments", "view_sales"])
    assert res, msg
    assert staff.staff_change_own_password(res["user_id"], "Str0ng!Pass", "N3w!Passw0rd")[0]
    assert "Treatment Management" not in pa.allowed_pages(effective(res["user_id"]))
    assert set_treatment_management(bid, owner, True)[0]
    assert "Treatment Management" in pa.allowed_pages(effective(res["user_id"]))
    assert set_treatment_management(bid, owner, False)[0]
    assert "Treatment Management" not in pa.allowed_pages(effective(res["user_id"]))


# ══ the page context: from the database, never from the session ═════════════

def test_a_staff_members_business_comes_from_their_membership_not_the_session():
    w, other = World(), World()
    uid, _ = staff_with(w, ["view_inventory"])
    ctx = pa.resolve_page_context(uid, session_business_id=other.bid)               # tampered session value
    assert (ctx.business_id, ctx.owner_user_id, ctx.actor_user_id, ctx.is_owner) == (w.bid, w.uid, uid, False)
    assert pa.resolve_page_context(uid, None).business_id == w.bid
    assert pa.resolve_page_context(uid, "garbage").business_id == w.bid


def test_an_owner_only_gets_a_business_they_own_from_the_session():
    w, other = World(), World()
    assert pa.resolve_page_context(w.uid, w.bid).is_owner
    assert pa.resolve_page_context(w.uid, str(w.bid)).business_id == w.bid
    assert pa.resolve_page_context(w.uid, other.bid) is None                         # someone else's business
    assert pa.resolve_page_context(w.uid, None) is None
    assert pa.resolve_page_context(w.uid, w.bid + 0.5) is None
    assert pa.resolve_page_context(make_user(), w.bid) is None
    for junk in (None, "x", True, 1.5, 10 ** 12):
        assert pa.resolve_page_context(junk, w.bid) is None


def test_deactivated_and_password_pending_staff_get_no_context():
    w = World()
    uid, mid = staff_with(w, ["view_inventory"])
    assert pa.resolve_page_context(uid) is not None
    q("UPDATE business_members SET status='inactive' WHERE id=%s", (mid,))
    assert pa.resolve_page_context(uid) is None
    q("UPDATE business_members SET status='active' WHERE id=%s", (mid,))
    q("UPDATE users SET must_change_password=TRUE WHERE id=%s", (uid,))
    assert pa.resolve_page_context(uid) is None


# ══ the page gate ════════════════════════════════════════════════════════════

def test_the_gate_lets_in_staff_with_a_permission_and_binds_them_as_the_acting_user():
    w = World()
    uid, _ = staff_with(w, ["view_inventory"])
    assert current_actor() is None                                                  # a page called directly, no staff area
    ctx = pa.require_page(uid, pa.INVENTORY)
    assert ctx and (ctx.business_id, ctx.owner_user_id, ctx.actor_user_id) == (w.bid, w.uid, uid)
    assert current_actor() == uid                                                   # now every guarded call is checked as them
    assert pa.acting_user_id(w.uid) == uid
    assert st.messages == []


def test_a_directly_called_page_cannot_act_as_the_owner():
    """Without the binding a page would pass the owner's id and the service guard would treat it as the owner."""
    from sales import get_stock_sales_profit_summary
    w = World()
    uid, _ = staff_with(w, ["view_inventory"])
    assert pa.require_page(uid, pa.INVENTORY)
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    with pytest.raises(MissingPermission):
        get_stock_sales_profit_summary(w.bid, w.uid, lo, hi)                        # staff: no view_profit


def test_the_gate_refuses_a_page_without_permission_with_a_plain_message():
    w = World()
    uid, _ = staff_with(w, ["view_inventory"])
    assert pa.require_page(uid, pa.BAD_DEBTS) is None
    assert messages("warning") == [pa.MSG_NO_PERMISSION]
    assert pa.MSG_NO_PERMISSION == "You do not have permission to access this feature."
    assert pa.can("view_inventory") is False                                        # a refused gate leaves nothing open


def test_the_gate_refuses_deactivated_staff_and_an_unrelated_session_identity():
    w = World()
    uid, mid = staff_with(w, ["view_inventory"])
    other_uid, _ = staff_with(w, ["view_inventory"])
    q("UPDATE business_members SET status='inactive' WHERE id=%s", (mid,))
    assert pa.require_page(uid, pa.INVENTORY) is None
    assert messages("warning") == [pa.MSG_NOT_ACTIVE]
    st.messages.clear()
    set_acting(other_uid)                                                           # someone else's identity is bound
    assert pa.require_page(uid, pa.INVENTORY) is None
    assert messages("error") == [pa.MSG_NO_PERMISSION]


def test_an_owner_is_never_bound_to_a_staff_identity_and_cannot_be_hijacked():
    w = World()
    uid, _ = staff_with(w, ["view_inventory"])
    st.session_state["active_business_id"] = w.bid
    set_acting(uid)
    assert pa.require_page(w.uid, pa.INVENTORY) is None                            # staff is bound but the owner is asking
    clear_acting()
    ctx = pa.require_page(w.uid, pa.INVENTORY)
    assert ctx.is_owner and current_actor() is None and pa.acting_user_id(w.uid) == w.uid


def test_the_owner_opens_every_page_exactly_as_before_and_gets_the_original_no_business_message():
    w = World()
    st.session_state["active_business_id"] = w.bid
    for page in OWNER_NAV_ORDER:
        ctx = pa.require_page(w.uid, page)
        assert ctx and ctx.is_owner and ctx.can("manage_staff") and ctx.can("view_profit")
    assert st.messages == []
    st.session_state["active_business_id"] = None
    assert pa.require_page(w.uid, pa.SALES) is None
    assert messages("info") == ["Select or create a business first, from Business Home."]
    st.messages.clear()
    other = World()
    st.session_state["active_business_id"] = other.bid                              # someone else's business id in the session
    assert pa.require_page(w.uid, pa.SALES) is None


def test_a_staff_session_value_for_the_business_cannot_reach_another_business():
    w, other = World(), World()
    uid, _ = staff_with(w, ["view_inventory"])
    st.session_state["active_business_id"] = other.bid
    ctx = pa.require_page(uid, pa.INVENTORY)
    assert ctx.business_id == w.bid and ctx.owner_user_id == w.uid


# ══ can(), acting_user_id(), technical_details(), friendly_denials() ═════════

def test_can_is_fail_closed_and_follows_permissions_for_staff_but_never_limits_the_owner():
    w = World()
    assert pa.can("view_inventory") is False                                        # no gate has run
    uid, _ = staff_with(w, ["view_inventory", "adjust_stock"])
    pa.require_page(uid, pa.INVENTORY)
    assert pa.can("adjust_stock") and not pa.can("delete_products") and not pa.can("view_cost_prices")
    with pytest.raises(access.UnknownPermission):
        pa.can("fly_plane")
    clear_acting(); st.session_state["active_business_id"] = w.bid
    pa.require_page(w.uid, pa.INVENTORY)
    assert pa.can("delete_products") and pa.can("view_cost_prices")
    owner = make_user()
    mart, _ = create_business(owner, "Corner Mart", "Mini Mart")                    # Treatment Management off
    st.session_state["active_business_id"] = mart
    pa.require_page(owner, pa.INVENTORY)
    assert pa.can("view_treatments") is True                                         # the owner's existing screens decide, unchanged


def test_technical_text_is_shown_to_owners_but_never_to_staff():
    w = World()
    st.session_state["active_business_id"] = w.bid
    pa.require_page(w.uid, pa.INVENTORY)
    pa.technical_details(RuntimeError("secret table detail"))
    assert messages("code") == ["secret table detail"]
    st.messages.clear()
    uid, _ = staff_with(w, ["view_inventory"])
    clear_acting()
    pa.require_page(uid, pa.INVENTORY)
    pa.technical_details(RuntimeError("secret table detail"))
    assert messages("code") == []
    pa.technical_details(MissingPermission("x"))
    assert messages("warning") == [pa.MSG_NO_PERMISSION]
    pa.technical_details(NotAMember("x"))
    assert messages("warning")[-1] == pa.MSG_NOT_ACTIVE


def test_friendly_denials_turns_a_refusal_into_a_message_not_a_crash():
    calls = []

    @pa.friendly_denials
    def page(user_id):
        calls.append(user_id)
        raise MissingPermission("no")

    assert page(7) is None and calls == [7]
    assert messages("warning") == [pa.MSG_NO_PERMISSION]

    @pa.friendly_denials
    def page2(user_id):
        raise NotAMember("gone")

    page2(1)
    assert messages("warning")[-1] == pa.MSG_NOT_ACTIVE

    @pa.friendly_denials
    def page3(user_id):
        raise ValueError("a real bug is still a bug")

    with pytest.raises(ValueError):
        page3(1)


# ══ extra service-layer redactions (Batch 4) ═════════════════════════════════

def _treatment(w):
    tid, m = treatments.create_treatment(
        w.bid, w.uid, w.uid, "Ada Obi", "08012345678", None, date.today(), 5, None,
        [{"product_id": w.pid, "quantity_per_administration": 1, "administrations_per_day": 1, "duration_days": 10}], "500")
    assert tid, m
    iid = treatments.get_treatment_items(tid, w.bid, w.uid)[0]["id"]
    ok, m = treatments.record_dispensing(iid, w.bid, w.uid, w.uid, 2, None)
    assert ok, m
    return tid, iid


def test_treatment_cost_and_profit_fields_are_hidden_from_staff_who_may_not_see_them():
    w = World(price="1000", cost="600")
    tid, iid = _treatment(w)
    owner_bill = treatments.get_treatment_billing(tid, w.bid, w.uid)
    assert owner_bill["cogs"] == D("1200") and owner_bill["gross_profit"] is not None
    nurse, _ = staff_with(w, ["view_treatments"])
    set_acting(nurse)
    bill = treatments.get_treatment_billing(tid, w.bid, w.uid)
    assert all(bill[k] is None for k in ("cogs", "gross_profit", "incomplete", "lines_missing_cost"))
    assert bill["total_bill"] == owner_bill["total_bill"] and bill["outstanding"] == owner_bill["outstanding"]
    assert all(h["unit_cost"] is None and h["cost_known"] is None for h in treatments.get_dispensing_history(iid, w.bid, w.uid))
    boss, _ = staff_with(w, ["view_treatments", "view_profit", "view_cost_prices"])
    set_acting(boss)
    assert treatments.get_treatment_billing(tid, w.bid, w.uid)["cogs"] == D("1200")
    assert any(h["unit_cost"] == D("600") for h in treatments.get_dispensing_history(iid, w.bid, w.uid))


def test_per_customer_balances_are_hidden_from_staff_who_may_not_see_debts():
    w = World()
    s = w.sale(3, "0")
    clerk, _ = staff_with(w, ["view_sales", "view_treatments"])
    set_acting(clerk)
    rows = customers.get_customer_sales(w.cid, w.bid, w.uid)
    assert rows and all(r["outstanding"] is None for r in rows) and rows[0]["total_amount"] == D("3000")
    assert all(r["outstanding"] is None for r in customers.get_customer_treatments(w.cid, w.bid, w.uid))
    debts, _ = staff_with(w, ["view_sales", "view_customer_debts"])
    set_acting(debts)
    assert customers.get_customer_sales(w.cid, w.bid, w.uid)[0]["outstanding"] == D("3000")
    clear_acting()
    assert customers.get_customer_sales(w.cid, w.bid, w.uid)[0]["outstanding"] == D("3000")      # owner


def test_end_of_day_debt_figures_are_hidden_from_staff_who_may_not_see_debts():
    w = World()
    w.sale(3, "500")
    lo, hi = date.today() - timedelta(days=1), date.today() + timedelta(days=1)
    secret = ("opening_debt", "closing_debt", "closing_stock_debt", "closing_treatment_debt",
              "expected_closing_debt", "debtors")
    owner_view = daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)
    assert owner_view["closing_debt"] == D("2500") and owner_view["debtors"]
    plain, _ = staff_with(w, ["view_daily_reports"])
    set_acting(plain)
    rep = daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)
    assert all(rep[k] is None for k in secret)
    assert rep["operating_collected"] == owner_view["operating_collected"]
    both, _ = staff_with(w, ["view_daily_reports", "view_customer_debts"])
    set_acting(both)
    assert daily_report.get_cash_basis_report(w.bid, w.uid, lo, hi)["closing_debt"] == D("2500")
