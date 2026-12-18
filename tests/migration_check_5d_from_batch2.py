# Standalone upgrade rehearsal: a database in the state the Batch 2 deployment leaves it in (staff tables,
# staff accounts, account-type guards, an empty append-only audit table) is taken over by the FINAL code.
# Usage:  python3 tests/migration_check_5d_from_batch2.py <older_batch_checkout_dir> <final_repo_dir>
#   <older_batch_checkout_dir> can be a Batch 2 or Batch 3 checkout: both create exactly the same database schema.
#
# Proves, on a populated database:
#   * the final start-up migration runs three times without error;
#   * every existing row in every existing table — including staff members, their permissions and the
#     audit table — is identical afterwards;
#   * existing owners and staff keep exactly the access they had (state, permissions, deactivated stays deactivated);
#   * from then on new actions are recorded (staff action under the staff member) and only the owner can read them;
#   * nothing is invented for things that happened before the upgrade.
import sys, types, tempfile
from datetime import date
from decimal import Decimal as D
import pgserver

OLD, NEW = sys.argv[1], sys.argv[2]
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_mig_b2_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
srv.psql("ALTER DATABASE postgres SET app.audit_strict TO 'on';")
st = types.ModuleType("streamlit")
def cache_resource(*a, **k):
    def deco(fn):
        c = {}
        def w(*x, **y):
            if "v" not in c: c["v"] = fn(*x, **y)
            return c["v"]
        w.clear = lambda: c.clear(); return w
    return deco(a[0]) if a and callable(a[0]) else deco
st.cache_resource = cache_resource; st.secrets = {"SUPABASE_DB_URL": srv.get_uri()}
st.session_state = types.SimpleNamespace()
for name in ("warning", "error", "info", "success"):
    setattr(st, name, lambda *a, **k: None)
sys.modules["streamlit"] = st

# ── 1. the older code builds a populated database ────────────────────────────
sys.path.insert(0, OLD)
import models, db, business, inventory, sales, customers, baddebt, treatments, returns, staff, guard, access
models.create_tables()
with db.get_db() as (c, cur):
    cur.execute("SELECT tgname FROM pg_trigger WHERE tgname LIKE 'trg_audit_%%' AND tgname NOT LIKE '%%log%%'")
    assert cur.fetchall() == [], "the older checkout already has activity triggers; use a Batch 2/3 checkout"
    cur.execute("SELECT to_regclass('business_members') AS t")
    assert cur.fetchone()["t"] is not None, "the older checkout has no staff tables"

def mk_user(n):
    with db.get_db() as (c, cur):
        cur.execute("INSERT INTO users (surname, other_names, email, username, password, email_verified, role) "
                    "VALUES (%s,'Test',%s,%s,%s,1,'user') RETURNING id", (f"Owner{n}", f"o{n}@x.test", f"owner{n}", b"hashed"))
        return cur.fetchone()["id"]
o1, o2 = mk_user(1), mk_user(2)
bid, _ = business.create_business(o1, "Live Pharmacy", "Pharmacy")
bid2, _ = business.create_business(o2, "Other Shop", "Mini Mart")
pid, m = inventory.create_product(bid, o1, o1, "Paracetamol", None, None, "piece", "600", "1000", "100", 5, None); assert pid, m
s_credit, m = sales.create_sale(bid, o1, o1, [{"product_id": pid, "quantity": 3}], None, "500", "Cash", customer_name="Ada Obi", customer_phone="08012345678"); assert s_credit, m
with db.get_db() as (c, cur):
    cur.execute("SELECT id FROM sale_items WHERE sale_id=%s", (s_credit,)); item = cur.fetchone()["id"]
rid, m = returns.create_sale_return(bid, o1, o1, s_credit, [{"sale_item_id": item, "quantity": 1, "condition": "saleable"}], "Wrong item", "Cash", None, "k-r1"); assert rid, m
a_res, m = staff.create_staff(o1, bid, "Cora Cashier", "08011112222", "cashier", "cora.cashier", temp_password="Str0ng!Pass"); assert a_res, m
b_res, m = staff.create_staff(o1, bid, "Mary Manager", None, "manager", "mary.manager", temp_password="Str0ng!Pass"); assert b_res, m
assert staff.staff_change_own_password(a_res["user_id"], "Str0ng!Pass", "N3w!Passw0rd")[0]
assert staff.staff_change_own_password(b_res["user_id"], "Str0ng!Pass", "N3w!Passw0rd")[0]
assert staff.deactivate_staff(o1, bid, b_res["member_id"])[0]                      # a deactivated member
guard.set_acting(a_res["user_id"])                                                  # a sale made by staff BEFORE the upgrade
s_staff, m = sales.create_sale(bid, o1, a_res["user_id"], [{"product_id": pid, "quantity": 1}], None, "1000", "Cash"); assert s_staff, m
guard.clear_acting()
with db.get_db() as (c, cur):                                                       # an audit row that already exists (Batch 2 era)
    cur.execute("INSERT INTO business_audit_log (business_id, actor_user_id, actor_username, actor_role, action, reference) "
                "VALUES (%s,%s,'owner1','owner','legacy.event','Legacy #1')", (bid, o1))
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
    old_tables = {r["table_name"] for r in cur.fetchall()}
