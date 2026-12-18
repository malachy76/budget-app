# Standalone UI test for Phase 5D Batch 5 — the owner's Staff Management screen
# (REAL Streamlit AppTest + throw-away PostgreSQL). Drives the real app.py as the owner,
# then checks the effect from the staff member's side.
# Usage:  cd <repo> && python3 tests/ui_smoke_5d_batch5.py     (needs: pip install streamlit extra-streamlit-components)
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/tests")
import pgserver
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_ui5d5_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
wd = tempfile.mkdtemp(prefix="br_ui5d5_wd_"); os.makedirs(wd + "/.streamlit")
open(wd + "/.streamlit/secrets.toml", "w").write('SUPABASE_DB_URL = "%s"\n' % srv.get_uri())
os.chdir(wd)
from streamlit.testing.v1 import AppTest
import models; models.create_tables()
from helpers import q, one, make_user
from business import create_business, set_treatment_management
import inventory, staff, auth, access, permissions as P

fails = []
def check(cond, label):
    if cond:
        print("  ok:", label)
    else:
        print("  FAIL:", label); fails.append(label)

COLLECTIONS = ("markdown", "caption", "title", "header", "subheader", "text", "code", "error", "warning", "info",
               "success", "metric", "button", "radio", "selectbox", "text_input", "number_input", "checkbox",
               "tabs", "expander", "dataframe", "table", "json")
def all_text(at):
    parts = []
    for coll in COLLECTIONS:
        try:
            items = getattr(at, coll)
        except Exception:
            continue
        for el in items:
            for attr in ("value", "label", "help", "options", "body", "placeholder"):
                v = getattr(el, attr, None)
                if v is not None:
                    parts.append(str(v))
    return " | ".join(parts)
def state_dump(at):
    try:
        return json.dumps({k: repr(v) for k, v in at.session_state.filtered_state.items()})
    except Exception:
        return json.dumps({k: repr(at.session_state[k]) for k in at.session_state})
def no_exc(at, label):
    check(not at.exception, f"{label}: no exception" + ("" if not at.exception else f" -> {[e.value for e in at.exception]}"))

owner = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner,))
bid, _ = create_business(owner, "Grace Pharmacy", "Pharmacy")
inventory.create_product(bid, owner, owner, "Paracetamol", None, None, "piece", "637.25", "1000", "100", 5, None)
owner2 = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner2,))
bid2, _ = create_business(owner2, "Other Shop", "Mini Mart")

def owner_app(uid=None, business=None, **state):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid or owner
    at.session_state["session_token"] = f"tok-{uid or owner}"
    at.session_state["active_business_id"] = business or bid
    at.session_state["app_mode"] = "business"
    at.session_state["biz_nav_radio"] = "Staff Management"
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()

def staff_app(uid, page=None):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid
    at.session_state["session_token"] = f"tok-{uid}"
    if page:
        at.session_state["staff_nav_radio"] = page
    return at.run()

def staff_nav(at):
    try:
        return list(at.sidebar.radio(key="staff_nav_radio").options)
    except Exception:
        return None

def secret_password(at):
    for c in at.code:
        if "Temporary password:" in c.value:
            return c.value.split("Temporary password:")[1].strip()
    return None

def row(username):
    return one("SELECT u.id AS uid, u.password, u.must_change_password, u.email, bm.* FROM users u JOIN business_members bm ON bm.user_id=u.id WHERE u.username=%s", (username,))

# ══════════════════════════════════════════════════════════════════════════════
print("1. THE EMPTY SCREEN AND THE MENU")
at = owner_app(); no_exc(at, "owner opens Staff Management")
t = all_text(at)
check("Staff Management" in list(at.sidebar.radio(key="biz_nav_radio").options), "the owner's menu has the new Staff Management item")
check("You have not added any staff yet" in t and any(b.key == "stf_add_btn" for b in at.button), "an empty business invites the owner to add staff")
check(len(at.get("download_button")) == 0 and len(at.dataframe) == 0, "no downloads or data tables on the screen")

