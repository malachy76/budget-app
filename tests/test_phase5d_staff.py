# Phase 5D, Batch 2 — staff accounts, credentials, password changes, session revocation
# and deactivation. Real application code against a real throw-away PostgreSQL.
import itertools
import json
import os
import re
import sys
import threading

import psycopg2
import pytest
import streamlit as st

import access
import auth
import permissions as P
import staff
from access import AccessDenied, MissingPermission, NotAMember, resolve_access
from business import create_business, set_treatment_management
from db import get_db
from helpers import World, q, one, make_user

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_phase5d_access import make_staff           # noqa: E402  (SQL-only staff seeding helper)

_n = itertools.count(1)
STRONG = "Str0ng!Pass"
STRONGER = "N3w!Passw0rd"


class FakeCookies(dict):
    def save(self):
        pass


def uname(prefix="till"):
    return f"{prefix}{next(_n)}.{os.getpid()}"[:30]


def new_staff(w, role="cashier", **kw):
    """Create a staff account through the real service; returns (result, user_id)."""
    res, msg = staff.create_staff(w.uid, w.bid, kw.pop("full_name", "Ngozi Okafor"), kw.pop("phone", "08012345678"),
                                  role, kw.pop("username", uname()), **kw)
    assert res, msg
    return res, res["user_id"]


def login_ok(username, password):
    st.session_state.pop("user_id", None)
    return auth.login_user(username, password)


def tokens(user_id):
    return one("SELECT COUNT(*) AS n FROM session_tokens WHERE user_id=%s", (user_id,))["n"]


def give_session(user_id):
    raw = auth.create_session_token(user_id, FakeCookies())
    return raw


def user_row(uid):
    return one("SELECT * FROM users WHERE id=%s", (uid,))


def member_row(mid):
    return one("SELECT * FROM business_members WHERE id=%s", (mid,))


def stored_perms(mid):
    return {r["permission"] for r in q("SELECT permission FROM business_member_permissions WHERE member_id=%s", (mid,))}


# ══ temporary passwords and placeholder emails ═══════════════════════════════

def test_generated_temp_passwords_always_meet_the_password_rules_and_are_unique():
    seen = set()
    for _ in range(300):
        p = staff.generate_temp_password()
        assert len(p) == staff.TEMP_PASSWORD_LENGTH
        assert auth.validate_password(p) == (True, "")
        assert not set(p) & set("IOl01")                  # no look-alike characters
        seen.add(p)
    assert len(seen) == 300


def test_placeholder_emails_are_random_internal_and_recognisable():
    a, b = staff.make_placeholder_email(), staff.make_placeholder_email()
    assert a != b
    assert re.fullmatch(r"staff-[0-9a-f]{24}@staff\.invalid", a)
    assert staff.is_placeholder_email(a) and staff.is_placeholder_email(a.upper())
    assert not staff.is_placeholder_email("owner@example.com") and not staff.is_placeholder_email(None)


def test_suggest_username():
    assert staff.suggest_username("Ngozi  Okafor") == "ngozi.okafor"
    assert staff.suggest_username("  ") == "staff"
    assert USERNAME_OK(staff.suggest_username("Adaeze Chukwuemeka Nwosu-Eze Junior"))


def USERNAME_OK(u):
    return staff.USERNAME_RE.fullmatch(u) is not None


# ══ database guards (a staff account can never be an owner; an owner never staff) ═

def test_a_staff_account_cannot_create_or_own_a_business():
    w = World()
    _res, suid = new_staff(w)
    bid, msg = create_business(suid, "My Own Shop", "Mini Mart")
    assert bid is None and "staff account cannot own" in msg
    with pytest.raises(psycopg2.Error, match="staff account cannot own"):
        q("UPDATE businesses SET owner_user_id=%s WHERE id=%s", (suid, w.bid))
    assert one("SELECT owner_user_id FROM businesses WHERE id=%s", (w.bid,))["owner_user_id"] == w.uid


def test_an_existing_owner_can_never_be_turned_into_staff_or_added_as_a_member():
    w = World()
    with pytest.raises(psycopg2.Error, match="owner cannot be changed into a staff"):
        q("UPDATE users SET account_type='staff' WHERE id=%s", (w.uid,))
    assert user_row(w.uid)["account_type"] == "user"
    with pytest.raises(psycopg2.Error, match="Only a staff account"):
        q("INSERT INTO business_members (business_id, user_id, role, full_name) VALUES (%s,%s,'manager','Boss')",
          (w.bid, w.uid))
    assert resolve_access(w.uid, w.bid).is_owner


