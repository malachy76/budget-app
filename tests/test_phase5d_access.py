# Phase 5D, Batch 1 — schema, permission catalogue and access-control foundation.
# Real application code against a real throw-away PostgreSQL (see conftest.py).
#
# Batch 1 only builds the FOUNDATION (tables, catalogue, access.py). Staff creation,
# login, page gating and service-layer enforcement arrive in later batches, so a few
# staff rows here are inserted directly with SQL to exercise access.py honestly.
import dataclasses
import itertools
import os

import psycopg2
import pytest

import access
import permissions as P
import schema_5d
from access import (
    AccessContext, MissingPermission, NotAMember, UnknownPermission,
    effective_owner_id, get_accessible_businesses, has_permission, require_access,
    require_permission, resolve_access, touch_last_access,
)
from business import create_business, set_treatment_management
from db import get_db
from helpers import World, q, one, make_user, make_business

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_n = itertools.count(1)

# The 22 permissions named in the Phase 5D brief.
BRIEF_PERMISSIONS = {
    "view_dashboard", "record_sales", "view_sales", "process_returns", "view_inventory",
    "add_products", "edit_products", "adjust_stock", "delete_products", "view_customers",
    "add_customers", "view_customer_debts", "receive_debt_payments", "record_treatments",
    "view_treatments", "view_daily_reports", "view_sales_totals", "view_profit",
    "view_expenses", "view_financial_summaries", "manage_staff", "manage_settings",
}


def make_staff(business_id, role="cashier", grants=None, status="active", must_change=False,
               full_name="Staff Member", phone="08011112222"):
    """Insert a staff login + membership + explicit permission rows directly.
    grants=None -> copy the role's template (what the staff service will do later)."""
    n = next(_n)
    uid = one(
        "INSERT INTO users (surname, other_names, email, username, password, email_verified, "
        "account_type, must_change_password) VALUES (%s,%s,%s,%s,%s,1,'staff',%s) RETURNING id",
        (full_name, "X", f"staff{n}@staff.invalid", f"staff_{n}_{os.getpid()}", b"x", must_change),
    )["id"]
    mid = one(
        "INSERT INTO business_members (business_id, user_id, role, full_name, phone, status) "
        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
        (business_id, uid, role, full_name, phone, status),
    )["id"]
    for p in (P.template_for_role(role) if grants is None else grants):
        q("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,%s)",
          (mid, business_id, p))
    return uid, mid


def set_status(mid, status):
    q("UPDATE business_members SET status=%s WHERE id=%s", (status, mid))


# ══ Permission catalogue ═════════════════════════════════════════════════════

def test_catalogue_entries_are_well_formed_and_unique():
    keys = [p.key for p in P._CATALOGUE]
    assert len(keys) == len(set(keys)) == len(P.ALL_PERMISSIONS)
    for p in P.CATALOGUE.values():
        assert p.key == p.key.lower() and " " not in p.key
        assert p.group in P.GROUPS
        assert p.kind in ("view", "action")
        assert p.label.strip() and p.description.strip()
        assert all(r in P.CATALOGUE for r in p.requires)
        assert p.key not in p.requires


def test_every_permission_in_the_brief_exists():
    assert BRIEF_PERMISSIONS <= set(P.ALL_PERMISSIONS)


def test_viewing_and_acting_are_separate_permissions():
    kinds = {k: P.CATALOGUE[k].kind for k in BRIEF_PERMISSIONS}
    assert kinds["view_inventory"] == "view" and kinds["adjust_stock"] == "action"
    assert kinds["view_customer_debts"] == "view" and kinds["receive_debt_payments"] == "action"
    assert kinds["view_sales"] == "view" and kinds["record_sales"] == "action"
    assert kinds["view_treatments"] == "view" and kinds["record_treatments"] == "action"
    # viewing a page never carries the right to act on it
    assert "adjust_stock" not in P.ROLE_TEMPLATES["cashier"]
    assert "view_inventory" in P.ROLE_TEMPLATES["cashier"]


