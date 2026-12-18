# Standalone UI test for Phase 5D Batch 6 — the activity history (REAL Streamlit AppTest + throw-away
# PostgreSQL in strict audit mode). Actions are performed THROUGH THE REAL PAGES by staff and the owner,
# then the owner's Activity History is checked for the right person against each action.
# Usage:  cd <repo> && python3 tests/ui_smoke_5d_batch6.py     (needs: pip install streamlit extra-streamlit-components)
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/tests")
import pgserver
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_ui5d6_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
srv.psql("ALTER DATABASE postgres SET app.audit_strict TO 'on';")
wd = tempfile.mkdtemp(prefix="br_ui5d6_wd_"); os.makedirs(wd + "/.streamlit")
open(wd + "/.streamlit/secrets.toml", "w").write('SUPABASE_DB_URL = "%s"\n' % srv.get_uri())
os.chdir(wd)
from streamlit.testing.v1 import AppTest
import models; models.create_tables()
from helpers import q, one, make_user
from business import create_business
import inventory, sales, staff, permissions as P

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
def no_exc(at, label):
    check(not at.exception, f"{label}: no exception" + ("" if not at.exception else f" -> {[e.value for e in at.exception]}"))

PW, PW2 = "Str0ng!Pass", "N3w!Passw0rd"
owner = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner,))
bid, _ = create_business(owner, "Grace Pharmacy", "Pharmacy")
pid, m = inventory.create_product(bid, owner, owner, "Paracetamol", None, None, "piece", "637.25", "1000", "100", 5, None); assert pid, m
paid_sale, m = sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 2}], None, "2000", "Cash",
                                 customer_name="Ada Obi", customer_phone="08012345678"); assert paid_sale, m
owner2 = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner2,))
bid2, _ = create_business(owner2, "Other Shop", "Mini Mart")
sales_pid2, _m = inventory.create_product(bid2, owner2, owner2, "OTHERSECRETITEM", None, None, "piece", "1", "2", "5", 1, None)
sales.create_sale(bid2, owner2, owner2, [{"product_id": sales_pid2, "quantity": 1}], None, "2", "Cash")

n = [0]
def mkstaff(role, grants=None, name="Staff Member"):
    n[0] += 1
    res, msg = staff.create_staff(owner, bid, f"{name}", "08011112222", role, f"ui6.staff{n[0]}", temp_password=PW, permissions=grants)
    assert res, msg
    assert staff.staff_change_own_password(res["user_id"], PW, PW2)[0]
    return res["user_id"], res["member_id"]
cashier, cashier_m = mkstaff("cashier", name="Cora Cashier")
manager, manager_m = mkstaff("manager", name="Mary Manager")
big, _ = mkstaff("manager", list(P.GRANTABLE_PERMISSIONS), name="Big Boss")

def staff_app(uid, page=None, **state):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid; at.session_state["session_token"] = f"tok-{uid}"
    if page:
        at.session_state["staff_nav_radio"] = page
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()
def owner_app(page="Activity History", uid=None, business=None, **state):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid or owner; at.session_state["session_token"] = f"tok-{uid or owner}"
    at.session_state["active_business_id"] = business or bid
    at.session_state["app_mode"] = "business"; at.session_state["biz_nav_radio"] = page
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()
def staff_nav(at):
    try:
        return list(at.sidebar.radio(key="staff_nav_radio").options)
    except Exception:
        return None
def audit_rows(action=None):
    rows = q("SELECT * FROM business_audit_log WHERE business_id=%s ORDER BY id", (bid,))
    return [dict(r) for r in rows if action is None or r["action"] == action]

# ══════════════════════════════════════════════════════════════════════════════
print("1. ACTIONS DONE THROUGH THE REAL PAGES")
at = staff_app(cashier, "Sales / Point of Sale"); no_exc(at, "cashier POS")
at.number_input(key="sale_qty_input").set_value(2)
at.button(key="add_to_cart_btn").click().run()
at.number_input(key="sale_amount_paid").set_value(2000.0)
at.button(key="record_sale_btn").click().run(); no_exc(at, "cashier records a sale")
cs = [r for r in audit_rows("sale.create") if r["actor_user_id"] == cashier]
check(len(cs) == 1 and cs[0]["actor_role"] == "cashier" and cs[0]["actor_name"] == "Cora Cashier", "the cashier's sale is recorded under the cashier")
check(not [r for r in audit_rows() if r["actor_user_id"] == owner and r["action"] == "sale.create" and r["id"] == cs[0]["id"]], "...and not under the owner")

