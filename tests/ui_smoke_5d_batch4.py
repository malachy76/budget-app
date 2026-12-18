# Standalone UI test for Phase 5D Batch 4 (REAL Streamlit AppTest + throw-away PostgreSQL).
# Runs the REAL app.py as the owner and as staff with different permissions.
# Usage:  cd <repo> && python3 tests/ui_smoke_5d_batch4.py     (needs: pip install streamlit extra-streamlit-components)
import json, os, sys, tempfile
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/tests")
import pgserver
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_ui5d4_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
wd = tempfile.mkdtemp(prefix="br_ui5d4_wd_"); os.makedirs(wd + "/.streamlit")
open(wd + "/.streamlit/secrets.toml", "w").write('SUPABASE_DB_URL = "%s"\n' % srv.get_uri())
os.chdir(wd)
from streamlit.testing.v1 import AppTest
import models; models.create_tables()
from helpers import q, one, make_user
from business import create_business, set_treatment_management
import inventory, sales, customers, staff, returns, baddebt, treatments, permissions as P

PW, PW2 = "Str0ng!Pass", "N3w!Passw0rd"
COST, PRICE = "637.25", "1000"            # distinctive numbers so any leak is easy to spot
fails = []

def check(cond, label):
    if cond:
        print("  ok:", label)
    else:
        print("  FAIL:", label); fails.append(label)

# ── fixtures: two owners, two businesses, one product + customer + sales each, staff of every kind ──
owner = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner,))
bid, _ = create_business(owner, "Grace Pharmacy", "Pharmacy")
pid, m = inventory.create_product(bid, owner, owner, "Paracetamol", None, None, "piece", COST, PRICE, "100", 5, None); assert pid, m
credit_sale, m = sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 3}], None, "400", "Cash",
                                   customer_name="Ada Obi", customer_phone="08012345678"); assert credit_sale, m
paid_sale, m = sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 2}], None, "2000", "Cash"); assert paid_sale, m
cust = one("SELECT id FROM customers WHERE business_id=%s", (bid,))["id"]
tid, m = treatments.create_treatment(bid, owner, owner, "Patient Zero", "08099999999", None, __import__("datetime").date.today(), 5, None,
    [{"product_id": pid, "quantity_per_administration": 1, "administrations_per_day": 1, "duration_days": 5}], "300"); assert tid, m

owner2 = make_user(); q("UPDATE users SET email_verified=1 WHERE id=%s", (owner2,))
bid2, _ = create_business(owner2, "Other Shop", "Mini Mart")
inventory.create_product(bid2, owner2, owner2, "OTHERSHOPSECRET", None, None, "piece", "11.11", "22.22", "9", 1, None)

n = [0]
def mkstaff(role, grants=None, name="Staff Member"):
    n[0] += 1
    res, msg = staff.create_staff(owner, bid, f"{name} {n[0]}", "08011112222", role, f"ui4.staff{n[0]}", temp_password=PW, permissions=grants)
    assert res, msg
    assert staff.staff_change_own_password(res["user_id"], PW, PW2)[0]
    return res["user_id"], res["member_id"]

cashier, cashier_m = mkstaff("cashier", name="Cora Cashier")
manager, manager_m = mkstaff("manager", name="Mary Manager")
employee_none, _ = mkstaff("employee", name="Eve Empty")
bad_viewer, _ = mkstaff("employee", ["view_bad_debts"], name="Bola Viewer")
names_only, _ = mkstaff("employee", ["view_customers"], name="Nancy Names")
debts_only, _ = mkstaff("employee", ["view_customers", "view_customer_debts"], name="Dayo Debts")
report_basic, _ = mkstaff("employee", ["view_daily_reports"], name="Rita Report")
report_full, _ = mkstaff("employee", ["view_daily_reports", "view_profit", "view_customer_debts", "view_financial_summaries"], name="Rex Reports")
stock_basic, _ = mkstaff("employee", ["view_inventory"], name="Sam Stock")
stock_full, _ = mkstaff("employee", ["view_inventory", "view_cost_prices", "adjust_stock", "delete_products", "set_product_cost", "add_products"], name="Sid Stockfull")

def app_for(uid, **state):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["user_id"] = uid
    at.session_state["session_token"] = f"tok-{uid}"
    for k, v in state.items():
        at.session_state[k] = v
    return at