# ══════════════════════════════════════════════════════════════════════════════
print("2. ADDING A STAFF MEMBER")
at.button(key="stf_add_btn").click().run(); no_exc(at, "add form")
check("What a Manager can do to start with" in all_text(at) or "What a" in all_text(at), "the add form explains the starting permissions")
at.text_input(key="stf_add_name").set_value("Ngozi Okafor").run()
check("ngozi.okafor" in [ti.placeholder for ti in at.text_input if ti.key == "stf_add_username"], "the sign-in name is suggested from the name")
at.text_input(key="stf_add_phone").set_value("12345").run()
at.selectbox(key="stf_add_role").set_value("cashier").run()
at.button(key="stf_add_submit").click().run(); no_exc(at, "submit with a bad phone")
check(any("valid Nigerian phone" in e.value for e in at.error) and row("ngozi.okafor") is None, "a bad phone number is refused and nothing is created")
at.text_input(key="stf_add_phone").set_value("08012345678").run()
at.button(key="stf_add_submit").click().run(); no_exc(at, "add Ngozi")
r = row("ngozi.okafor")
check(r is not None and r["role"] == "cashier" and r["status"] == "active" and r["created_by"] == owner, "the staff member exists, linked to this business, created by the owner")
mid = r["id"]
temp = secret_password(at)
check(temp and auth.check_password(temp, r["password"]) and r["must_change_password"] is True, "a temporary password was shown once and is stored only as a hash")
check(temp.encode() not in bytes(r["password"]), "the stored value is not the password")
t = all_text(at)
check("Staff account created" in t and "Ngozi Okafor" in t and "Sign-in name: ngozi.okafor" in t, "the owner lands on the new person's page")
check("staff.invalid" not in t and r["email"] not in t and "@staff" not in t, "no email (placeholder or otherwise) is ever shown")
perms_now = {k for k in P.GRANTABLE_PERMISSIONS if any(c.key == f"stf_perm_{mid}_{k}" and c.value for c in at.checkbox)}
check(perms_now == set(P.ROLE_TEMPLATES["cashier"]), "the starting permissions are the cashier template, ticked on screen")
check(not any("Manage staff" in c.label or "Manage business settings" in c.label or "staff activity" in c.label for c in at.checkbox),
      "owner-only permissions are never offered as tickboxes")

# the box survives other clicks, then disappears when dismissed
at.text_input(key=f"stf_name_{mid}").set_value("Ngozi Okafor")
at.run()
check(secret_password(at) == temp, "the password box stays on screen until the owner dismisses it")
at.button(key="stf_hide_secret").click().run()
check(secret_password(at) is None and temp not in state_dump(at), "dismissing it removes the password from the screen and the session")

# duplicate username / typed password / weak password
at.button(key="stf_detail_back").click().run()
at.button(key="stf_add_btn").click().run()
at.text_input(key="stf_add_name").set_value("Tunde Bello").run()
at.text_input(key="stf_add_username").set_value("NGOZI.OKAFOR").run()
at.button(key="stf_add_submit").click().run()
check(any("already taken" in e.value for e in at.error), "a sign-in name that is already used is refused (case-insensitive)")
at.text_input(key="stf_add_username").set_value("tunde.bello").run()
at.radio(key="stf_add_pwmode").set_value("I will type one myself").run()
at.text_input(key="stf_add_pw").set_value("weak").run()
at.button(key="stf_add_submit").click().run()
check(any("8 characters" in e.value for e in at.error) and row("tunde.bello") is None, "a weak typed password is refused")
at.text_input(key="stf_add_pw").set_value("Typed!Pass1").run()
at.button(key="stf_add_submit").click().run(); no_exc(at, "add Tunde with a typed password")
check(row("tunde.bello") is not None and secret_password(at) == "Typed!Pass1", "an owner-typed temporary password works and is shown once")
mid2 = row("tunde.bello")["id"]

# leaving the page clears the box
at.session_state["biz_nav_radio"] = "Business Home"; at.run(); no_exc(at, "owner leaves the page")
check("Typed!Pass1" not in state_dump(at) and "_stf_secret" not in state_dump(at), "leaving the page clears any temporary password")
at.session_state["biz_nav_radio"] = "Staff Management"; at.run()
check(secret_password(at) is None, "coming back does not bring the password back")