def test_a_staff_account_cannot_be_changed_back_into_an_ordinary_account():
    w = World()
    _res, suid = new_staff(w)
    with pytest.raises(psycopg2.Error, match="cannot be changed into another account type"):
        q("UPDATE users SET account_type='user' WHERE id=%s", (suid,))
    q("UPDATE users SET surname='Renamed' WHERE id=%s", (suid,))          # unrelated edits are fine
    assert user_row(suid)["account_type"] == "staff"


def test_a_business_owner_user_who_owns_nothing_cannot_be_made_a_member_of_anothers_business():
    w = World()
    plain = make_user()
    with pytest.raises(psycopg2.Error):
        q("INSERT INTO business_members (business_id, user_id, role, full_name) VALUES (%s,%s,'cashier','X')",
          (w.bid, plain))


# ══ creating staff ═══════════════════════════════════════════════════════════

def test_owner_creates_a_staff_account_with_a_hashed_password_and_forced_change():
    w = World()
    res, msg = staff.create_staff(w.uid, w.bid, "  Ngozi   Okafor ", "08012345678", "cashier", "Ngozi.OKAFOR")
    assert res, msg
    assert res["username"] == "ngozi.okafor" and res["full_name"] == "Ngozi Okafor" and res["role"] == "cashier"
    temp = res["temp_password"]
    assert auth.validate_password(temp) == (True, "")
    u = user_row(res["user_id"])
    assert (u["account_type"], u["must_change_password"], u["role"], u["email_verified"]) == ("staff", True, "user", 1)
    assert u["phone_number"] is None                                     # phone lives on the membership, not users
    assert staff.is_placeholder_email(u["email"]) and u["email"] != "" and "okafor" not in u["email"]
    pw = bytes(u["password"])
    assert pw.startswith(b"$2") and temp.encode() not in pw and pw != temp.encode()      # bcrypt hash, never the password
    assert auth.check_password(temp, u["password"]) and not auth.check_password("wrong", u["password"])
    m = member_row(res["member_id"])
    assert (m["business_id"], m["user_id"], m["role"], m["full_name"], m["status"]) == (w.bid, res["user_id"], "cashier", "Ngozi Okafor", "active")
    assert m["phone"] == "+2348012345678" and m["created_by"] == w.uid
    assert stored_perms(m["id"]) == set(P.ROLE_TEMPLATES["cashier"])     # template COPIED into explicit rows
    assert one("SELECT COUNT(*) AS n FROM business_member_permissions WHERE member_id=%s AND granted_by=%s",
               (m["id"], w.uid))["n"] == len(P.ROLE_TEMPLATES["cashier"])


def test_every_staff_role_gets_its_template_and_employee_starts_with_nothing():
    w = World()
    for role in P.STAFF_ROLES:
        res, _ = new_staff(w, role)
        assert stored_perms(res["member_id"]) == set(P.ROLE_TEMPLATES[role])
    emp, _ = new_staff(w, "employee")
    assert stored_perms(emp["member_id"]) == set()


def test_staff_can_be_given_a_custom_permission_set_and_an_owner_chosen_temp_password():
    w = World()
    res, msg = staff.create_staff(w.uid, w.bid, "Tunde Bello", None, "employee", uname(), temp_password=STRONG,
                                  permissions=["view_inventory", "adjust_stock"])
    assert res, msg
    assert res["temp_password"] == STRONG
    assert stored_perms(res["member_id"]) == {"view_inventory", "adjust_stock"}
    assert auth.check_password(STRONG, user_row(res["user_id"])["password"])
    assert member_row(res["member_id"])["phone"] is None


@pytest.mark.parametrize("kwargs,needle", [
    (dict(full_name=""), "full name"), (dict(full_name="A"), "full name"),
    (dict(full_name="x" * 81), "too long"),
    (dict(phone="123"), "valid Nigerian phone"), (dict(phone="not a phone"), "valid Nigerian phone"),
    (dict(role="owner"), "choose a role"), (dict(role="admin"), "choose a role"), (dict(role=""), "choose a role"),
    (dict(role=None), "choose a role"),
    (dict(username="ab"), "3 to 30"), (dict(username="has space"), "3 to 30"), (dict(username="-lead"), "3 to 30"),
    (dict(username="x" * 31), "3 to 30"), (dict(username="bad/char"), "3 to 30"), (dict(username=""), "3 to 30"),
    (dict(temp_password="short1!A"[:5]), "8 characters"), (dict(temp_password="alllowercase1!"), "uppercase"),
    (dict(permissions=["manage_staff"]), "only be used by the owner"),
    (dict(permissions=["view_audit_log"]), "only be used by the owner"),
    (dict(permissions=["fly_plane"]), "Unknown permission"),
])
def test_invalid_staff_details_are_rejected_and_nothing_is_created(kwargs, needle):
    w = World()
    before = one("SELECT COUNT(*) AS n FROM users")["n"]
    args = dict(full_name="Ngozi Okafor", phone="08012345678", role="cashier", username=uname())
    args.update(kwargs)
    res, msg = staff.create_staff(w.uid, w.bid, args.pop("full_name"), args.pop("phone"), args.pop("role"),
                                  args.pop("username"), **args)
    assert res is None and needle.lower() in msg.lower()
    assert one("SELECT COUNT(*) AS n FROM users")["n"] == before
    assert one("SELECT COUNT(*) AS n FROM business_members WHERE business_id=%s", (w.bid,))["n"] == 0