def run(uid, page=None, **state):
    if page:
        state["staff_nav_radio"] = page
    return app_for(uid, **state).run()

COLLECTIONS = ("markdown", "caption", "title", "header", "subheader", "text", "code", "error", "warning", "info",
               "success", "metric", "button", "radio", "selectbox", "text_input", "number_input", "checkbox",
               "tabs", "expander", "dataframe", "table", "json", "multiselect", "toggle")
def all_text(at):
    parts = []
    for coll in COLLECTIONS:
        try:
            items = getattr(at, coll)
        except Exception:
            continue
        for el in items:
            for attr in ("value", "label", "help", "options", "body", "delta", "placeholder"):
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

def nav_options(at):
    try:
        return list(at.sidebar.radio(key="staff_nav_radio").options)
    except Exception:
        return None

def owner_nav(at):
    try:
        return list(at.sidebar.radio(key="biz_nav_radio").options)
    except Exception:
        return None

# ══════════════════════════════════════════════════════════════════════════════
print("A. NAVIGATION")
at = run(owner, active_business_id=bid, app_mode="business"); no_exc(at, "owner business mode")
check(any(r.label == "Workspace" for r in at.radio), "owner still has the Personal/Business switch")
check(owner_nav(at) == ["Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns",
                        "Customers / Credit", "End-of-Day Summary", "Bad Debts", "Treatment Management", "Staff Management", "Activity History"],
      "owner sees the complete existing business navigation (plus the owner-only Staff Management and Activity History)")
check(nav_options(run(cashier)) == ["Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit", "My Account"],
      "cashier sees only the pages their permissions open (Returns is view-only)")
mgr_opts = nav_options(run(manager))
check(mgr_opts == ["Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit",
                   "End-of-Day Summary", "Treatment Management", "My Account"], "manager sees operational pages, reports, treatments; no Bad Debts")
check(nav_options(run(bad_viewer)) == ["Bad Debts", "My Account"], "an employee sees only what the owner assigned")
at = run(employee_none); no_exc(at, "employee with nothing")
check(nav_options(at) == ["My Account"] and "has not given you any access" in all_text(at), "an employee with nothing sees only My Account")
check(not any(r.label == "Workspace" for r in at.radio) and "Personal" not in all_text(at), "no staff sees Personal Mode or the Workspace switch")

uid, mid = mkstaff("employee", ["record_sales"], name="Flip Flop")
check(nav_options(run(uid)) == ["Sales / Point of Sale", "My Account"], "before: only Sales")
staff.set_staff_permissions(owner, bid, mid, ["view_inventory", "view_bad_debts"])
check(nav_options(run(uid)) == ["Products / Inventory", "Bad Debts", "My Account"], "after the owner changes permissions: the next run shows the new menu")
set_treatment_management(bid, owner, False)
check("Treatment Management" not in (nav_options(run(manager)) or []), "Treatment Management off: manager no longer sees the page")
at = run(owner, active_business_id=bid, app_mode="business")
check("Treatment Management" not in (owner_nav(at) or []), "Treatment Management off: owner menu hides it too (unchanged behaviour)")
set_treatment_management(bid, owner, True)
check("Treatment Management" in (nav_options(run(manager)) or []), "Treatment Management back on: page returns")

# ══════════════════════════════════════════════════════════════════════════════
print("B. DIRECT ACCESS")
at = run(cashier, page="Bad Debts"); no_exc(at, "tampered nav value")
check("Products / Inventory" in all_text(at) and "Written Off" not in all_text(at), "a menu choice the person may not use is ignored")
at = run(cashier, page="Products / Inventory", active_business_id=bid2); no_exc(at, "tampered business id")
t = all_text(at)
check("Paracetamol" in t and "OTHERSHOPSECRET" not in t, "a staff member's business comes from the database, not from session_state")

def direct(uid, fn_name, module, **state):
    code = f'''
import sys
sys.path.insert(0, {ROOT!r})
import streamlit as st
from {module} import {fn_name}
{fn_name}({uid})
'''
    at = AppTest.from_string(code, default_timeout=60)
    for k, v in state.items():
        at.session_state[k] = v
    return at.run()

