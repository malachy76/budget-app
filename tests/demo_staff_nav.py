# Try the Phase 5D staff navigation by hand — on a THROW-AWAY local database. Nothing live is touched.
#
#   pip install pgserver streamlit extra-streamlit-components   (once)
#   python3 tests/demo_staff_nav.py             builds the demo data and opens the app in your browser
#   python3 tests/demo_staff_nav.py --seed-only builds the data, prints the logins and stops (used to self-check)
#
# Sign in with any login printed below. The temporary-password screen is already done for them.
# Stop with Ctrl+C. The database is deleted when you stop.
import os, subprocess, sys, tempfile
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import pgserver

srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_demo_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
wd = tempfile.mkdtemp(prefix="br_demo_wd_")
os.makedirs(wd + "/.streamlit")
open(wd + "/.streamlit/secrets.toml", "w").write('SUPABASE_DB_URL = "%s"\n' % srv.get_uri())
os.chdir(wd)

# a tiny stand-in for streamlit's cache decorator, only for this seeding step (the real app uses the real one)
import types
_st = types.ModuleType("streamlit")
def _cache_resource(*a, **k):
    def deco(fn):
        c = {}
        def w(*x, **y):
            if "v" not in c:
                c["v"] = fn(*x, **y)
            return c["v"]
        w.clear = lambda: c.clear()
        return w
    return deco(a[0]) if a and callable(a[0]) else deco
_st.cache_resource = _cache_resource
_st.secrets = {"SUPABASE_DB_URL": srv.get_uri()}
_st.session_state = {}
sys.modules["streamlit"] = _st

import models; models.create_tables()
import auth, staff, inventory, sales, treatments
from db import get_db
from business import create_business

OWNER_PW, STAFF_PW = "Owner!Pass1", "Staff!Pass1"
with get_db() as (c, cur):
    cur.execute("INSERT INTO users (surname, other_names, email, username, password, email_verified, role) "
                "VALUES ('Demo','Owner','demo.owner@example.test','demo_owner',%s,1,'user') RETURNING id",
                (auth.hash_password(OWNER_PW),))
    owner = cur.fetchone()["id"]
bid, _ = create_business(owner, "Demo Pharmacy", "Pharmacy")
pid, m = inventory.create_product(bid, owner, owner, "Paracetamol 500mg", None, None, "piece", "637.25", "1000", "100", 5, None)
sid, m = sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 3}], None, "400", "Cash",
                           customer_name="Ada Obi", customer_phone="08012345678")
sales.create_sale(bid, owner, owner, [{"product_id": pid, "quantity": 2}], None, "2000", "Cash")
treatments.create_treatment(bid, owner, owner, "Patient Zero", "08099999999", None, date.today(), 5, None,
    [{"product_id": pid, "quantity_per_administration": 1, "administrations_per_day": 1, "duration_days": 5}], "300")

logins = [("demo_owner", OWNER_PW, "OWNER — full menu, Personal + Business Mode")]
def add(username, name, role, grants, what):
    res, msg = staff.create_staff(owner, bid, name, "08011112222", role, username, temp_password=STAFF_PW, permissions=grants)
    assert res, msg
    with get_db() as (c, cur):                      # skip the temporary-password screen for the demo
        cur.execute("UPDATE users SET must_change_password=FALSE WHERE id=%s", (res["user_id"],))
    logins.append((username, STAFF_PW, what))
add("demo.cashier", "Cora Cashier", "cashier", None, "CASHIER template — sales, customers, payments; no cost/profit")
add("demo.manager", "Mary Manager", "manager", None, "MANAGER template — operations + reports; no profit, no cost")
add("demo.reports", "Rita Reports", "employee", ["view_daily_reports"], "EMPLOYEE — only the End-of-Day Summary, no profit/debts")
add("demo.names", "Nancy Names", "employee", ["view_customers"], "EMPLOYEE — customer names only, no balances")
add("demo.bad", "Bola Viewer", "employee", ["view_bad_debts"], "EMPLOYEE — Bad Debts view only (cannot write off)")
add("demo.none", "Eve Empty", "employee", [], "EMPLOYEE — nothing assigned")

print("\nDemo logins (username / password)\n" + "-" * 78)
for u, p, what in logins:
    print(f"  {u:14s} {p:12s} {what}")
print("-" * 78)
print("As demo_owner: switch to Business Mode and open \"Staff Management\" to add staff, tick what each can do,")
print("switch access off/on and reset passwords. Then sign in as a staff login (use another browser window) to see the effect.")
print("Open \"Activity History\" to see who did what (sales, payments, returns, stock changes, staff changes).")

if "--seed-only" in sys.argv:
    srv.cleanup()
    print("\n(seed-only: done)")
    sys.exit(0)

print("\nOpening the app… (Ctrl+C to stop)\n")
sys.modules.pop("streamlit", None)                  # the app subprocess uses the real streamlit
try:
    subprocess.run([sys.executable, "-m", "streamlit", "run", os.path.join(ROOT, "app.py")])
finally:
    srv.cleanup()