at = staff_app(manager, "Sales Returns"); no_exc(at, "manager returns")
at.number_input(key="ret_sale_no").set_value(paid_sale)
at.button(key="ret_find_btn").click().run()
item = one("SELECT id FROM sale_items WHERE sale_id=%s", (paid_sale,))["id"]
at.number_input(key=f"ret_qty_{paid_sale}_{item}").set_value(1.0).run()
at.text_input(key=f"ret_reason_{paid_sale}").set_value("Wrong strength").run()
at.button(key="ret_confirm_btn").click().run(); no_exc(at, "manager confirms a return")
rr = audit_rows("return.create")
check(len(rr) == 1 and rr[0]["actor_user_id"] == manager and rr[0]["actor_role"] == "manager", "the manager's return is recorded under the manager")

at = staff_app(manager, "Products / Inventory", _inv_detail_product_id=pid); no_exc(at, "manager stock page")
at.radio(key="adj_direction").set_value("Remove stock")
at.selectbox(key="adj_reason").set_value(at.selectbox(key="adj_reason").options[0])
at.number_input(key="adj_qty").set_value(1.0)
at.button(key="adj_confirm_btn").click().run(); no_exc(at, "manager adjusts stock")
ad = audit_rows("stock.adjust")
check(len(ad) == 1 and ad[0]["actor_user_id"] == manager, "the manager's stock adjustment is recorded under the manager")

# the owner adds and manages staff through the real Staff Management page
at = owner_app("Staff Management"); no_exc(at, "owner Staff Management")
at.button(key="stf_add_btn").click().run()
at.text_input(key="stf_add_name").set_value("Ngozi Okafor").run()
at.selectbox(key="stf_add_role").set_value("cashier").run()
at.button(key="stf_add_submit").click().run(); no_exc(at, "owner adds staff")
nid = one("SELECT id FROM business_members WHERE full_name='Ngozi Okafor'")["id"]
at.checkbox(key=f"stf_perm_{nid}_view_profit").set_value(True).run()
at.button(key=f"stf_perm_save_{nid}").click().run(); no_exc(at, "owner saves permissions")
at.button(key=f"stf_off_{nid}").click().run()
at.button(key=f"stf_yes_off_{nid}").click().run(); no_exc(at, "owner switches off")
sa = [r["action"] for r in audit_rows() if r["entity_type"] == "staff" and r["entity_id"] == nid]
check(sa == ["staff.create", "staff.permissions_change", "staff.deactivate"], "the owner's staff changes are recorded in order")
check(all(r["actor_user_id"] == owner and r["actor_role"] == "owner" for r in audit_rows() if r["entity_type"] == "staff" and r["entity_id"] == nid), "...under the owner")

# ══════════════════════════════════════════════════════════════════════════════
print("2. WHAT THE OWNER SEES")
at = owner_app(); no_exc(at, "owner opens Activity History")
t = all_text(at)
check("Activity History" in list(at.sidebar.radio(key="biz_nav_radio").options), "the owner's menu has Activity History")
check("Cora Cashier recorded a sale" in t, "the cashier is named for the sale")
check("Mary Manager processed a return" in t and "Mary Manager adjusted stock" in t, "the manager is named for the return and the stock change")
check("You added a staff member: Ngozi Okafor" in t and "You changed what a staff member can do: Ngozi Okafor" in t and "Added: See business profit" in t,
      "the owner's own staff changes are shown as 'You', with the person affected and what changed")
check("You switched off a staff member's access: Ngozi Okafor" in t, "switching off access is shown")
check("You recorded a sale" in t, "the owner's own earlier sale is shown as 'You'")
check("Showing" in t and "Sale #" in t and "Cashier" in t, "each entry shows what, who, when and the reference")

at.selectbox(key="act_person").set_value([o for o in at.selectbox(key="act_person").options if o.startswith("Cora Cashier")][0]).run()
t = all_text(at)
check("Cora Cashier recorded a sale" in t and "Mary Manager processed" not in t and "Mary Manager adjusted" not in t and not any(x in t for x in ("You recorded", "You added", "You changed", "You switched")),
      "filtering by person shows only that person's entries")