at = direct(cashier, "render_business_baddebt", "_pages.business_baddebt")
no_exc(at, "bad-debts page called directly by a cashier")
check("You do not have permission to access this feature." in all_text(at) and "Written Off" not in all_text(at),
      "a restricted page called directly shows the permission message and nothing else")
at = direct(cashier, "render_business_daily_report", "_pages.business_daily_report")
check("You do not have permission to access this feature." in all_text(at), "end-of-day page called directly by a cashier is refused")
at = direct(cashier, "render_business_inventory", "_pages.business_inventory", active_business_id=bid2)
check("Paracetamol" in all_text(at) and "OTHERSHOPSECRET" not in all_text(at), "a directly called page still uses the person's own business")
at = direct(owner, "render_business_baddebt", "_pages.business_baddebt", active_business_id=bid); no_exc(at, "owner calls bad debts directly")
check("Total Written Off" in all_text(at), "the owner can open the same page directly")
at = direct(owner, "render_business_baddebt", "_pages.business_baddebt", active_business_id=bid2)
check("Total Written Off" not in all_text(at), "an owner cannot open another owner's business by session value")

dead, dead_m = mkstaff("cashier", name="Dan Dead")
staff.deactivate_staff(owner, bid, dead_m)
at = run(dead); no_exc(at, "deactivated staff")
check("switched off" in all_text(at) and "Staff Navigate" not in all_text(at), "deactivated staff see only 'access switched off'")
at = direct(dead, "render_business_inventory", "_pages.business_inventory")
check("Paracetamol" not in all_text(at), "a deactivated staff member's direct page call shows nothing")

# ══════════════════════════════════════════════════════════════════════════════
print("C. SENSITIVE INFORMATION")
at = run(cashier, page="Products / Inventory"); no_exc(at, "cashier inventory")
t = all_text(at)
check("Paracetamol" in t and "Selling:" in t, "cashier sees products and selling prices")
check("Cost:" not in t and "637" not in t and "Estimated inventory cost" not in t, "cashier sees no cost price anywhere")
check("Add Product" not in t and not any(b.label == "Adjust Stock" for b in at.button), "cashier sees no add-product or adjust-stock controls")
check(any(b.label == "View History" for b in at.button), "...but can still view history")
check("637" not in state_dump(at), "no cost figure in the cashier's session state")
check(len(at.get("download_button")) == 0 and len(at.dataframe) == 0, "no downloads or data tables on the page")
at = run(cashier, page="Products / Inventory", _inv_detail_product_id=pid); no_exc(at, "cashier product detail")
t = all_text(at)
check("Cost per unit" not in t and "637" not in t, "product detail hides the cost for a cashier")
check([tb.label for tb in at.tabs] == ["History"], "product detail shows only the History tab to a cashier")

at = run(stock_basic, page="Products / Inventory", _inv_detail_product_id=pid)
check([tb.label for tb in at.tabs] == ["History"] and "637" not in all_text(at), "view-only stock staff: History tab only, no cost")
at = run(stock_full, page="Products / Inventory"); no_exc(at, "stock manager inventory")
t = all_text(at)
check("Cost:" in t and "637.25" in t and "Add Product" in t and any(b.label == "Adjust Stock" for b in at.button),
      "staff with cost, add and adjust permissions see them")
at = run(stock_full, page="Products / Inventory", _inv_detail_product_id=pid)
check([tb.label for tb in at.tabs] == ["Adjust Stock", "History", "Delete Product", "Set Cost"] and "637.25" in all_text(at),
      "staff with every stock permission see all four tabs and the cost")
at = run(manager, page="Products / Inventory"); t = all_text(at)
check("Add Product" in t and "Not shown to you" in t and "Cost:" not in t and "637" not in t,
      "a manager can add products but the cost is hidden and left for the owner")
at = run(manager, page="Products / Inventory", _inv_detail_product_id=pid)
check([tb.label for tb in at.tabs] == ["Adjust Stock", "History"], "a manager's product detail has Adjust Stock and History only")

