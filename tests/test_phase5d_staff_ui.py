# Phase 5D, Batch 5 — the Staff Management screen's helpers and the rules behind it.
# (The screen itself is exercised under real Streamlit in tests/ui_smoke_5d_batch5.py.)
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import access
import page_access as pa
import permissions as P
import staff
import staff_ui as ui
from business import create_business
from helpers import World, q, one, make_user

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase5d_access import make_staff            # noqa: E402

LAGOS = ZoneInfo("Africa/Lagos")


# ── status and wording ───────────────────────────────────────────────────────

def test_status_wording_is_plain_and_distinguishes_the_three_states():
    assert ui.status_info({"status": "active", "must_change_password": False}) == ("active", "Active")
    assert ui.status_info({"status": "active", "must_change_password": True}) == ("pending", "Waiting to choose a password")
    assert ui.status_info({"status": "inactive", "must_change_password": False}) == ("inactive", "Access switched off")
    assert ui.status_info({"status": "inactive", "must_change_password": True})[0] == "inactive"      # switched off wins


def test_role_choices_never_include_owner_and_labels_are_friendly():
    assert ui.ROLE_CHOICES == ("manager", "cashier", "employee") and "owner" not in ui.ROLE_CHOICES
    assert [ui.role_label(r) for r in ui.ROLE_CHOICES] == ["Manager", "Cashier", "Employee"]


def test_last_access_text_in_lagos_time():
    now = datetime(2026, 11, 25, 15, 30, tzinfo=LAGOS)
    assert ui.last_access_text(None, now) == "Never signed in"
    assert ui.last_access_text(datetime(2026, 11, 25, 9, 5, tzinfo=LAGOS), now) == "Today, 9:05 AM"
    assert ui.last_access_text(datetime(2026, 11, 24, 21, 40, tzinfo=LAGOS), now) == "Yesterday, 9:40 PM"
    assert ui.last_access_text(datetime(2026, 11, 12, 15, 5, tzinfo=LAGOS), now) == "12 Nov 2026, 3:05 PM"
    utc = datetime(2026, 11, 25, 23, 30, tzinfo=timezone.utc)                  # 00:30 next day in Lagos (UTC+1)
    assert ui.last_access_text(utc, datetime(2026, 11, 26, 8, 0, tzinfo=LAGOS)) == "Today, 12:30 AM"
    assert ui.last_access_text(datetime(2026, 11, 20, 3, 0), now).startswith("20 Nov 2026")   # naive times read as Lagos
    assert ui.date_text(None) == "" and ui.date_text(datetime(2026, 1, 2, tzinfo=LAGOS)) == "2 Jan 2026"


# ── the permission editor never loses or invents permissions ─────────────────

def test_editor_shows_every_grantable_permission_and_never_an_owner_only_one():
    shown = ui.visible_permission_keys(True)
    assert shown == set(P.GRANTABLE_PERMISSIONS) and not shown & P.OWNER_ONLY_PERMISSIONS
    assert ui.visible_permission_keys(False) == set(P.GRANTABLE_PERMISSIONS) - P.TREATMENT_PERMISSIONS


def test_saving_while_treatment_management_is_off_keeps_the_hidden_treatment_permissions():
    stored = {"view_sales", "view_treatments", "dispense_treatments"}
    merged = ui.merge_permissions({"view_sales", "record_sales"}, stored, treatment_enabled=False)
    assert merged == {"view_sales", "record_sales", "view_treatments", "dispense_treatments"}   # hidden ones survive
    merged = ui.merge_permissions({"view_sales"}, stored, treatment_enabled=True)                # visible: owner's choice rules
    assert merged == {"view_sales"}


def test_the_editor_cannot_smuggle_in_unknown_or_owner_only_keys_and_the_service_still_refuses_them():
    w = World()
    uid, mid = make_staff(w.bid, "employee", grants=["view_sales"])
    merged = ui.merge_permissions({"view_sales", "manage_staff", "fly_plane"}, {"view_sales"}, True)
    assert merged == {"view_sales"}                                                              # filtered before it is sent
    assert staff.set_staff_permissions(w.uid, w.bid, mid, ["view_sales", "manage_staff"])[0] is None   # and refused anyway


def test_menu_preview_matches_what_the_staff_member_will_really_see():
    w = World()
    grants = ["view_inventory", "record_sales", "view_bad_debts", "view_treatments"]
    uid, mid = make_staff(w.bid, "employee", grants=grants)
    real = pa.allowed_pages(staff.get_staff_session_state(uid)["permissions"])
    assert ui.pages_preview(grants, treatment_enabled=True) == real
    assert "Treatment Management" not in ui.pages_preview(grants, treatment_enabled=False)
    assert ui.pages_preview([], True) == []
    assert "Staff Management" not in ui.pages_preview(P.GRANTABLE_PERMISSIONS, True)


def test_advisory_lines_are_hints_only():
    assert ui.advisory_lines(P.ROLE_TEMPLATES["cashier"]) == []
    lines = ui.advisory_lines({"receive_debt_payments"})
    assert len(lines) == 1 and "Receive customer debt payments" in lines[0] and "View customers" in lines[0]
    assert ui.advisory_lines(set()) == []


def test_describe_changes_in_plain_words():
    assert ui.describe_changes({"added": [], "removed": []}) == "Nothing changed."
    text = ui.describe_changes({"added": ["view_profit"], "removed": ["record_sales", "view_sales"]})
    assert text == "Added: See business profit. Removed: Record sales, View sales."
    assert ui.secret_headline("created") == "Staff account created." and ui.secret_headline("zzz") == "Done."


# ── the screen only works for the legitimate owner ───────────────────────────

def test_the_services_behind_the_screen_refuse_everyone_but_the_owner_of_this_business():
    w, other = World(), World()
    uid, mid = make_staff(w.bid, "manager", grants=list(P.GRANTABLE_PERMISSIONS))
    for who in (uid, other.uid, make_user()):
        with pytest.raises(access.AccessDenied):
            staff.list_staff(who, w.bid)
        with pytest.raises(access.AccessDenied):
            staff.create_staff(who, w.bid, "Evil Twin", None, "manager", "evil.twin1")
    assert staff.list_staff(w.uid, w.bid)[0]["member_id"] == mid


def test_screen_data_never_carries_an_email_or_password_even_for_the_new_account():
    w = World()
    res, _ = staff.create_staff(w.uid, w.bid, "Ngozi Okafor", "08012345678", "cashier", "ngozi.ui1")
    rows = staff.list_staff(w.uid, w.bid)
    text = repr(rows) + repr(staff.get_staff(w.uid, w.bid, res["member_id"]))
    assert "@" not in text and "staff.invalid" not in text and res["temp_password"] not in text
