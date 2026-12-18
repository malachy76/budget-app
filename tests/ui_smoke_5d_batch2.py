# Standalone UI smoke test for Phase 5D Batch 2 (REAL Streamlit AppTest + throw-away PostgreSQL).
# Runs the REAL app.py (and the staff area page) as an owner and as staff.
# Usage:  cd <repo> && python3 tests/ui_smoke_5d_batch2.py        (needs: pip install streamlit extra-streamlit-components)
import os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/tests")
import pgserver
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_ui5d_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
wd = tempfile.mkdtemp(prefix="br_ui5d_wd_"); os.makedirs(wd + "/.streamlit")
open(wd + "/.streamlit/secrets.toml", "w").write('SUPABASE_DB_URL = "%s"\n' % srv.get_uri())
os.chdir(wd)
from streamlit.testing.v1 import AppTest
import models; models.create_tables()
from helpers import q, one, make_user
from business import create_business
import staff, auth

STRONG, STRONGER = "Str0ng!Pass", "N3w!Passw0rd"
owner = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner,))
bid, _ = create_business(owner, "Grace Pharmacy", "Pharmacy")
res, msg = staff.create_staff(owner, bid, "Ngozi Okafor", "08012345678", "cashier", "ngozi.okafor", temp_password=STRONG)
assert res, msg
suid = res["user_id"]

def app_for(uid, **state):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid
    for k, v in state.items():
        at.session_state[k] = v
    return at

def texts(at):
    parts = []
    for coll in (at.markdown, at.title, at.header, at.subheader, at.caption, at.error, at.info, at.success, at.warning):
        parts += [e.value for e in coll]
    parts += [str(r.label) for r in at.radio] + [str(b.label) for b in at.button]
    return " | ".join(parts)

def open_account(at):
    """Batch 4: an active staff member lands on their first allowed page; open the account page explicitly."""
    at.sidebar.radio(key="staff_nav_radio").set_value("My Account").run()
    return at

def ok(at, label):
    assert not at.exception, (label, [e.value for e in at.exception]); print("  ok:", label)

print("1. sanity: the real app runs for an ordinary owner and offers the Personal/Business switch")
at = app_for(owner, session_token="owner-tok").run(); ok(at, "owner app run")
assert any(r.label == "Workspace" for r in at.radio), "owner should still see the Workspace switch"
print("  ok: owner sees the Workspace (Personal / Business) switch — unchanged")

print("2. staff login still on the temporary password -> forced change, nothing else")
at = app_for(suid, session_token="staff-tok").run(); ok(at, "staff first run")
t = texts(at)
assert "Choose your password" in t and "Welcome, Ngozi Okafor" in t, t
assert not any(r.label == "Workspace" for r in at.radio)
for banned in ("Personal", "Dashboard", "Expenses", "Savings Goals", "Business Home", "Products / Inventory", "Admin Panel"):
    assert banned not in t, (banned, t)
print("  ok: only the change-password screen is shown (no Workspace switch, no Personal or Business pages)")

print("3. wrong current password and mismatched confirmation are refused")
at.text_input(key="staff_pw_current").set_value("Wrong!Pass1")
at.text_input(key="staff_pw_new").set_value(STRONGER); at.text_input(key="staff_pw_again").set_value(STRONGER)
at.button(key="staff_pw_save").click().run(); ok(at, "wrong current")
assert any("not correct" in e.value for e in at.error), [e.value for e in at.error]
assert one("SELECT must_change_password FROM users WHERE id=%s", (suid,))["must_change_password"] is True
at.text_input(key="staff_pw_current").set_value(STRONG)
at.text_input(key="staff_pw_new").set_value(STRONGER); at.text_input(key="staff_pw_again").set_value("different")
at.button(key="staff_pw_save").click().run()
assert any("do not match" in e.value for e in at.error)
print("  ok: refused, flag unchanged")

print("4. correct change -> staff home (what they can do, no Personal Mode)")
at.text_input(key="staff_pw_current").set_value(STRONG)
at.text_input(key="staff_pw_new").set_value(STRONGER); at.text_input(key="staff_pw_again").set_value(STRONGER)
at.button(key="staff_pw_save").click().run(); ok(at, "changed")
open_account(at); ok(at, "account page")
u = one("SELECT must_change_password, password FROM users WHERE id=%s", (suid,))
assert u["must_change_password"] is False and auth.check_password(STRONGER, u["password"])
t = texts(at)
assert "Your password has been changed." in t and "Grace Pharmacy" in t and "Cashier" in t, t
assert "Record sales" in t and "Receive customer debt payments" in t
assert "See business profit" not in t and "Manage staff" not in t
for banned in ("Personal", "Dashboard", "Expenses", "Savings Goals", "Admin Panel"):
    assert banned not in t, (banned, t)
assert not any(r.label == "Workspace" for r in at.radio)
print("  ok: staff home shows business, role and exactly their permissions")
assert one("SELECT last_access_at FROM business_members WHERE id=%s", (res["member_id"],))["last_access_at"] is not None
print("  ok: last access recorded for the owner's staff screen")

print("5. a staff session cannot be pushed into Personal Mode")
at = app_for(suid, session_token="staff-tok", app_mode="personal").run(); ok(at, "forced personal")
open_account(at)
t = texts(at)
assert "What you can do" in t and "Dashboard" not in t and "Income" not in t and "Savings Goals" not in t
at = app_for(suid, session_token="staff-tok", app_mode="business").run(); ok(at, "forced business")
open_account(at)
assert "What you can do" in texts(at) and not any(r.label == "Workspace" for r in at.radio)
print("  ok: both app_mode values land in the staff area only")

print("6. the owner changes the staff member's permissions -> visible on the next click")
staff.set_staff_permissions(owner, bid, res["member_id"], ["view_sales", "view_profit"])
at = app_for(suid, session_token="staff-tok").run(); ok(at, "after perm change")
open_account(at)
t = texts(at); assert "See business profit" in t and "Record sales" not in t
print("  ok: permissions re-read from the database every run")

print("7. deactivation: an already-open session is cut off on its next click")
staff.deactivate_staff(owner, bid, res["member_id"])
at = app_for(suid, session_token="staff-tok").run(); ok(at, "after deactivation")
t = texts(at)
assert "switched off" in t and "What you can do" not in t and "Welcome" not in t.replace("Welcome to", "")
assert not any(r.label == "Workspace" for r in at.radio)
print("  ok: shows only 'access switched off' + Sign out")

print("8. reactivation + reset: back to the forced-change screen")
back, _ = staff.reactivate_staff(owner, bid, res["member_id"])
at = app_for(suid, session_token="staff-tok").run(); ok(at, "after reactivation")
assert "Choose your password" in texts(at)
print("  ok")

print("9. the owner is unaffected throughout")
at = app_for(owner, session_token="owner-tok").run(); ok(at, "owner again")
assert any(r.label == "Workspace" for r in at.radio)
assert one("SELECT account_type FROM users WHERE id=%s", (owner,))["account_type"] == "user"
print("  ok")
print("UI SMOKE (5D Batch 2) PASSED")
srv.cleanup()