at = run(report_basic, page="End-of-Day Summary"); no_exc(at, "basic report")
t = all_text(at)
check("Actual Money Collected" in t, "report viewer sees money collected")
check("Realised Gross Profit" not in t and "Gross margin" not in t and "Cost of goods" not in t, "report hides profit without view_profit")
check("2,600" not in t and "Total Still Owed" not in t and "Customer debt figures are not available to you." in t, "report hides customer debts without view_customer_debts")
check("Check my records" not in t, "report hides the records check without view_financial_summaries")
check("2,600" not in state_dump(at) and "362" not in state_dump(at), "no debt or profit figure in session state")
at = run(report_full, page="End-of-Day Summary"); no_exc(at, "full report")
t = all_text(at)
check("Realised Gross Profit" in t and "Total Still Owed" in t and "Check my records" in t and "2,600.00" in t, "report shows profit, debts and records check when permitted")

at = run(names_only, page="Customers / Credit"); no_exc(at, "names only")
t = all_text(at)
check("Ada Obi" in t and "can see customer names" in t, "names-only staff see customers")
check("Owes" not in t and "Outstanding" not in t and "2,600" not in t, "names-only staff see no balances")
at = run(names_only, page="Customers / Credit", _credit_detail_customer_id=cust); t = all_text(at)
check("Ada Obi" in t and "not what they owe" in t and "Record a payment" not in t and "2,600" not in t, "customer detail hides sales, balances and payment controls")
at = run(debts_only, page="Customers / Credit"); t = all_text(at)
check("Total Outstanding Debt" in t and "2,600.00" in t, "staff with debt permission see balances")
at = run(debts_only, page="Customers / Credit", _credit_detail_customer_id=cust); t = all_text(at)
check("Sale #" in t and "Outstanding" in t and not any(b.label == "Record a payment" for b in at.button),
      "...but no 'Record a payment' button without receive_debt_payments")
at = run(cashier, page="Customers / Credit", _credit_detail_customer_id=cust)
check(any(b.label == "Record a payment" for b in at.button), "a cashier (receive_debt_payments) does get the payment button")
check(not any("Reverse this payment" in b.label for b in at.button), "...but no reverse button")

at = run(bad_viewer, page="Bad Debts", _bd_wo_target=("sale", credit_sale)); no_exc(at, "bad-debt viewer")
t = all_text(at)
check("Total Written Off" in t and not any("Write off" in b.label for b in at.button), "bad-debt viewer cannot write off")
check("Review write-off" not in t and "_bd_wo_target" not in state_dump(at), "a tampered write-off target is discarded")

at = run(cashier, page="Sales Returns"); no_exc(at, "cashier returns")
check("cannot process a return" in all_text(at) and not any(b.key == "ret_find_btn" for b in at.button), "a cashier sees returns read-only, no return controls")
at = run(manager, page="Sales Returns")
check(any(b.key == "ret_find_btn" for b in at.button), "a manager does get the return controls")

at = run(manager, page="End-of-Day Summary"); t = all_text(at)
check("Realised Gross Profit" not in t and "362" not in t and "Check my records" not in t, "manager: no profit and no records check in the report (not granted)")
check("Total Still Owed" in t and "2,600.00" in t, "manager: customer debts shown in the report (the manager template includes view_customer_debts)")
at = run(manager, page="Business Home"); no_exc(at, "manager home"); t = all_text(at)
check("637" not in t and "Estimated inventory cost" not in t and "Total owed" in t, "manager dashboard: debts yes (granted), inventory cost no")
at = run(cashier, page="Business Home")
check(nav_options(at)[0] == "Products / Inventory", "a cashier without view_dashboard never lands on Business Home")

for who, label in ((cashier, "cashier"), (manager, "manager"), (names_only, "names-only")):
    for pg in (nav_options(run(who)) or []):
        if pg == "My Account":
            continue
        a = run(who, page=pg)
        if a.exception or len(a.get("download_button")) or len(a.dataframe):
            check(False, f"{label} page {pg}: exception/download/data table")
check(True, "no staff page throws, offers a download, or renders a data table")

# ══════════════════════════════════════════════════════════════════════════════
print("D. ACTIONS AND ATTRIBUTION")
import access, guard
from decimal import Decimal as Dec
def last(table, where="business_id=%s", args=None):
    return one(f"SELECT * FROM {table} WHERE {where} ORDER BY id DESC LIMIT 1", args or (bid,))