def test_every_sensitive_financial_action_has_its_own_permission():
    needed = {
        "record_sales",                 # sales and the payment taken with them
        "process_returns",              # returns and refunds
        "receive_debt_payments",        # customer debt payments
        "reverse_payments",             # undoing a payment
        "manage_bad_debts",             # write-offs / recoveries
        "adjust_stock", "add_products", "edit_products", "set_product_cost", "delete_products",
        "record_treatments", "dispense_treatments", "receive_treatment_payments",
        "view_expenses", "view_profit", "view_financial_summaries", "view_sales_totals",
        "view_cost_prices", "view_customer_debts", "view_bad_debts",
    }
    assert needed <= set(P.ALL_PERMISSIONS)
    assert needed <= P.SENSITIVE_PERMISSIONS


def test_owner_only_permissions_are_exactly_the_three_owner_functions():
    assert P.OWNER_ONLY_PERMISSIONS == {"manage_staff", "manage_settings", "view_audit_log"}
    assert P.GRANTABLE_PERMISSIONS == set(P.ALL_PERMISSIONS) - P.OWNER_ONLY_PERMISSIONS
    for role, tpl in P.ROLE_TEMPLATES.items():
        assert not (tpl & P.OWNER_ONLY_PERMISSIONS), role


def test_treatment_permissions_are_flagged_and_complete():
    assert P.TREATMENT_PERMISSIONS == {
        "view_treatments", "record_treatments", "dispense_treatments", "receive_treatment_payments"}


def test_role_templates_use_only_real_grantable_permissions():
    assert set(P.ROLE_TEMPLATES) == set(P.STAFF_ROLES)
    for role, tpl in P.ROLE_TEMPLATES.items():
        assert tpl <= P.GRANTABLE_PERMISSIONS, role
        P.validate_grantable(tpl)


def test_staff_roles_match_what_the_database_allows_and_owner_is_never_a_membership_role():
    assert tuple(schema_5d.STAFF_ROLES) == tuple(P.STAFF_ROLES)
    assert "owner" not in P.STAFF_ROLES and P.OWNER == "owner"
    assert P.ROLES == ("owner",) + tuple(P.STAFF_ROLES)


def test_employee_template_is_empty_and_templates_hide_money_by_default():
    assert P.template_for_role("employee") == frozenset()
    hidden_from_all_staff = {"view_profit", "view_expenses", "view_financial_summaries",
                             "view_cost_prices", "set_product_cost", "delete_products",
                             "manage_bad_debts", "view_bad_debts", "reverse_payments",
                             "manage_staff", "manage_settings", "view_audit_log"}
    for role in ("manager", "cashier", "employee"):
        assert not (P.template_for_role(role) & hidden_from_all_staff), role
    assert "view_sales_totals" not in P.template_for_role("cashier")
    assert {"record_sales", "receive_debt_payments"} <= P.template_for_role("cashier")
    assert {"adjust_stock", "process_returns", "edit_products"} <= P.template_for_role("manager")
    with pytest.raises(P.CatalogueError):
        P.template_for_role("owner")
    with pytest.raises(P.CatalogueError):
        P.template_for_role("boss")


def test_validate_grantable_rejects_unknown_and_owner_only():
    assert P.validate_grantable(["record_sales", "view_sales"]) == {"record_sales", "view_sales"}
    assert P.validate_grantable(None) == frozenset()
    with pytest.raises(P.CatalogueError, match="Unknown"):
        P.validate_grantable(["record_sales", "fly_plane"])
    with pytest.raises(P.CatalogueError, match="owner"):
        P.validate_grantable(["manage_staff"])
    with pytest.raises(P.CatalogueError):
        P.validate_grantable(["view_audit_log"])


def test_effective_permissions_filters_unknown_owner_only_and_treatment():
    granted = ["record_sales", "manage_staff", "nonsense", "view_treatments", "view_audit_log"]
    assert P.effective_permissions(granted, True) == {"record_sales", "view_treatments"}
    assert P.effective_permissions(granted, False) == {"record_sales"}
    assert P.effective_permissions(None, True) == frozenset()


def test_owner_permissions_cover_everything_and_treatment_depends_on_the_feature():
    assert P.owner_permissions(True) == set(P.ALL_PERMISSIONS)
    assert P.owner_permissions(False) == set(P.ALL_PERMISSIONS) - P.TREATMENT_PERMISSIONS
    assert {"manage_staff", "manage_settings", "view_audit_log"} <= P.owner_permissions(False)