def test_usernames_are_unique_across_the_whole_app_ignoring_case():
    w, other = World(), World()
    taken = one("SELECT username FROM users WHERE id=%s", (w.uid,))["username"]
    res, msg = staff.create_staff(w.uid, w.bid, "A Name", None, "cashier", taken.upper())
    assert res is None and "already taken" in msg                          # clashes with an ordinary user
    first, _ = new_staff(w, username=uname("shared"))
    res, msg = staff.create_staff(other.uid, other.bid, "B Name", None, "cashier", first["username"].upper())
    assert res is None and "already taken" in msg                          # clashes with another business's staff


def test_two_simultaneous_creations_of_the_same_username_make_exactly_one_account():
    w = World()
    name, out, gate = uname("race"), [], threading.Barrier(2)

    def go():
        gate.wait()
        out.append(staff.create_staff(w.uid, w.bid, "Race Runner", None, "cashier", name))

    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(r is not None for r, _ in out) == [False, True]
    assert one("SELECT COUNT(*) AS n FROM users WHERE username=%s", (name,))["n"] == 1
    assert one("SELECT COUNT(*) AS n FROM business_members WHERE business_id=%s", (w.bid,))["n"] == 1


def test_a_business_cannot_exceed_the_staff_limit():
    w = World()
    for _ in range(staff.MAX_STAFF_PER_BUSINESS):
        make_staff(w.bid, "employee")
    res, msg = staff.create_staff(w.uid, w.bid, "One Too Many", None, "cashier", uname())
    assert res is None and "at most" in msg


def test_a_new_staff_login_gets_no_access_until_the_temporary_password_is_changed():
    w = World()
    res, uid = new_staff(w)
    assert resolve_access(uid, w.bid) is None
    assert access.get_accessible_businesses(uid) == []
    assert resolve_access(uid, w.bid, allow_pending_password_change=True).role == "cashier"


# ══ owner-only enforcement: nobody else can manage staff ═════════════════════

def _calls(w, mid):
    """Every management function, as (name, callable taking an actor user id)."""
    return [
        ("create", lambda a: staff.create_staff(a, w.bid, "New Person", None, "cashier", uname("evil"))),
        ("list", lambda a: staff.list_staff(a, w.bid)),
        ("get", lambda a: staff.get_staff(a, w.bid, mid)),
        ("update", lambda a: staff.update_staff_details(a, w.bid, mid, "Hacked Name", None)),
        ("role", lambda a: staff.set_staff_role(a, w.bid, mid, "manager")),
        ("perms", lambda a: staff.set_staff_permissions(a, w.bid, mid, list(P.GRANTABLE_PERMISSIONS))),
        ("deactivate", lambda a: staff.deactivate_staff(a, w.bid, mid)),
        ("reactivate", lambda a: staff.reactivate_staff(a, w.bid, mid)),
        ("reset", lambda a: staff.reset_staff_password(a, w.bid, mid)),
    ]


def test_strangers_and_other_owners_cannot_manage_this_businesss_staff():
    w, other = World(), World()
    res, _ = new_staff(w)
    mid = res["member_id"]
    snapshot = (dict(member_row(mid)), stored_perms(mid), bytes(user_row(res["user_id"])["password"]))
    admin = make_user()
    q("UPDATE users SET role='admin' WHERE id=%s", (admin,))
    for who in (other.uid, make_user(), admin):                      # another owner, a stranger, an app admin
        for name, call in _calls(w, mid):
            with pytest.raises(NotAMember):
                call(who)
    assert (dict(member_row(mid)), stored_perms(mid), bytes(user_row(res["user_id"])["password"])) == snapshot