at.selectbox(key="act_person").set_value("Everyone").run()
at.selectbox(key="act_group").set_value("Returns & refunds").run()
t = all_text(at)
check("processed a return" in t and "recorded a sale" not in t and "adjusted stock" not in t, "filtering by type shows only that type")
at.selectbox(key="act_group").set_value("Everything").run()
at.selectbox(key="act_when").set_value("Today").run(); no_exc(at, "today filter")
check("Cora Cashier recorded a sale" in all_text(at), "the 'Today' period includes today's activity")

# many rows -> pagination
for i in range(30):
    sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 1}], None, "1000", "Cash")
at = owner_app(); no_exc(at, "long history")
check("Showing 25 of" in all_text(at) and any(b.key == "act_more" for b in at.button), "a long history is shown 25 at a time")
at.button(key="act_more").click().run(); no_exc(at, "show more")
check("Showing 50 of" in all_text(at), "'Show more' reveals the next 25")

# ══════════════════════════════════════════════════════════════════════════════
print("3. ONLY THE LEGITIMATE OWNER")
for who, label in ((cashier, "a cashier"), (manager, "a manager"), (big, "a manager holding every grantable permission")):
    a = staff_app(who, "Activity History"); no_exc(a, f"{label} tries by menu value")
    check("Activity History" not in (staff_nav(a) or []) and "Cora Cashier recorded" not in all_text(a), f"{label} is never offered the history, even by tampering with the menu value")
def direct(uid, **state):
    code = f"import sys\nsys.path.insert(0, {ROOT!r})\nfrom _pages.business_activity import render_business_activity\nrender_business_activity({uid})\n"
    a = AppTest.from_string(code, default_timeout=60)
    for k, v in state.items():
        a.session_state[k] = v
    return a.run()
a = direct(big, active_business_id=bid); no_exc(a, "direct call by the all-permission manager")
check("You do not have permission to access this feature." in all_text(a) and "recorded a sale" not in all_text(a), "calling the page directly is refused")
a = direct(owner2, active_business_id=bid)
check("recorded a sale" not in all_text(a) and "Cora Cashier" not in all_text(a), "another owner cannot read this business's history by putting its id in their session")
a = owner_app(uid=owner2, business=bid2); no_exc(a, "other owner's own history")
t2 = all_text(a)
check("Cora Cashier" not in t2 and "Mary Manager" not in t2 and "recorded a sale" in t2, "another owner sees only their own history")
a = owner_app(uid=owner2, business=bid)
check("Cora Cashier" not in all_text(a), "an owner whose session names someone else's business gets nothing")

# ══════════════════════════════════════════════════════════════════════════════
print("4. PRIVACY AND NO WAY TO CHANGE IT")
at = owner_app(); at.selectbox(key="act_when").set_value("All time").run()
t = all_text(at).lower()
import re
for token in (PW.lower(), PW2.lower(), "temporary password", "staff.invalid", "08012345678", "08011112222", "wrong strength", "ada obi", "$2b$"):
    check(token not in t, f"the history never shows '{token}'")
check(re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", t) is None, "the history never shows an email address")
check(len(at.get("download_button")) == 0 and len(at.dataframe) == 0 and len(at.get("data_editor")) == 0, "no downloads, tables or editors")
labels = [b.label for b in at.button]
check(not any(w in " ".join(labels).lower() for w in ("delete", "edit", "remove", "clear", "export", "download")), "there is no edit, delete, clear or export control")
rows_before = one("SELECT COUNT(*) AS n FROM business_audit_log")["n"]
check(rows_before > 50, "the history table holds the records")

# ══════════════════════════════════════════════════════════════════════════════
print("5. EVERYTHING ELSE STILL WORKS")
for pg in ("Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit",
           "End-of-Day Summary", "Bad Debts", "Treatment Management", "Staff Management"):
    a = owner_app(pg)
    check(not a.exception, f"owner still opens {pg}")
a = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
a.session_state["user_id"] = owner; a.session_state["session_token"] = "tok-o"; a.session_state["app_mode"] = "personal"
a.run(); no_exc(a, "owner Personal Mode")

print("\nBATCH 6 UI TEST: " + ("PASSED" if not fails else f"{len(fails)} FAILED: {fails}"))
srv.cleanup()
sys.exit(0 if not fails else 1)