# ...and switching to Personal Mode (through the real Workspace switch) clears it too
at.button(key="stf_add_btn").click().run()
at.text_input(key="stf_add_name").set_value("Quick Test").run()
at.text_input(key="stf_add_username").set_value("quick.test1").run()
at.button(key="stf_add_submit").click().run()
pw3 = secret_password(at)
check(pw3 and pw3 in state_dump(at), "a new temporary password is on screen (and so in the session) until the owner leaves")
workspace = [r_ for r_ in at.radio if r_.label == "Workspace"][0]
workspace.set_value(0).run(); no_exc(at, "owner switches to Personal Mode")
check(at.session_state["app_mode"] == "personal" and pw3 not in state_dump(at) and "_stf_secret" not in state_dump(at),
      "switching to Personal Mode clears the temporary password from the session")
workspace = [r_ for r_ in at.radio if r_.label == "Workspace"][0]
workspace.set_value(1).run()
at.session_state["biz_nav_radio"] = "Staff Management"; at.run()
check(secret_password(at) is None, "returning to Staff Management does not bring it back")

# ══════════════════════════════════════════════════════════════════════════════
print("3. THE LIST")
t = all_text(at)
check("Ngozi Okafor" in t and "Tunde Bello" in t and "Waiting to choose a password" in t and "Never signed in" in t, "the list shows names, status and last sign-in in plain words")
check(any(m.label == "People with access" and m.value == "3" for m in at.metric), "the summary counts the people with access")

# ══════════════════════════════════════════════════════════════════════════════
print("4. WHAT THE STAFF MEMBER SEES AFTER THE OWNER'S CHOICES")
ok, msg = staff.staff_change_own_password(row("ngozi.okafor")["uid"], temp, "N3w!Passw0rd"); assert ok, msg
suid = row("ngozi.okafor")["uid"]
check(staff_nav(staff_app(suid)) == ["Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit", "My Account"],
      "before: the cashier's menu")
at.button(key=f"stf_manage_{mid}").click().run(); no_exc(at, "open Ngozi")
at.checkbox(key=f"stf_perm_{mid}_record_sales").set_value(False).run()
at.checkbox(key=f"stf_perm_{mid}_view_customers").set_value(False).run()
t = all_text(at)
check("usually also needs: View customers" in t, "a gentle hint appears when a related permission is missing")
check("They will see these menu items:" in t and "Sales / Point of Sale" not in t.split("They will see these menu items:")[1].split("|")[0], "the preview shows the menu change before saving")
at.button(key=f"stf_perm_save_{mid}").click().run(); no_exc(at, "save permissions")
stored = {r_["permission"] for r_ in q("SELECT permission FROM business_member_permissions WHERE member_id=%s", (mid,))}
check("record_sales" not in stored and "view_customers" not in stored and "view_sales" in stored, "the saved permissions match the ticks")
check("Removed: Record sales" in all_text(at) and "View customers" in all_text(at), "the result is explained in plain words")
check(staff_nav(staff_app(suid)) == ["Products / Inventory", "Sales Returns", "Customers / Credit", "My Account"],
      "the staff member's menu changes on their very next click")
check(not any(c.key == f"stf_perm_{mid}_record_sales" and c.value for c in at.checkbox), "the screen now shows Record sales unticked")

# role change
at.selectbox(key=f"stf_role_{mid}").set_value("manager").run()
at.button(key=f"stf_role_btn_{mid}").click().run(); no_exc(at, "change role")
check(row("ngozi.okafor")["role"] == "manager" and {r_["permission"] for r_ in q("SELECT permission FROM business_member_permissions WHERE member_id=%s", (mid,))} == set(P.ROLE_TEMPLATES["manager"]),
      "changing the role applies the new role's starting permissions")
check(any(c.key == f"stf_perm_{mid}_adjust_stock" and c.value for c in at.checkbox), "the tickboxes refresh to match the new role")
at.selectbox(key=f"stf_role_{mid}").set_value("employee").run()
at.checkbox(key=f"stf_role_reset_{mid}").set_value(False).run()
at.button(key=f"stf_role_btn_{mid}").click().run()
check(row("ngozi.okafor")["role"] == "employee" and {r_["permission"] for r_ in q("SELECT permission FROM business_member_permissions WHERE member_id=%s", (mid,))} == set(P.ROLE_TEMPLATES["manager"]),
      "'keep their permissions' changes only the role name")