def test_staff_of_every_role_cannot_manage_staff_even_with_every_permission_ticked():
    w = World()
    res, _ = new_staff(w, "cashier")
    mid = res["member_id"]
    for role in P.STAFF_ROLES:
        uid, _m = make_staff(w.bid, role, grants=list(P.GRANTABLE_PERMISSIONS))   # the most a staff row can ever hold
        assert resolve_access(uid, w.bid) is not None
        for name, call in _calls(w, mid):
            with pytest.raises(MissingPermission):
                call(uid)
    assert stored_perms(mid) == set(P.ROLE_TEMPLATES["cashier"]) and member_row(mid)["role"] == "cashier"


def test_staff_cannot_promote_themselves_change_their_own_role_or_permissions_or_create_an_owner():
    w = World()
    res, suid = new_staff(w, "cashier")
    mid = res["member_id"]
    bare = set(P.ROLE_TEMPLATES["cashier"])
    # while still on the temporary password the login has no access at all (an even earlier refusal)
    for fn in (lambda: staff.set_staff_permissions(suid, w.bid, mid, list(P.GRANTABLE_PERMISSIONS)),
               lambda: staff.set_staff_role(suid, w.bid, mid, "manager"),
               lambda: staff.reactivate_staff(suid, w.bid, mid),
               lambda: staff.reset_staff_password(suid, w.bid, mid),
               lambda: staff.create_staff(suid, w.bid, "Mini Me", None, "manager", uname("mini"))):
        with pytest.raises(AccessDenied):
            fn()
    # even a staff login that has finished its password change
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (suid,))
    for fn in (lambda: staff.set_staff_permissions(suid, w.bid, mid, ["record_sales", "view_profit"]),
               lambda: staff.set_staff_role(suid, w.bid, mid, "manager"),
               lambda: staff.deactivate_staff(suid, w.bid, mid)):
        with pytest.raises(MissingPermission):
            fn()
    assert stored_perms(mid) == bare and member_row(mid)["role"] == "cashier" and member_row(mid)["status"] == "active"
    assert user_row(suid)["account_type"] == "staff"
    assert one("SELECT COUNT(*) AS n FROM businesses WHERE owner_user_id=%s", (suid,))["n"] == 0


def test_an_owner_of_another_business_cannot_reach_this_staff_member_by_id():
    w, other = World(), World()
    res, _ = new_staff(w)
    mid = res["member_id"]
    for ok_or_none, msg in (
        staff.update_staff_details(other.uid, other.bid, mid, "Hacked", None),
        staff.set_staff_role(other.uid, other.bid, mid, "manager"),
        staff.set_staff_permissions(other.uid, other.bid, mid, ["view_sales"]),
        staff.deactivate_staff(other.uid, other.bid, mid),
        staff.reactivate_staff(other.uid, other.bid, mid),
        staff.reset_staff_password(other.uid, other.bid, mid),
    ):
        assert not ok_or_none and msg == staff.MSG_NOT_FOUND            # looks up (member AND business)
    assert staff.get_staff(other.uid, other.bid, mid) is None
    assert member_row(mid)["full_name"] == "Ngozi Okafor" and member_row(mid)["status"] == "active"
    assert [s["member_id"] for s in staff.list_staff(other.uid, other.bid)] == []


def test_the_owner_role_can_never_be_assigned_and_owner_only_permissions_can_never_be_granted():
    w = World()
    res, _ = new_staff(w)
    mid = res["member_id"]
    assert staff.set_staff_role(w.uid, w.bid, mid, "owner")[0] is None
    assert staff.set_staff_role(w.uid, w.bid, mid, "admin")[0] is None
    for p in P.OWNER_ONLY_PERMISSIONS:
        assert staff.set_staff_permissions(w.uid, w.bid, mid, [p, "view_sales"])[0] is None
    assert member_row(mid)["role"] == "cashier" and stored_perms(mid) == set(P.ROLE_TEMPLATES["cashier"])


def test_existing_owner_keeps_full_access_and_can_manage_staff():
    w = World()
    ctx = resolve_access(w.uid, w.bid)
    assert ctx.is_owner and ctx.can("manage_staff") and ctx.can("view_profit")
    res, _ = new_staff(w)
    assert [s["member_id"] for s in staff.list_staff(w.uid, w.bid)] == [res["member_id"]]
    assert resolve_access(w.uid, w.bid).is_owner and user_row(w.uid)["account_type"] == "user"


# ══ reading and editing ══════════════════════════════════════════════════════

def test_owner_screens_never_expose_emails_or_password_data():
    w = World()
    res, _ = new_staff(w)
    view = {"list": staff.list_staff(w.uid, w.bid), "one": staff.get_staff(w.uid, w.bid, res["member_id"])}
    text = json.dumps(view, default=str).lower()
    assert "staff.invalid" not in text and "@" not in text and "$2b$" not in text
    for row in view["list"] + [view["one"]]:
        assert not {k for k in row if "email" in k or "password_hash" in k or k == "password"}
    assert view["list"][0]["must_change_password"] is True and view["list"][0]["status"] == "active"
    assert view["list"][0]["username"] == res["username"] and view["list"][0]["permission_count"] == len(P.ROLE_TEMPLATES["cashier"])