# D1 — a cashier rings up a sale through the real POS page
before = one("SELECT COUNT(*) AS c FROM sales WHERE business_id=%s", (bid,))["c"]
at = run(cashier, page="Sales / Point of Sale"); no_exc(at, "cashier POS")
at.number_input(key="sale_qty_input").set_value(2)
at.button(key="add_to_cart_btn").click().run()
at.number_input(key="sale_amount_paid").set_value(2000.0)
at.button(key="record_sale_btn").click().run(); no_exc(at, "cashier records a sale")
sl = last("sales")
check(one("SELECT COUNT(*) AS c FROM sales WHERE business_id=%s", (bid,))["c"] == before + 1, "the cashier's sale was recorded")
check(sl["created_by"] == cashier and sl["created_by"] != owner, "the sale is attributed to the CASHIER, not the owner")
check(last("payments")["created_by"] == cashier, "the payment taken with the sale is attributed to the cashier")
check(last("inventory_movements", "business_id=%s AND movement_type='sale'")["created_by"] == cashier, "the stock movement is attributed to the cashier")

# D2 — the cashier receives a customer debt payment
at = run(cashier, page="Customers / Credit", _credit_detail_customer_id=cust); no_exc(at, "cashier customer detail")
at.button(key=f"toggle_pay_{credit_sale}").click().run()
at.number_input(key=f"pay_amount_{credit_sale}").set_value(600.0)
at.button(key=f"confirm_pay_{credit_sale}").click().run(); no_exc(at, "cashier receives a payment")
pay = one("SELECT * FROM payments WHERE sale_id=%s ORDER BY id DESC LIMIT 1", (credit_sale,))
check(pay["amount"] == Dec("600") and pay["created_by"] == cashier, "the debt payment is attributed to the cashier")

# D3 — a manager processes a return
at = run(manager, page="Sales Returns"); no_exc(at, "manager returns")
at.number_input(key="ret_sale_no").set_value(paid_sale)
at.button(key="ret_find_btn").click().run(); no_exc(at, "manager finds the sale")
item = one("SELECT id FROM sale_items WHERE sale_id=%s", (paid_sale,))["id"]
at.number_input(key=f"ret_qty_{paid_sale}_{item}").set_value(1.0).run()          # the review appears once a quantity is entered
at.text_input(key=f"ret_reason_{paid_sale}").set_value("Wrong strength").run()
at.button(key="ret_confirm_btn").click().run(); no_exc(at, "manager confirms the return")
rt = last("sale_returns")
check(rt and rt["sale_id"] == paid_sale and rt["created_by"] == manager, "the return is attributed to the manager")

# D4 — a manager adjusts stock
at = run(manager, page="Products / Inventory", _inv_detail_product_id=pid); no_exc(at, "manager adjust page")
at.radio(key="adj_direction").set_value("Remove stock")
at.selectbox(key="adj_reason").set_value(at.selectbox(key="adj_reason").options[0])
at.number_input(key="adj_qty").set_value(1.0)
at.button(key="adj_confirm_btn").click().run(); no_exc(at, "manager adjusts stock")
mv = one("SELECT * FROM inventory_movements WHERE business_id=%s AND movement_type NOT IN ('sale','sale_return','return_damaged','opening','dispensing') ORDER BY id DESC LIMIT 1", (bid,))
check(mv and mv["created_by"] == manager, "the stock adjustment is attributed to the manager")

# D5 — the owner removes a permission in the middle of a click
flip, flip_m = mkstaff("employee", ["record_sales", "view_inventory"], name="Mid Click")
sales_before = one("SELECT COUNT(*) AS c FROM sales WHERE business_id=%s", (bid,))["c"]
at = run(flip, page="Sales / Point of Sale")
at.number_input(key="sale_qty_input").set_value(1)
at.button(key="add_to_cart_btn").click().run()
at.number_input(key="sale_amount_paid").set_value(1000.0)
staff.set_staff_permissions(owner, bid, flip_m, ["view_inventory"])           # the owner takes record_sales away
at.button(key="record_sale_btn").click().run(); no_exc(at, "permission removed mid-click")
check(one("SELECT COUNT(*) AS c FROM sales WHERE business_id=%s", (bid,))["c"] == sales_before, "no sale is recorded after the permission was removed")
check("Sales / Point of Sale" not in (nav_options(at) or []), "the menu already reflects the change")