at.selectbox(key=f"stf_role_{mid}").set_value("cashier").run()
at.button(key=f"stf_role_btn_{mid}").click().run()

# details
at.text_input(key=f"stf_name_{mid}").set_value("Ngozi A. Okafor").run()
at.text_input(key=f"stf_phone_{mid}").set_value("999").run()
at.button(key=f"stf_save_details_{mid}").click().run()
check(any("valid Nigerian phone" in e.value for e in at.error) and row("ngozi.okafor")["full_name"] == "Ngozi Okafor", "a bad phone number is refused when editing details")
at.text_input(key=f"stf_phone_{mid}").set_value("07011112222").run()
at.button(key=f"stf_save_details_{mid}").click().run()
check(row("ngozi.okafor")["full_name"] == "Ngozi A. Okafor" and row("ngozi.okafor")["phone"] == "+2347011112222", "name and phone can be edited")

# treatment permissions only while the feature is on, and never lost
staff.set_staff_permissions(owner, bid, mid, ["view_sales", "view_treatments", "dispense_treatments"])
at = owner_app(_stf_view=mid); no_exc(at, "detail with Treatment Management on")
check(any(c.key == f"stf_perm_{mid}_view_treatments" and c.value for c in at.checkbox), "treatment permissions are offered while Treatment Management is on")
set_treatment_management(bid, owner, False)
at = owner_app(_stf_view=mid)
check(not any("treatment" in c.label.lower() for c in at.checkbox) and "Treatments" not in all_text(at).replace("Treatment Management", ""), "treatment permissions are hidden while it is off")
at.checkbox(key=f"stf_perm_{mid}_view_inventory").set_value(True).run()
at.button(key=f"stf_perm_save_{mid}").click().run(); no_exc(at, "save while treatment is off")
stored = {r_["permission"] for r_ in q("SELECT permission FROM business_member_permissions WHERE member_id=%s", (mid,))}
check({"view_treatments", "dispense_treatments"} <= stored and "view_inventory" in stored, "saving while it is off keeps the hidden treatment permissions")
set_treatment_management(bid, owner, True)

# ══════════════════════════════════════════════════════════════════════════════
print("5. SWITCHING OFF, ON, AND RESETTING")
staff.set_staff_permissions(owner, bid, mid, list(P.ROLE_TEMPLATES["cashier"]))
tok = auth.create_session_token(suid, type("C", (dict,), {"save": lambda self: None})())
at = owner_app(_stf_view=mid)
at.button(key=f"stf_off_{mid}").click().run()
check("Switch off access?" in all_text(at) and row("ngozi.okafor")["status"] == "active", "switching off asks first and nothing changes yet")
at.button(key=f"stf_no_off_{mid}").click().run()
check(row("ngozi.okafor")["status"] == "active" and "Switch off access?" not in all_text(at), "Cancel leaves everything as it was")
at.button(key=f"stf_off_{mid}").click().run()
at.button(key=f"stf_yes_off_{mid}").click().run(); no_exc(at, "switch off")
check(row("ngozi.okafor")["status"] == "inactive" and one("SELECT COUNT(*) AS n FROM session_tokens WHERE user_id=%s", (suid,))["n"] == 0,
      "switching off takes effect at once and signs them out everywhere")
check("Access switched off" in all_text(at) and "Their access is switched off." in all_text(at), "the screen shows the new state")
sa = staff_app(suid)
check("switched off" in all_text(sa) and staff_nav(sa) is None, "the staff member's open session is cut off on their next click")
at.button(key=f"stf_on_{mid}").click().run()
at.button(key=f"stf_yes_on_{mid}").click().run(); no_exc(at, "switch back on")
new_pw = secret_password(at)
check(new_pw and new_pw != temp and row("ngozi.okafor")["status"] == "active" and row("ngozi.okafor")["must_change_password"] is True,
      "switching back on issues a NEW temporary password and requires a change")