def test_list_puts_active_staff_first_and_shows_last_access():
    w = World()
    a, _ = new_staff(w, full_name="Zainab Musa")
    b, _ = new_staff(w, full_name="Adaeze Obi")
    c, _ = new_staff(w, full_name="Chidi Eze")
    assert staff.deactivate_staff(w.uid, w.bid, c["member_id"])[0]
    names = [s["full_name"] for s in staff.list_staff(w.uid, w.bid)]
    assert names == ["Adaeze Obi", "Zainab Musa", "Chidi Eze"]
    assert staff.list_staff(w.uid, w.bid)[0]["last_access_at"] is None
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (b["user_id"],))
    assert access.touch_last_access(b["user_id"], w.bid)
    assert staff.get_staff(w.uid, w.bid, b["member_id"])["last_access_at"] is not None


def test_get_staff_shows_stored_and_effective_permissions_and_hides_treatment_when_off():
    owner = make_user()
    bid, _ = create_business(owner, "Corner Mart", "Mini Mart")              # Treatment Management OFF
    res, msg = staff.create_staff(owner, bid, "Kemi Ade", None, "employee", uname(),
                                  permissions=["view_sales", "view_treatments"])
    assert res, msg
    g = staff.get_staff(owner, bid, res["member_id"])
    assert g["permissions"] == ["view_sales", "view_treatments"] and g["effective_permissions"] == ["view_sales"]
    assert set_treatment_management(bid, owner, True)[0]
    assert staff.get_staff(owner, bid, res["member_id"])["effective_permissions"] == ["view_sales", "view_treatments"]
    assert staff.get_staff(owner, bid, 10 ** 9) is None and staff.get_staff(owner, bid, "x") is None


def test_update_details_validates_and_persists():
    w = World()
    res, _ = new_staff(w)
    assert staff.update_staff_details(w.uid, w.bid, res["member_id"], "Ngozi A. Okafor", "07011112222") == (True, "Details updated.")
    m = member_row(res["member_id"])
    assert (m["full_name"], m["phone"]) == ("Ngozi A. Okafor", "+2347011112222")
    assert staff.update_staff_details(w.uid, w.bid, res["member_id"], "X", None)[0] is False
    assert staff.update_staff_details(w.uid, w.bid, res["member_id"], "Fine Name", "12")[0] is False
    assert staff.update_staff_details(w.uid, w.bid, res["member_id"], "Fine Name", "")[0] is True
    assert member_row(res["member_id"])["phone"] is None
    assert staff.update_staff_details(w.uid, w.bid, 10 ** 9, "Fine Name", None) == (False, staff.MSG_NOT_FOUND)


def test_changing_role_reapplies_the_template_unless_told_to_keep_permissions():
    w = World()
    res, suid = new_staff(w, "cashier")
    mid = res["member_id"]
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (suid,))
    diff, msg = staff.set_staff_role(w.uid, w.bid, mid, "manager")
    assert diff["role_before"] == "cashier" and diff["role_after"] == "manager"
    assert stored_perms(mid) == set(P.ROLE_TEMPLATES["manager"])
    assert set(diff["added"]) == set(P.ROLE_TEMPLATES["manager"]) - set(P.ROLE_TEMPLATES["cashier"]) and diff["removed"] == []
    assert resolve_access(suid, w.bid).permissions >= {"adjust_stock", "process_returns"}      # takes effect at once
    custom = ["view_sales", "view_profit"]
    assert staff.set_staff_permissions(w.uid, w.bid, mid, custom)[0]
    diff, _ = staff.set_staff_role(w.uid, w.bid, mid, "employee", keep_permissions=True)
    assert diff["added"] == diff["removed"] == [] and stored_perms(mid) == set(custom)
    assert member_row(mid)["role"] == "employee"
    assert staff.set_staff_role(w.uid, w.bid, mid, "boss")[0] is None


def test_set_permissions_replaces_the_set_reports_the_difference_and_applies_immediately():
    w = World()
    res, suid = new_staff(w, "cashier")
    mid = res["member_id"]
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (suid,))
    assert resolve_access(suid, w.bid).can("record_sales") and not resolve_access(suid, w.bid).can("view_profit")
    diff, msg = staff.set_staff_permissions(w.uid, w.bid, mid, ["view_sales", "view_profit"])
    assert diff == {"added": ["view_profit"], "removed": sorted(set(P.ROLE_TEMPLATES["cashier"]) - {"view_sales"})}, msg
    ctx = resolve_access(suid, w.bid)
    assert ctx.permissions == {"view_sales", "view_profit"} and not ctx.can("record_sales")
    assert staff.set_staff_permissions(w.uid, w.bid, mid, [])[0] == {"added": [], "removed": ["view_profit", "view_sales"]}
    assert resolve_access(suid, w.bid).permissions == frozenset()
    assert staff.set_staff_permissions(w.uid, w.bid, mid, ["nonsense"])[0] is None