def test_missing_prerequisites_is_advice_only():
    gaps = P.missing_prerequisites({"receive_debt_payments"})
    assert set(gaps["receive_debt_payments"]) == {"view_customers", "view_customer_debts"}
    assert P.missing_prerequisites(P.ROLE_TEMPLATES["cashier"]) == {}
    assert P.missing_prerequisites(None) == {}


def test_grouped_catalogue_hides_owner_only_and_treatment_when_asked():
    flat = lambda g: {p.key for _, items in g for p in items}
    assert flat(P.grouped_catalogue()) == set(P.ALL_PERMISSIONS) - P.OWNER_ONLY_PERMISSIONS
    assert flat(P.grouped_catalogue(treatment_enabled=False)) == \
        set(P.ALL_PERMISSIONS) - P.OWNER_ONLY_PERMISSIONS - P.TREATMENT_PERMISSIONS
    assert flat(P.grouped_catalogue(include_owner_only=True)) == set(P.ALL_PERMISSIONS)


# ══ Schema and migration ═════════════════════════════════════════════════════

def test_phase_5d_tables_and_columns_exist():
    tables = {r["table_name"] for r in q(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='public'")}
    assert {"business_members", "business_member_permissions", "business_audit_log"} <= tables
    cols = {r["column_name"]: r for r in q(
        "SELECT column_name, column_default, is_nullable FROM information_schema.columns "
        "WHERE table_name='users' AND column_name IN ('account_type','must_change_password')")}
    assert set(cols) == {"account_type", "must_change_password"}
    assert all(c["is_nullable"] == "NO" for c in cols.values())


def test_existing_users_and_owners_default_to_plain_users_and_are_not_copied_into_staff_tables():
    w = World()
    u = one("SELECT account_type, must_change_password FROM users WHERE id=%s", (w.uid,))
    assert (u["account_type"], u["must_change_password"]) == ("user", False)
    assert one("SELECT COUNT(*) AS n FROM business_members WHERE user_id=%s", (w.uid,))["n"] == 0
    assert one("SELECT COUNT(*) AS n FROM business_members m JOIN businesses b ON b.owner_user_id = m.user_id")["n"] == 0


def _counts():
    return {t: one(f"SELECT COUNT(*) AS n FROM {t}")["n"] for t in
            ("users", "businesses", "products", "sales", "sale_items", "payments", "customers",
             "inventory_movements", "sale_returns", "business_members",
             "business_member_permissions", "business_audit_log")}


def test_migration_is_repeatable_and_changes_no_existing_data():
    import models
    w = World()
    s = w.sale(2, "2000")
    staff_uid, mid = make_staff(w.bid, "cashier")
    q("INSERT INTO business_audit_log (business_id, actor_user_id, actor_username, actor_role, action) "
      "VALUES (%s,%s,'x','cashier','sale.create')", (w.bid, staff_uid))
    before = _counts()
    snap = lambda: (
        [dict(r) for r in q("SELECT * FROM users WHERE id=%s", (w.uid,))],
        [dict(r) for r in q("SELECT * FROM businesses WHERE id=%s", (w.bid,))],
        [dict(r) for r in q("SELECT * FROM sales WHERE id=%s", (s,))],
        [dict(r) for r in q("SELECT * FROM business_members WHERE id=%s", (mid,))],
        [dict(r) for r in q("SELECT permission FROM business_member_permissions WHERE member_id=%s ORDER BY permission", (mid,))],
    )
    data_before = snap()
    for _ in range(2):                                   # the WHOLE start-up migration, twice more
        models.create_tables.clear()
        assert models.create_tables() is True
    with get_db() as (conn, cur):                        # and the 5D statements on their own, three times
        for _ in range(3):
            for stmt in schema_5d.statements():
                cur.execute(stmt)
    assert _counts() == before
    assert snap() == data_before


def test_generated_sql_file_matches_schema_and_can_be_run_again_by_hand():
    path = os.path.join(ROOT, "migrations", "phase_5d_staff_permissions.sql")
    with open(path, encoding="utf-8") as f:
        text = f.read()
    assert text == schema_5d.render_sql(), "migrations/phase_5d_staff_permissions.sql is out of date; regenerate it"
    before = _counts()
    with get_db() as (conn, cur):
        cur.execute(text)
        cur.execute(text)
    assert _counts() == before


def test_migration_statements_are_additive_only():
    banned = ("DROP TABLE", "DROP COLUMN", "DROP INDEX", "DROP CONSTRAINT", "DELETE FROM",
              "TRUNCATE TABLE", "RENAME", "UPDATE USERS", "UPDATE BUSINESSES", "INSERT INTO")
    for stmt in schema_5d.statements():
        up = stmt.upper()
        if up.startswith("CREATE OR REPLACE FUNCTION BUSINESS_AUDIT_CAPTURE"):
            # the activity-history function writes ONE new row to the NEW audit table, and nothing else
            assert up.count("INSERT INTO") == 1 and "INSERT INTO BUSINESS_AUDIT_LOG" in up
            assert "UPDATE " not in up.replace("TG_OP = 'UPDATE'", "").replace("UPDATE OF", "") and "DELETE FROM" not in up
            continue
        for b in banned:
            assert b not in up, f"{b!r} found in: {stmt[:80]}"


def test_membership_constraints():
    w = World()
    other = World()
    uid, mid = make_staff(w.bid, "cashier")

    def bad(sql, params):
        with pytest.raises(psycopg2.Error):
            q(sql, params)

    # 'owner' is never a membership role; unknown role / status / blank name refused
    nu = lambda: one("INSERT INTO users (surname, other_names, email, username, password, account_type) "
                     "VALUES ('A','B',%s,%s,%s,'staff') RETURNING id",
                     (f"z{next(_n)}@staff.invalid", f"zz{next(_n)}_{os.getpid()}", b"x"))["id"]
    ins = "INSERT INTO business_members (business_id, user_id, role, full_name, status) VALUES (%s,%s,%s,%s,%s)"
    bad(ins, (w.bid, nu(), "owner", "Boss", "active"))
    bad(ins, (w.bid, nu(), "admin", "Boss", "active"))
    bad(ins, (w.bid, nu(), "cashier", "Boss", "paused"))
    bad(ins, (w.bid, nu(), "cashier", "   ", "active"))
    # a staff login belongs to ONE business only
    bad(ins, (other.bid, uid, "cashier", "Again", "active"))
    # an unknown account type is refused for new rows
    bad("INSERT INTO users (surname, other_names, email, username, password, account_type) "
        "VALUES ('A','B','q@q.q','qq_acct',%s,'admin')", (b"x",))
    # a permission row cannot point at a member of a different business
    bad("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'view_sales')",
        (mid, other.bid))
    bad("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'  ')",
        (mid, w.bid))
    # the same permission cannot be granted twice
    q("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'view_dashboard')",
      (mid, w.bid))
    bad("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'view_dashboard')",
        (mid, w.bid))


def test_deleting_a_member_removes_their_permission_rows():
    w = World()
    uid, mid = make_staff(w.bid, "cashier")
    assert one("SELECT COUNT(*) AS n FROM business_member_permissions WHERE member_id=%s", (mid,))["n"] > 0
    q("DELETE FROM business_members WHERE id=%s", (mid,))
    assert one("SELECT COUNT(*) AS n FROM business_member_permissions WHERE member_id=%s", (mid,))["n"] == 0


# ── the audit log is append-only ─────────────────────────────────────────────

def _audit(w, actor, action="sale.create"):
    return one(
        "INSERT INTO business_audit_log (business_id, actor_user_id, actor_username, actor_name, actor_role, "
        "action, entity_type, entity_id, reference, detail) "
        "VALUES (%s,%s,'cashier1','Ngozi A','cashier',%s,'sale',42,'Sale #42','{\"total\": \"2000.00\"}') RETURNING id",
        (w.bid, actor, action))["id"]


def test_audit_log_accepts_inserts_and_records_the_actor():
    w = World()
    uid, _ = make_staff(w.bid, "cashier")
    aid = _audit(w, uid)
    row = one("SELECT * FROM business_audit_log WHERE id=%s", (aid,))
    assert row["actor_user_id"] == uid and row["actor_user_id"] != w.uid
    assert (row["actor_role"], row["entity_type"], row["entity_id"]) == ("cashier", "sale", 42)
    assert row["detail"] == {"total": "2000.00"} and row["created_at"] is not None


def test_audit_log_rows_cannot_be_updated_or_deleted():
    w = World()
    uid, _ = make_staff(w.bid, "cashier")
    aid = _audit(w, uid)
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("UPDATE business_audit_log SET action='nothing happened' WHERE id=%s", (aid,))
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("UPDATE business_audit_log SET actor_user_id=%s WHERE id=%s", (w.uid, aid))   # cannot re-attribute to the owner
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("DELETE FROM business_audit_log WHERE id=%s", (aid,))
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("DELETE FROM business_audit_log WHERE business_id=%s", (w.bid,))
    with pytest.raises(psycopg2.Error, match="append-only"):
        q("TRUNCATE business_audit_log")
    row = one("SELECT action, actor_user_id FROM business_audit_log WHERE id=%s", (aid,))
    assert (row["action"], row["actor_user_id"]) == ("sale.create", uid)


def test_audit_log_blank_action_or_role_refused_and_history_has_no_foreign_keys():
    w = World()
    with pytest.raises(psycopg2.Error):
        q("INSERT INTO business_audit_log (business_id, actor_username, actor_role, action) VALUES (%s,'a','cashier',' ')", (w.bid,))
    with pytest.raises(psycopg2.Error):
        q("INSERT INTO business_audit_log (business_id, actor_username, actor_role, action) VALUES (%s,'a',' ','x')", (w.bid,))
    fks = one("SELECT COUNT(*) AS n FROM pg_constraint WHERE conrelid='business_audit_log'::regclass AND contype='f'")["n"]
    assert fks == 0


def test_audit_history_is_still_there_if_a_business_or_user_row_is_removed():
    w = World()
    uid, _ = make_staff(w.bid, "cashier")
    aid = _audit(w, uid)
    q("DELETE FROM businesses WHERE id=%s", (w.bid,))
    q("DELETE FROM users WHERE id=%s", (uid,))
    assert one("SELECT actor_username FROM business_audit_log WHERE id=%s", (aid,))["actor_username"] == "cashier1"


# ══ access.py ════════════════════════════════════════════════════════════════

def test_owner_has_full_access_to_their_own_business_without_any_staff_rows():
    w = World()                                         # a Pharmacy: Treatment Management on by default
    ctx = resolve_access(w.uid, w.bid)
    assert isinstance(ctx, AccessContext) and ctx.is_owner and not ctx.is_staff
    assert (ctx.role, ctx.owner_user_id, ctx.member_id, ctx.user_id) == ("owner", w.uid, None, w.uid)
    assert ctx.permissions == set(P.ALL_PERMISSIONS)
    assert all(ctx.can(p) for p in P.ALL_PERMISSIONS)
    assert require_permission(w.uid, w.bid, "manage_staff").is_owner
    assert effective_owner_id(w.uid, w.bid) == w.uid


def test_owner_of_a_non_pharmacy_business_has_no_treatment_permissions_until_it_is_enabled():
    owner = make_user()
    bid, _ = create_business(owner, "Corner Mart", "Mini Mart")
    ctx = resolve_access(owner, bid)
    assert ctx.treatment_enabled is False
    assert ctx.permissions == set(P.ALL_PERMISSIONS) - P.TREATMENT_PERMISSIONS
    assert not ctx.can("view_treatments") and ctx.can("view_profit")
    ok, _msg = set_treatment_management(bid, owner, True)
    assert ok
    assert resolve_access(owner, bid).permissions == set(P.ALL_PERMISSIONS)       # immediate, nothing cached


def test_an_outsider_has_no_access_and_gets_the_same_answer_for_missing_businesses():
    w = World()
    stranger = make_user()
    assert resolve_access(stranger, w.bid) is None
    assert resolve_access(w.uid, 10 ** 9) is None
    assert resolve_access(10 ** 9, w.bid) is None
    for junk in (None, "", "abc", True, []):
        assert resolve_access(junk, w.bid) is None
        assert resolve_access(w.uid, junk) is None
    with pytest.raises(NotAMember) as e1:
        require_access(stranger, w.bid)
    with pytest.raises(NotAMember) as e2:
        require_access(stranger, 10 ** 9)
    assert str(e1.value) == str(e2.value) == access.MSG_NOT_A_MEMBER          # cannot probe for other businesses
    assert has_permission(stranger, w.bid, "view_sales") is False


def test_active_staff_get_exactly_their_granted_permissions_and_the_real_owner_id():
    w = World()
    uid, mid = make_staff(w.bid, "cashier")
    ctx = resolve_access(uid, w.bid)
    assert ctx.role == "cashier" and ctx.is_staff and ctx.member_id == mid
    assert ctx.owner_user_id == w.uid and ctx.user_id == uid and ctx.user_id != ctx.owner_user_id
    assert ctx.permissions == P.ROLE_TEMPLATES["cashier"]
    assert ctx.can("record_sales") and ctx.can("receive_debt_payments")
    assert not ctx.can("view_profit") and not ctx.can("manage_staff") and not ctx.can("adjust_stock")
    assert effective_owner_id(uid, w.bid) == w.uid
    assert require_permission(uid, w.bid, "record_sales").member_id == mid
    with pytest.raises(MissingPermission) as e:
        require_permission(uid, w.bid, "view_profit")
    assert str(e.value) == access.MSG_MISSING
    assert has_permission(uid, w.bid, "record_sales") and not has_permission(uid, w.bid, "view_profit")


def test_permissions_are_per_person_not_per_role():
    w = World()
    uid, _ = make_staff(w.bid, "cashier", grants=["record_sales", "view_profit"])    # owner customised
    ctx = resolve_access(uid, w.bid)
    assert ctx.permissions == {"record_sales", "view_profit"}
    emp, _ = make_staff(w.bid, "employee")                                           # starts with nothing
    assert resolve_access(emp, w.bid).permissions == frozenset()
    mgr, _ = make_staff(w.bid, "manager")
    assert resolve_access(mgr, w.bid).permissions == P.ROLE_TEMPLATES["manager"]
    assert "view_profit" not in resolve_access(mgr, w.bid).permissions


def test_staff_cannot_reach_another_business_even_one_owned_by_the_same_owner():
    w = World()
    other = World()
    second_shop = make_business(w.uid, "Second Shop")
    uid, _ = make_staff(w.bid, "manager")
    assert resolve_access(uid, w.bid) is not None
    assert resolve_access(uid, other.bid) is None
    assert resolve_access(uid, second_shop) is None
    for perm in ("view_sales", "record_sales", "view_inventory"):
        assert has_permission(uid, other.bid, perm) is False
        assert has_permission(uid, second_shop, perm) is False
    with pytest.raises(NotAMember):
        effective_owner_id(uid, other.bid)


def test_deactivated_staff_lose_access_immediately_and_regain_it_on_reactivation():
    w = World()
    uid, mid = make_staff(w.bid, "cashier")
    assert resolve_access(uid, w.bid) is not None
    set_status(mid, "inactive")
    assert resolve_access(uid, w.bid) is None                      # the very next call — no cached copy
    assert has_permission(uid, w.bid, "record_sales") is False
    with pytest.raises(NotAMember):
        require_permission(uid, w.bid, "record_sales")
    assert get_accessible_businesses(uid) == []
    set_status(mid, "active")
    assert resolve_access(uid, w.bid).can("record_sales")


def test_deactivation_is_visible_inside_the_same_transaction():
    w = World()
    uid, mid = make_staff(w.bid, "cashier")
    with get_db() as (conn, cur):
        assert resolve_access(uid, w.bid, cursor=cur) is not None
        cur.execute("UPDATE business_members SET status='inactive' WHERE id=%s", (mid,))
        assert resolve_access(uid, w.bid, cursor=cur) is None


def test_staff_waiting_to_change_a_temporary_password_have_no_business_access_yet():
    w = World()
    uid, mid = make_staff(w.bid, "cashier", must_change=True)
    assert resolve_access(uid, w.bid) is None
    assert get_accessible_businesses(uid) == []
    pending = resolve_access(uid, w.bid, allow_pending_password_change=True)
    assert pending is not None and pending.role == "cashier"         # only for the change-password screen
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (uid,))
    assert resolve_access(uid, w.bid) is not None


import contextlib


@contextlib.contextmanager
def guard_off(table, trigger):
    """Temporarily disable one database guard so a test can prove access.py is ALSO defensive
    on its own (defence in depth). Always switched back on."""
    q(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
    try:
        yield
    finally:
        q(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}")


def test_a_membership_row_alone_is_not_enough_the_account_must_be_a_staff_account():
    w = World()
    regular = make_user()                                            # account_type 'user'
    ins = ("INSERT INTO business_members (business_id, user_id, role, full_name) "
           "VALUES (%s,%s,'manager','Sneaky') RETURNING id")
    with pytest.raises(psycopg2.Error, match="Only a staff account"):    # the database refuses it outright
        q(ins, (w.bid, regular))
    with guard_off("business_members", "trg_business_members_staff_only"):   # ...and if it ever got in:
        mid = one(ins, (w.bid, regular))["id"]
        q("INSERT INTO business_member_permissions (member_id, business_id, permission) VALUES (%s,%s,'view_profit')",
          (mid, w.bid))
        assert resolve_access(regular, w.bid) is None                # access.py still says no
        assert get_accessible_businesses(regular) == []
        q("DELETE FROM business_members WHERE id=%s", (mid,))


def test_a_staff_account_can_never_be_treated_as_an_owner():
    w = World()
    uid, _ = make_staff(w.bid, "manager")
    ins = ("INSERT INTO businesses (owner_user_id, business_name, business_type) "
           "VALUES (%s,'Mine','Other Retail') RETURNING id")
    with pytest.raises(psycopg2.Error, match="staff account cannot own"):   # the database refuses it outright
        q(ins, (uid,))
    with guard_off("businesses", "trg_businesses_owner_not_staff"):         # ...and if it ever got in:
        sneaky_biz = one(ins, (uid,))["id"]
        assert resolve_access(uid, sneaky_biz) is None               # not an owner, and not a member there either
        assert all(b["role"] != "owner" for b in get_accessible_businesses(uid))
        q("DELETE FROM businesses WHERE id=%s", (sneaky_biz,))


def test_owner_only_unknown_and_treatment_grants_in_the_table_are_ignored():
    pharmacy = World()                                               # Treatment Management ON
    uid, _ = make_staff(pharmacy.bid, "employee",
                        grants=["manage_staff", "manage_settings", "view_audit_log", "made_up", "view_treatments", "view_sales"])
    ctx = resolve_access(uid, pharmacy.bid)
    assert ctx.permissions == {"view_treatments", "view_sales"}
    assert not ctx.can("manage_staff")
    # switch the feature off: treatment permissions stop applying at once; others stay
    ok, _m = set_treatment_management(pharmacy.bid, pharmacy.uid, False)
    assert ok
    ctx = resolve_access(uid, pharmacy.bid)
    assert ctx.permissions == {"view_sales"} and ctx.treatment_enabled is False
    assert has_permission(uid, pharmacy.bid, "view_treatments") is False
    ok, _m = set_treatment_management(pharmacy.bid, pharmacy.uid, True)
    assert resolve_access(uid, pharmacy.bid).can("view_treatments")


def test_a_shop_without_treatment_management_never_grants_treatment_access_to_staff():
    owner = make_user()
    bid, _ = create_business(owner, "Provision Store", "Supermarket / Provision Store")
    uid, _ = make_staff(bid, "manager")                              # the manager template includes treatment items
    ctx = resolve_access(uid, bid)
    assert not (ctx.permissions & P.TREATMENT_PERMISSIONS)
    assert ctx.can("record_sales") and ctx.can("adjust_stock")


def test_unknown_permission_names_are_a_programming_error_not_a_quiet_denial():
    w = World()
    with pytest.raises(UnknownPermission):
        has_permission(w.uid, w.bid, "view_everything")
    with pytest.raises(UnknownPermission):
        require_permission(w.uid, w.bid, "viewsales")
    with pytest.raises(UnknownPermission):
        resolve_access(w.uid, w.bid).can("nope")


def test_access_context_cannot_be_modified_after_it_is_issued():
    w = World()
    uid, _ = make_staff(w.bid, "cashier")
    ctx = resolve_access(uid, w.bid)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.role = "owner"
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.permissions = frozenset(P.ALL_PERMISSIONS)
    assert isinstance(ctx.permissions, frozenset)


def test_get_accessible_businesses_lists_only_what_the_person_may_open():
    owner = make_user()
    b1, _ = create_business(owner, "Shop One", "Pharmacy")
    b2, _ = create_business(owner, "Shop Two", "Mini Mart")
    staff_uid, _ = make_staff(b1, "cashier")
    mine = get_accessible_businesses(owner)
    assert {(b["id"], b["role"]) for b in mine} == {(b1, "owner"), (b2, "owner")}
    theirs = get_accessible_businesses(staff_uid)
    assert [(b["id"], b["role"]) for b in theirs] == [(b1, "cashier")]
    assert get_accessible_businesses(make_user()) == []
    assert get_accessible_businesses(None) == []


def test_last_access_is_recorded_throttled_and_only_for_active_members():
    w = World()
    uid, mid = make_staff(w.bid, "cashier")
    assert one("SELECT last_access_at FROM business_members WHERE id=%s", (mid,))["last_access_at"] is None
    assert touch_last_access(uid, w.bid) is True
    first = one("SELECT last_access_at FROM business_members WHERE id=%s", (mid,))["last_access_at"]
    assert first is not None
    assert touch_last_access(uid, w.bid) is False                    # throttled — no write on every rerun
    q("UPDATE business_members SET last_access_at = NOW() - interval '10 minutes' WHERE id=%s", (mid,))
    assert touch_last_access(uid, w.bid) is True
    set_status(mid, "inactive")
    q("UPDATE business_members SET last_access_at = NOW() - interval '1 day' WHERE id=%s", (mid,))
    assert touch_last_access(uid, w.bid) is False                    # a deactivated member is not 'active'
    assert touch_last_access(make_user(), w.bid) is False
    assert touch_last_access(None, w.bid) is False


def test_the_owner_never_gets_a_last_access_row():
    w = World()
    assert touch_last_access(w.uid, w.bid) is False
    assert one("SELECT COUNT(*) AS n FROM business_members WHERE user_id=%s", (w.uid,))["n"] == 0


# ══ Strict id validation (_as_int / parse_id) ════════════════════════════════

@pytest.mark.parametrize("value,expected", [
    (1, 1), (12, 12), (2147483647, 2147483647),          # real ints
    ("1", 1), ("12", 12), ("007", 7),                    # digit strings
    (12.0, 12), (3.0, 3),                                # whole-number floats
])
def test_as_int_accepts_valid_ids(value, expected):
    assert access._as_int(value) == expected
    assert access.parse_id(value) == expected


@pytest.mark.parametrize("value", [
    12.9, 12.5, 0.5, 1.0000001, -12.9,                   # NOT whole numbers: never truncated to 12
    float("nan"), float("inf"), float("-inf"),
    True, False,                                         # booleans are not ids
    None, "", " ", "abc", "12abc", "abc12", "12.0", "12.9", "1e3", "0x10",
    " 12", "12 ", "+12", "-12", "1_000", "１２",          # signs, spaces, underscores, non-ASCII digits
    0, -1, "0", "-1", 0.0, 2147483648, "2147483648", 10 ** 30,   # outside the real id range
    [], [12], (12,), {}, {"id": 12}, b"12", object(), 12 + 0j,
])
def test_as_int_rejects_everything_else(value):
    assert access._as_int(value) is None


def test_as_int_rejects_decimal_values():
    from decimal import Decimal
    assert access._as_int(Decimal("12")) is None
    assert access._as_int(Decimal("12.9")) is None


def test_a_fractional_float_id_never_resolves_to_the_neighbouring_integer_id():
    w = World()
    # w.bid / w.uid are real ids. Their fractional look-alikes must not resolve.
    assert resolve_access(w.uid, float(w.bid) + 0.9) is None
    assert resolve_access(float(w.uid) + 0.9, w.bid) is None
    assert resolve_access(w.uid, float(w.bid)) is not None          # a WHOLE float is still fine
    assert resolve_access(str(w.uid), str(w.bid)) is not None       # digit strings are fine
    assert resolve_access(w.uid, f"{w.bid}.0") is None
    assert resolve_access(w.uid, f" {w.bid}") is None
    uid, _ = make_staff(w.bid, "cashier")
    assert resolve_access(uid, float(w.bid) + 0.5) is None
    assert has_permission(uid, w.bid + 0.5, "record_sales") is False
    assert touch_last_access(uid, w.bid + 0.5) is False
    assert get_accessible_businesses(float(uid) + 0.1) == []
    assert get_accessible_businesses(True) == []


def test_ids_larger_than_a_database_integer_are_a_plain_no_access_not_a_database_error():
    w = World()
    assert resolve_access(w.uid, 2 ** 40) is None
    assert resolve_access(2 ** 40, w.bid) is None
    assert resolve_access(w.uid, str(2 ** 40)) is None