check(not auth.check_password("N3w!Passw0rd", row("ngozi.okafor")["password"]), "their previous password is not brought back")
at.button(key="stf_hide_secret").click().run()
ok, msg = staff.staff_change_own_password(suid, new_pw, "An0ther!Pass"); assert ok, msg
tok = auth.create_session_token(suid, type("C", (dict,), {"save": lambda self: None})())
at.button(key=f"stf_reset_{mid}").click().run()
at.button(key=f"stf_yes_reset_{mid}").click().run(); no_exc(at, "reset password")
reset_pw = secret_password(at)
check(reset_pw and not auth.check_password("An0ther!Pass", row("ngozi.okafor")["password"]) and auth.check_password(reset_pw, row("ngozi.okafor")["password"]),
      "reset replaces the password and shows the new temporary one")
check(one("SELECT COUNT(*) AS n FROM session_tokens WHERE user_id=%s", (suid,))["n"] == 0 and row("ngozi.okafor")["must_change_password"] is True,
      "reset signs them out everywhere and forces a change")

# ══════════════════════════════════════════════════════════════════════════════
print("6. ONLY THE LEGITIMATE OWNER CAN USE IT")
ok, msg = staff.staff_change_own_password(suid, reset_pw, "Fin4l!Passw0rd"); assert ok, msg
sa = staff_app(suid, page="Staff Management"); no_exc(sa, "staff tries the page by menu value")
check("Staff Management" not in (staff_nav(sa) or []) and "Add a staff member" not in all_text(sa), "staff never see Staff Management in their menu, even if they tamper with the menu value")

def direct(uid, **state):
    code = f"import sys\nsys.path.insert(0, {ROOT!r})\nfrom _pages.business_staff import render_business_staff\nrender_business_staff({uid})\n"
    a = AppTest.from_string(code, default_timeout=60)
    for k, v in state.items():
        a.session_state[k] = v
    return a.run()
a = direct(suid)
check("You do not have permission to access this feature." in all_text(a) and "Ngozi" not in all_text(a) and "Add a staff member" not in all_text(a),
      "a staff member who calls the page directly is refused")
a = direct(suid, active_business_id=bid)
check("Add a staff member" not in all_text(a), "...even with a business in the session")
mgr = staff.create_staff(owner, bid, "Big Manager", None, "manager", "big.manager1", temp_password="Str0ng!Pass", permissions=list(P.GRANTABLE_PERMISSIONS))[0]
staff.staff_change_own_password(mgr["user_id"], "Str0ng!Pass", "N3w!Passw0rd")
mgr_nav = staff_nav(staff_app(mgr["user_id"]))
check(mgr_nav is not None and "Staff Management" not in mgr_nav and len(mgr_nav) > 3,
      "a manager holding every grantable permission is never offered Staff Management in their menu")
a = direct(mgr["user_id"], active_business_id=bid, _stf_view="add")
check("Add a staff member" not in all_text(a) and "Full name" not in all_text(a), "a manager holding every grantable permission still cannot use it")
a = direct(owner2, active_business_id=bid)
check("Add a staff member" not in all_text(a) and "Ngozi" not in all_text(a), "another owner cannot open this business's staff by putting its id in their session")
at2 = owner_app(uid=owner2, business=bid2); no_exc(at2, "other owner's own screen")
check("Ngozi" not in all_text(at2) and "You have not added any staff yet" in all_text(at2), "another owner sees only their own (empty) staff list")
at2 = owner_app(uid=owner2, business=bid2, _stf_view=mid)
check("could not be found" in all_text(at2) and "Ngozi" not in all_text(at2), "another owner cannot open this business's staff member by id")
at3 = owner_app(uid=owner2, business=bid2, _stf_view=mid)
at3.button(key="stf_detail_back").click().run()
check(row("ngozi.okafor")["status"] == "active", "...and nothing about the staff member changed")

# ══════════════════════════════════════════════════════════════════════════════
print("7. EVERYTHING ELSE STILL WORKS")
for pg in ("Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit", "End-of-Day Summary", "Bad Debts", "Treatment Management"):
    a = owner_app(biz_nav_radio=pg)
    check(not a.exception, f"owner still opens {pg}")
a = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
a.session_state["user_id"] = owner; a.session_state["session_token"] = "tok-o"; a.session_state["app_mode"] = "personal"
a.run(); no_exc(a, "owner Personal Mode")

print("\nBATCH 5 UI TEST: " + ("PASSED" if not fails else f"{len(fails)} FAILED: {fails}"))
srv.cleanup()
sys.exit(0 if not fails else 1)