# ══ sessions, deactivation, reactivation, resets ═════════════════════════════

def test_deactivation_signs_the_person_out_everywhere_and_blocks_every_way_back_in():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (suid,))
    other, ouid = new_staff(w)                                       # a colleague
    owner_tok, colleague_tok = give_session(w.uid), give_session(ouid)
    t1, t2 = give_session(suid), give_session(suid)
    assert tokens(suid) == 2
    assert auth.validate_session_token(t1, FakeCookies())[0] == suid and resolve_access(suid, w.bid) is not None
    assert login_ok(res["username"], STRONG) == suid

    ok, msg = staff.deactivate_staff(w.uid, w.bid, res["member_id"])
    assert ok
    assert tokens(suid) == 0                                          # every session gone
    assert tokens(ouid) == 1 and tokens(w.uid) >= 1                   # colleague and owner untouched
    assert auth.validate_session_token(t1, FakeCookies()) == (None, None)
    assert auth.validate_session_token(t2, FakeCookies()) == (None, None)
    assert resolve_access(suid, w.bid) is None and access.get_accessible_businesses(suid) == []
    st.messages.clear()
    assert login_ok(res["username"], STRONG) is None                   # cannot sign in again
    assert any("not active" in m for _, m in st.messages)
    assert staff.get_staff_session_state(suid)["state"] == "deactivated"
    m = member_row(res["member_id"])
    assert m["status"] == "inactive" and m["deactivated_at"] is not None and m["deactivated_by"] == w.uid
    assert staff.deactivate_staff(w.uid, w.bid, res["member_id"])[0]    # repeating is safe
    assert auth.validate_session_token(colleague_tok, FakeCookies())[0] == ouid


def test_a_cookie_for_a_deactivated_account_stops_working_even_if_the_token_row_survives():
    w = World()
    res, suid = new_staff(w)
    tok = give_session(suid)
    assert auth.validate_session_token(tok, FakeCookies())[0] == suid
    q("UPDATE business_members SET status='inactive' WHERE id=%s", (res["member_id"],))   # switched off WITHOUT the service
    assert tokens(suid) == 1
    assert auth.validate_session_token(tok, FakeCookies()) == (None, None)
    q("UPDATE business_members SET status='active' WHERE id=%s", (res["member_id"],))
    assert auth.validate_session_token(tok, FakeCookies())[0] == suid


def test_persistent_login_for_ordinary_users_is_unchanged():
    uid = make_user()
    q("UPDATE users SET email_verified=1 WHERE id=%s", (uid,))
    tok = give_session(uid)
    assert auth.validate_session_token(tok, FakeCookies()) == (uid, "user")
    assert auth.validate_session_token("not-a-token", FakeCookies()) == (None, None)


def test_reactivation_issues_a_fresh_temporary_password_and_does_not_revive_the_old_one():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    q("UPDATE users SET must_change_password=FALSE WHERE id=%s", (suid,))
    assert staff.deactivate_staff(w.uid, w.bid, res["member_id"])[0]
    assert staff.reactivate_staff(w.uid, w.bid, 10 ** 9)[0] is None
    back, msg = staff.reactivate_staff(w.uid, w.bid, res["member_id"])
    assert back and back["username"] == res["username"] and back["temp_password"] != STRONG
    assert member_row(res["member_id"])["status"] == "active" and member_row(res["member_id"])["deactivated_at"] is None
    assert login_ok(res["username"], STRONG) is None                  # the OLD password is dead
    assert login_ok(res["username"], back["temp_password"]) == suid
    assert user_row(suid)["must_change_password"] is True and resolve_access(suid, w.bid) is None   # must change first
    assert staff.get_staff_session_state(suid)["state"] == "must_change_password"
    assert staff.reactivate_staff(w.uid, w.bid, res["member_id"])[0] is None                       # already active
    assert staff.reactivate_staff(w.uid, w.bid, res["member_id"], temp_password="weak")[0] is None