# D6 — the service guard still refuses even if a person got past the screen
guard.set_acting(cashier)
for label, fn in (
    ("delete a product", lambda: inventory.delete_product(pid, bid, owner)),
    ("adjust stock", lambda: inventory.adjust_stock(pid, bid, owner, cashier, "remove", 1, "Damaged", None, None)),
    ("process a return", lambda: returns.create_sale_return(bid, owner, cashier, paid_sale, [], "x", "Cash", None, None)),
    ("write off a debt", lambda: baddebt.write_off_debt(baddebt.SOURCE_SALE, credit_sale, bid, owner, cashier, "1", baddebt.WRITE_OFF_REASONS[0], "", None)),
):
    try:
        fn(); check(False, f"service guard: cashier could {label}")
    except access.MissingPermission:
        check(True, f"service guard still refuses a cashier who tries to {label}")
guard.clear_acting()

# D7 — a refusal inside a page is a friendly message, not a crash
code = f'''
import sys
sys.path.insert(0, {ROOT!r})
import streamlit as st
import guard, inventory
from page_access import friendly_denials
@friendly_denials
def page(uid):
    guard.set_acting(uid)
    inventory.delete_product({pid}, {bid}, {owner})
page({cashier})
st.write("the page carried on")
'''
at = AppTest.from_string(code, default_timeout=60).run()
no_exc(at, "refusal inside a page")
check(any("You do not have permission to access this feature." in w.value for w in at.warning) and "the page carried on" in all_text(at),
      "a refused action shows 'You do not have permission...' and the page continues")

# ══════════════════════════════════════════════════════════════════════════════
print("E. OWNER EXPERIENCE AND EXISTING FEATURES")
owner_pages = ["Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit",
               "End-of-Day Summary", "Bad Debts", "Treatment Management", "Staff Management", "Activity History"]
texts_by_page = {}
for pg in owner_pages:
    at = app_for(owner, active_business_id=bid, app_mode="business", biz_nav_radio=pg).run()
    no_exc(at, f"owner opens {pg}")
    texts_by_page[pg] = all_text(at)
check("Cost:" in texts_by_page["Products / Inventory"] and "637.25" in texts_by_page["Products / Inventory"] and "Add Product" in texts_by_page["Products / Inventory"],
      "owner inventory still shows costs and Add Product")
check("Realised Gross Profit" in texts_by_page["End-of-Day Summary"] and "Check my records" in texts_by_page["End-of-Day Summary"],
      "owner report still shows profit and the records check")
check("Total Outstanding Debt" in texts_by_page["Customers / Credit"], "owner customers page still shows debts")
check("Total Written Off" in texts_by_page["Bad Debts"], "owner bad-debts page unchanged")
check("Patient Zero" in texts_by_page["Treatment Management"], "owner sees treatment records when Treatment Management is enabled")
at = app_for(owner, active_business_id=bid, app_mode="business", biz_nav_radio="Sales / Point of Sale").run()
check(any(b.key == "add_to_cart_btn" for b in at.button), "owner POS still has its controls")
at = app_for(owner, active_business_id=bid, app_mode="business", biz_nav_radio="Sales Returns").run()
check(any(b.key == "ret_find_btn" for b in at.button), "owner can still process returns")
at = app_for(owner, active_business_id=bid, app_mode="business", biz_nav_radio="Products / Inventory", _inv_detail_product_id=pid).run()
check([tb.label for tb in at.tabs] == ["Adjust Stock", "History", "Delete Product", "Set Cost"], "owner product detail keeps all four tabs")
at = app_for(owner, active_business_id=bid, app_mode="personal").run(); no_exc(at, "owner Personal Mode")
check(any(r.label == "Workspace" for r in at.radio), "owner Personal Mode still starts")
set_treatment_management(bid, owner, False)
at = direct(owner, "render_business_treatments", "_pages.business_treatments", active_business_id=bid); no_exc(at, "owner treatments page, feature off")
check("Patient Zero" not in all_text(at), "treatment pages stay unavailable when Treatment Management is off")
set_treatment_management(bid, owner, True)

print("\nBATCH 4 UI TEST: " + ("PASSED" if not fails else f"{len(fails)} FAILED: {fails}"))
srv.cleanup()
sys.exit(0 if not fails else 1)