assert {"business_members", "business_member_permissions", "business_audit_log"} <= old_tables

def norm(v):
    return bytes(v) if isinstance(v, memoryview) else v
def snapshot(tables):
    out = {}
    with db.get_db() as (c, cur):
        for t in sorted(tables):
            cur.execute(f"SELECT * FROM {t} ORDER BY id")
            out[t] = [{k: norm(v) for k, v in dict(r).items()} for r in cur.fetchall()]
    return out
before = snapshot(old_tables)
print(f"older database built: {sum(len(v) for v in before.values())} rows in {len(before)} tables "
      f"(incl. {len(before['business_members'])} staff members, {len(before['business_member_permissions'])} permission rows)")

# ── 2. the FINAL code takes over the same database ───────────────────────────
for m_ in [m_ for m_, mod in list(sys.modules.items()) if getattr(mod, "__file__", None) and mod.__file__.startswith(OLD)]:
    del sys.modules[m_]
sys.path.remove(OLD); sys.path.insert(0, NEW)
import models, db, business, inventory, sales, customers, staff, guard, access, audit, permissions
for i in range(3):
    models.create_tables.clear(); assert models.create_tables() is True
print("final start-up migration ran 3 times without error: OK")
after = snapshot(old_tables)
assert set(after) == set(before)
for t in before:
    assert before[t] == after[t], f"{t} changed during the upgrade"
print(f"every existing row in all {len(before)} existing tables is identical (staff, permissions and audit included): OK")

with db.get_db() as (c, cur):
    cur.execute("SELECT tgname FROM pg_trigger WHERE tgname LIKE 'trg_audit_%%' ORDER BY 1")
    trig = [r["tgname"] for r in cur.fetchall()]
assert len([t for t in trig if t != "trg_audit_%"]) >= 16
print(f"{len(trig)} audit-related triggers are now installed; none of the existing rows were touched: OK")

# ── 3. access is exactly what it was ─────────────────────────────────────────
a, b = a_res["user_id"], b_res["user_id"]
sa = staff.get_staff_session_state(a)
assert sa["state"] == "active" and sa["permissions"] == permissions.ROLE_TEMPLATES["cashier"] and sa["business_id"] == bid
assert staff.get_staff_session_state(b)["state"] == "deactivated"
assert access.resolve_access(a, bid).role == "cashier" and access.resolve_access(b, bid) is None
assert access.resolve_access(o1, bid).is_owner and access.resolve_access(o2, bid) is None and access.resolve_access(a, bid2) is None
print("owners keep full access; the active cashier is still active with the same permissions; the deactivated manager stays deactivated: OK")

# ── 4. new actions are recorded from now on ──────────────────────────────────
with db.get_db() as (c, cur):
    cur.execute("SELECT COUNT(*) AS n FROM business_audit_log WHERE business_id=%s", (bid,)); n0 = cur.fetchone()["n"]
assert n0 == 1, n0                                                                  # only the legacy row: nothing invented
guard.set_acting(a)
sid, m = sales.create_sale(bid, o1, a, [{"product_id": pid, "quantity": 1}], None, "1000", "Cash"); assert sid, m
guard.clear_acting()
sid2, m = sales.create_sale(bid, o1, o1, [{"product_id": pid, "quantity": 1}], None, "1000", "Cash"); assert sid2, m
rows = audit.get_activity(bid, o1, limit=50)["rows"]
by_ref = {(r["action"], r["reference"]): r for r in rows}
assert by_ref[("sale.create", f"Sale #{sid}")]["actor_user_id"] == a and by_ref[("sale.create", f"Sale #{sid}")]["actor_role"] == "cashier"
assert by_ref[("sale.create", f"Sale #{sid2}")]["actor_user_id"] == o1 and by_ref[("sale.create", f"Sale #{sid2}")]["actor_role"] == "owner"
assert ("legacy.event", "Legacy #1") in by_ref
assert not any(ref in (f"Sale #{s_credit}", f"Sale #{s_staff}") for (_a, ref) in by_ref), "history was invented for pre-upgrade sales"
try:
    audit.get_activity(bid, o2); raise SystemExit("another owner read this history")
except access.AccessDenied:
    pass
guard.set_acting(a)
try:
    audit.get_activity(bid, o1); raise SystemExit("staff read the history")
except access.MissingPermission:
    pass
guard.clear_acting()
print("a cashier's new sale is recorded under the cashier, the owner's under the owner, the legacy row is kept, "
      "nothing is invented for older sales, and only the owner can read it: OK")
print("MIGRATION CHECK (Batch 2 -> final) PASSED")
srv.cleanup()