def test_password_reset_replaces_the_password_revokes_sessions_and_forces_a_change():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    assert staff.staff_change_own_password(suid, STRONG, STRONGER)[0]
    assert resolve_access(suid, w.bid) is not None
    give_session(suid); give_session(suid)
    new, msg = staff.reset_staff_password(w.uid, w.bid, res["member_id"])
    assert new and new["username"] == res["username"] and new["temp_password"] not in (STRONG, STRONGER)
    assert tokens(suid) == 0
    assert login_ok(res["username"], STRONGER) is None and login_ok(res["username"], new["temp_password"]) == suid
    assert resolve_access(suid, w.bid) is None                         # no access until they choose their own
    assert user_row(suid)["must_change_password"] is True
    assert staff.reset_staff_password(w.uid, w.bid, res["member_id"], temp_password="weak")[0] is None
    own, _ = staff.reset_staff_password(w.uid, w.bid, res["member_id"], temp_password=STRONG)
    assert own["temp_password"] == STRONG and auth.check_password(STRONG, user_row(suid)["password"])
    assert staff.reset_staff_password(w.uid, w.bid, 10 ** 9)[0] is None


def test_resetting_one_staff_members_password_never_affects_another():
    w = World()
    a, auid = new_staff(w, temp_password=STRONG)
    b, buid = new_staff(w, temp_password=STRONG)
    tb = give_session(buid)
    before = bytes(user_row(buid)["password"])
    staff.reset_staff_password(w.uid, w.bid, a["member_id"])
    assert bytes(user_row(buid)["password"]) == before and tokens(buid) == 1
    assert auth.validate_session_token(tb, FakeCookies())[0] == buid


# ══ the staff member changing their own password ═════════════════════════════

def test_staff_member_replaces_the_temporary_password_and_gains_access():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    assert login_ok(res["username"], STRONG) == suid
    keep, other = give_session(suid), give_session(suid)
    ok, msg = staff.staff_change_own_password(suid, STRONG, STRONGER, keep_token=keep)
    assert ok, msg
    u = user_row(suid)
    assert u["must_change_password"] is False and auth.check_password(STRONGER, u["password"])
    assert STRONGER.encode() not in bytes(u["password"])
    assert tokens(suid) == 1                                           # the session in use survives; others are revoked
    assert auth.validate_session_token(keep, FakeCookies())[0] == suid
    assert auth.validate_session_token(other, FakeCookies()) == (None, None)
    assert resolve_access(suid, w.bid).role == "cashier"
    assert login_ok(res["username"], STRONG) is None and login_ok(res["username"], STRONGER) == suid
    assert staff.get_staff_session_state(suid)["state"] == "active"


@pytest.mark.parametrize("current,new,needle", [
    ("wrong", STRONGER, "current password is not correct"),
    (STRONG, "short", "8 characters"), (STRONG, "alllowercase1!", "uppercase"),
    (STRONG, "NoDigits!Here", "digit"), (STRONG, "NoSymbol1Here", "special"),
    (STRONG, STRONG, "different"),
    (None, STRONGER, "current password is not correct"),
])
def test_bad_password_changes_are_refused_and_change_nothing(current, new, needle):
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    before = bytes(user_row(suid)["password"])
    ok, msg = staff.staff_change_own_password(suid, current, new)
    assert ok is False and needle.lower() in msg.lower()
    assert bytes(user_row(suid)["password"]) == before and user_row(suid)["must_change_password"] is True


def test_a_password_cannot_be_the_username():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG, username="ngozi.okafor1")
    assert auth.validate_password("Ngozi.Okafor1")[0]                  # meets the normal rules...
    ok, msg = staff.staff_change_own_password(suid, STRONG, "Ngozi.Okafor1")
    assert ok is False and "username" in msg                           # ...but is just the username
    assert user_row(suid)["must_change_password"] is True


def test_password_change_attempts_are_rate_limited():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    for _ in range(5):
        assert "not correct" in staff.staff_change_own_password(suid, "wrong", STRONGER)[1]
    ok, msg = staff.staff_change_own_password(suid, STRONG, STRONGER)       # even the right password is held back
    assert ok is False and "Too many attempts" in msg
    assert auth.check_password(STRONG, user_row(suid)["password"])


def test_only_active_staff_accounts_can_use_the_staff_password_change():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    assert staff.deactivate_staff(w.uid, w.bid, res["member_id"])[0]
    assert staff.staff_change_own_password(suid, STRONG, STRONGER)[0] is False
    assert staff.staff_change_own_password(w.uid, "anything", STRONGER)[0] is False      # an owner is not a staff account
    for bad in (None, "x", True, 1.5, 10 ** 12):
        assert staff.staff_change_own_password(bad, STRONG, STRONGER)[0] is False


# ══ staff session state (used to gate every staff page load) ═════════════════

def test_session_state_for_every_kind_of_login():
    w = World()
    assert staff.get_staff_session_state(w.uid) is None                      # an owner is not staff
    assert staff.get_staff_session_state(make_user()) is None
    for bad in (None, "x", True, 1.5, 10 ** 12):
        assert staff.get_staff_session_state(bad) is None
    res, suid = new_staff(w, temp_password=STRONG)
    s = staff.get_staff_session_state(suid)
    assert s["state"] == "must_change_password" and s["permissions"] == frozenset()
    assert (s["business_id"], s["business_name"], s["role"], s["full_name"]) == (w.bid, "Test Pharmacy", "cashier", "Ngozi Okafor")
    assert staff.staff_change_own_password(suid, STRONG, STRONGER)[0]
    s = staff.get_staff_session_state(suid)
    assert s["state"] == "active" and s["permissions"] == P.ROLE_TEMPLATES["cashier"] and s["treatment_enabled"] is True
    assert not [k for k in s if "email" in k] and "staff.invalid" not in json.dumps(s, default=str)
    staff.deactivate_staff(w.uid, w.bid, res["member_id"])
    assert staff.get_staff_session_state(suid)["state"] == "deactivated"
    q("DELETE FROM business_members WHERE id=%s", (res["member_id"],))
    assert staff.get_staff_session_state(suid)["state"] == "no_access"


def test_session_state_follows_permission_and_feature_changes_immediately():
    owner = make_user()
    bid, _ = create_business(owner, "Corner Mart", "Mini Mart")
    res, msg = staff.create_staff(owner, bid, "Kemi Ade", None, "employee", uname(), temp_password=STRONG,
                                  permissions=["view_sales", "view_treatments"])
    suid = res["user_id"]
    assert staff.staff_change_own_password(suid, STRONG, STRONGER)[0]
    assert staff.get_staff_session_state(suid)["permissions"] == {"view_sales"}
    assert set_treatment_management(bid, owner, True)[0]
    assert staff.get_staff_session_state(suid)["permissions"] == {"view_sales", "view_treatments"}
    staff.set_staff_permissions(owner, bid, res["member_id"], [])
    assert staff.get_staff_session_state(suid)["permissions"] == frozenset()


# ══ placeholder emails are never used by recovery flows ══════════════════════

def test_email_and_sms_recovery_never_touch_staff_accounts():
    w = World()
    res, suid = new_staff(w, temp_password=STRONG)
    email = user_row(suid)["email"]
    assert staff.is_placeholder_email(email)
    q("UPDATE users SET phone_number='+2348099990000' WHERE id=%s", (suid,))     # even if a phone were ever set
    assert auth.request_password_reset(email) == (False, "Email not found")
    assert auth.resend_verification(email) == (False, "Email not found")
    assert auth.request_password_reset_by_phone("08099990000") == (False, "Phone number not found")
    row = user_row(suid)
    assert row["verification_code"] is None and row["verification_code_expires_at"] is None
    # a code that somehow exists cannot be redeemed to take over a staff login
    q("UPDATE users SET verification_code='123456', verification_code_expires_at=NOW() + interval '1 hour' WHERE id=%s", (suid,))
    before = bytes(user_row(suid)["password"])
    assert auth.reset_password(email, "123456", "Hijack!Pass1")[0] is False
    assert auth.reset_password_by_phone("08099990000", "123456", "Hijack!Pass1")[0] is False
    assert auth.verify_email_code(email, "123456")[0] is False
    assert bytes(user_row(suid)["password"]) == before


def test_email_recovery_still_works_for_ordinary_users():
    uid = make_user()
    email = user_row(uid)["email"]
    auth.request_password_reset(email)                                       # sending the email itself fails in tests; the code is stored first
    code = user_row(uid)["verification_code"]
    assert code and len(code) == 6
    assert auth.reset_password(email, code, "Brand!New1Pass") == (True, "Password reset successful")
    assert auth.check_password("Brand!New1Pass", user_row(uid)["password"])


# ══ Personal Mode is out of reach for staff (wiring) ═════════════════════════

def test_app_hands_staff_to_the_staff_area_before_anything_personal_is_built():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    src = open(os.path.join(root, "app.py"), encoding="utf-8").read()
    gate = src.index('if user.get("account_type") == "staff":')
    for later in ("run_retention_engine(user_id)", "Personal / Business mode switcher", 'st.session_state.app_mode == "personal"',
                  "get_onboarding_status(user_id)", "render_business_home"):
        assert src.index(later) > gate, later
    block = src[gate:gate + 300]
    assert "render_staff_area(user_id, cookies)" in block and "st.stop()" in block
    assert "account_type FROM users WHERE id=%s" in src
