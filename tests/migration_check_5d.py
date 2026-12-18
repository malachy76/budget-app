# Standalone upgrade check (not part of pytest — it needs TWO versions of the code).
# Usage:  python3 tests/migration_check_5d.py <old_phase_5c_repo_dir> <new_phase_5d_repo_dir>
#
# Builds a throw-away PostgreSQL using the OLD (Phase 5C) code, fills it with realistic
# data (two owners, an admin, three businesses, sales on cash and credit, a treatment,
# a payment, a write-off, a return/refund, a login session), then runs the NEW
# (Phase 5D) start-up migration over it THREE times and proves:
#   * every pre-existing row in every pre-existing table is byte-for-byte identical
#     (users only gains the two new columns, at their defaults)
#   * all existing users — owners and the admin — are plain 'user' accounts
#   * no owner was copied into the staff tables and the new tables start empty
#   * every existing owner still has full access to every business they own
#   * Phase 5C behaviour still works on the upgraded data (new sale, new return)
#   * the audit table really is append-only on the upgraded database
import sys, types, tempfile
from datetime import date
from decimal import Decimal as D
import pgserver

OLD, NEW = sys.argv[1], sys.argv[2]
srv = pgserver.get_server(tempfile.mkdtemp(prefix="br_mig5d_"))
srv.psql("ALTER DATABASE postgres SET timezone TO 'UTC';")
srv.psql("ALTER DATABASE postgres SET app.audit_strict TO 'on';")         # a fault in the activity-history triggers must fail loudly here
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
sys.modules["streamlit"] = st

# ── 1. OLD code builds the Phase 5C database ─────────────────────────────────
sys.path.insert(0, OLD)
import models, db, business, inventory, sales, customers, treatments, baddebt, returns
models.create_tables()
with db.get_db() as (c, cur):
    cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='users'")
    old_user_cols = {r["column_name"] for r in cur.fetchall()}
    assert "account_type" not in old_user_cols and "must_change_password" not in old_user_cols
    cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
    old_tables = {r["table_name"] for r in cur.fetchall()}
    assert "business_members" not in old_tables and "business_audit_log" not in old_tables

def mk_user(n, role="user"):
    with db.get_db() as (c, cur):
        cur.execute("INSERT INTO users (surname, other_names, email, username, password, email_verified, role) "
                    "VALUES (%s,'Test',%s,%s,%s,1,%s) RETURNING id", (f"Owner{n}", f"o{n}@x.test", f"owner{n}", b"hashed-pw-bytes", role))
        return cur.fetchone()["id"]

o1, o2, adm = mk_user(1), mk_user(2), mk_user(3, "admin")
with db.get_db() as (c, cur):
    cur.execute("INSERT INTO session_tokens (user_id, token) VALUES (%s,'tok-hash-1')", (o1,))
b_pharm, _ = business.create_business(o1, "Old Pharmacy", "Pharmacy")
b_mart, _ = business.create_business(o1, "Old Mart", "Mini Mart")          # same owner, second business
b_other, _ = business.create_business(o2, "Other Owner Shop", "Fashion / Clothing")
p, m = inventory.create_product(b_pharm, o1, o1, "Paracetamol", None, None, "piece", "600", "1000", "100", 0, None); assert p, m
cid = sales.get_or_create_customer(b_pharm, o1, "Ada Obi", "08012345678")
s_paid, m = sales.create_sale(b_pharm, o1, o1, [{"product_id": p, "quantity": 2}], cid, "2000", "Cash"); assert s_paid, m
s_credit, m = sales.create_sale(b_pharm, o1, o1, [{"product_id": p, "quantity": 3}], cid, "500", "Cash"); assert s_credit, m
ok, m = customers.record_payment(s_credit, b_pharm, o1, o1, "500", "Cash", None); assert ok, m
with db.get_db() as (c, cur):
    cur.execute("SELECT id FROM sale_items WHERE sale_id=%s", (s_paid,)); it1 = cur.fetchone()["id"]
rid, m = returns.create_sale_return(b_pharm, o1, o1, s_paid, [{"sale_item_id": it1, "quantity": 1, "condition": "saleable"}], "Wrong item", "Cash", None, "k-return-1"); assert rid, m
wid, m = baddebt.write_off_debt(baddebt.SOURCE_SALE, s_credit, b_pharm, o1, o1, "500", baddebt.WRITE_OFF_REASONS[0], "", "k-wo-1"); assert wid, m
tid, m = treatments.create_treatment(b_pharm, o1, o1, "Ada Obi", "08012345678", None, date.today(), 5, None,
    [{"product_id": p, "quantity_per_administration": 1, "administrations_per_day": 1, "duration_days": 10}], "500"); assert tid, m
iid = treatments.get_treatment_items(tid, b_pharm, o1)[0]["id"]
assert treatments.record_dispensing(iid, b_pharm, o1, o1, 2, None)[0]
assert treatments.record_treatment_payment(tid, b_pharm, o1, o1, "200", "Cash", None)[0]

# ── 2. snapshot every pre-existing table ─────────────────────────────────────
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
assert len(before["users"]) == 3 and len(before["sales"]) == 2 and len(before["sale_returns"]) == 1
print(f"old database built: {sum(len(v) for v in before.values())} rows across {len(before)} tables")

# ── 3. NEW code takes over the SAME database ─────────────────────────────────
for m_ in [m_ for m_, mod in list(sys.modules.items()) if getattr(mod, "__file__", None) and mod.__file__.startswith(OLD)]:
    del sys.modules[m_]
sys.path.remove(OLD); sys.path.insert(0, NEW)
import models, db, business, sales, returns, access, permissions
for i in range(3):                                                    # three app restarts
    models.create_tables.clear(); assert models.create_tables() is True
print("start-up migration ran 3 times without error: OK")

after = snapshot(old_tables)
assert set(after) == set(before)
for t in before:
    assert len(before[t]) == len(after[t]), (t, len(before[t]), len(after[t]))
    for b, a in zip(before[t], after[t]):
        if t == "users":
            assert a.pop("account_type") == "user" and a.pop("must_change_password") is False
        assert b == a, (t, b, a)
print(f"every existing row in all {len(before)} pre-existing tables is identical (users gained 2 columns at defaults): OK")

with db.get_db() as (c, cur):
    cur.execute("SELECT username, role, account_type, must_change_password FROM users ORDER BY id")
    rows = cur.fetchall()
    assert [(r["account_type"], r["must_change_password"]) for r in rows] == [("user", False)] * 3
    assert [r["role"] for r in rows] == ["user", "user", "admin"]          # the existing admin role is untouched
    for t in ("business_members", "business_member_permissions", "business_audit_log"):
        cur.execute(f"SELECT COUNT(*) n FROM {t}"); assert cur.fetchone()["n"] == 0, t
print("all existing users (owners + admin) are plain 'user' accounts; staff and audit tables start empty: OK")

# ── 4. existing owners keep full access ──────────────────────────────────────
for owner, bid, tm in ((o1, b_pharm, True), (o1, b_mart, False), (o2, b_other, False)):
    ctx = access.resolve_access(owner, bid)
    assert ctx is not None and ctx.is_owner and ctx.owner_user_id == owner
    assert ctx.permissions == permissions.owner_permissions(tm), (bid, tm)
    assert business.get_business(bid, owner) is not None
assert access.resolve_access(o2, b_pharm) is None and access.resolve_access(o1, b_other) is None
assert access.resolve_access(adm, b_pharm) is None                         # an app admin is NOT a business owner
assert {b["id"] for b in access.get_accessible_businesses(o1)} == {b_pharm, b_mart}
assert [b["id"] for b in access.get_accessible_businesses(o2)] == [b_other]
print("existing owners resolve as owner with every permission on exactly their own businesses; admin and strangers get none: OK")

# ── 5. Phase 5C behaviour on the upgraded data ───────────────────────────────
import inventory
sid, m = sales.create_sale(b_pharm, o1, o1, [{"product_id": p, "quantity": 1}], cid, "1000", "Cash"); assert sid, m
with db.get_db() as (c, cur):
    cur.execute("SELECT id FROM sale_items WHERE sale_id=%s", (sid,)); new_item = cur.fetchone()["id"]
rid2, m = returns.create_sale_return(b_pharm, o1, o1, sid, [{"sale_item_id": new_item, "quantity": 1, "condition": "saleable"}], "Changed mind", "Cash", None, None)
assert rid2, m
assert len(returns.get_returns(b_pharm, o1)) == 2
assert returns.get_return(b_pharm, o1, rid)["return"]["refund_amount"] == D("1000")      # the pre-upgrade return reads back
print("new sale and new return work on the upgraded database; the pre-upgrade return still reads back: OK")

# ── 5b. Batch 6: the activity history on the upgraded database ───────────────
with db.get_db() as (c, cur):
    cur.execute("SELECT action, actor_user_id, actor_role, reference FROM business_audit_log WHERE business_id=%s ORDER BY id", (b_pharm,))
    hist = cur.fetchall()
acts = [h["action"] for h in hist]
assert "sale.create" in acts and "return.create" in acts and "payment.receive" in acts, acts
assert all(h["actor_user_id"] == o1 and h["actor_role"] == "owner" for h in hist), hist
assert not any(h["reference"] in (f"Sale #{s_paid}", f"Sale #{s_credit}") for h in hist), "history was invented for pre-upgrade data"
print(f"activity history: {len(hist)} records, only for what happened AFTER the upgrade, all under the owner; none invented for old data: OK")

# ── 6. the audit table is append-only on the upgraded database ───────────────
import psycopg2
with db.get_db() as (c, cur):
    cur.execute("INSERT INTO business_audit_log (business_id, actor_user_id, actor_username, actor_role, action) "
                "VALUES (%s,%s,'owner1','owner','upgrade.check') RETURNING id", (b_pharm, o1))
    aid = cur.fetchone()["id"]
for sql, args in (("UPDATE business_audit_log SET action='x' WHERE id=%s", (aid,)),
                  ("DELETE FROM business_audit_log WHERE id=%s", (aid,)),
                  ("TRUNCATE business_audit_log", ())):
    try:
        with db.get_db() as (c, cur):
            cur.execute(sql, args)
        raise SystemExit("append-only trigger did not fire: " + sql)
    except psycopg2.Error as e:
        assert "append-only" in str(e)
print("audit log rejects UPDATE, DELETE and TRUNCATE: OK")

# ── 7. Batch 2: the account-type guards on the upgraded database ─────────────
def must_fail(sql, args, needle):
    try:
        with db.get_db() as (c, cur):
            cur.execute(sql, args)
    except psycopg2.Error as e:
        assert needle in str(e), str(e)
        return
    raise SystemExit("guard did not fire: " + sql)

must_fail("UPDATE users SET account_type='staff' WHERE id=%s", (o1,), "owner cannot be changed into a staff")
must_fail("INSERT INTO business_members (business_id, user_id, role, full_name) VALUES (%s,%s,'manager','Boss')",
          (b_pharm, o1), "Only a staff account")
import staff
res, msg = staff.create_staff(o1, b_pharm, "Ngozi Okafor", "08012345678", "cashier", "ngozi.upgrade", temp_password="Str0ng!Pass")
assert res, msg
must_fail("UPDATE businesses SET owner_user_id=%s WHERE id=%s", (res["user_id"], b_pharm), "staff account cannot own")
bad, m = business.create_business(res["user_id"], "Sneaky Shop", "Mini Mart")
assert bad is None and "staff account cannot own" in m
try:
    staff.create_staff(o2, b_pharm, "X Y", None, "cashier", "intruder.one")      # another owner, wrong business
    raise SystemExit("another owner managed this business's staff")
except access.NotAMember:
    pass
assert access.resolve_access(o1, b_pharm).is_owner and access.resolve_access(o1, b_pharm).can("manage_staff")
assert access.resolve_access(res["user_id"], b_pharm) is None                       # still on the temporary password
print("owners cannot become staff, staff cannot own businesses, only the owner can add staff: OK")
import audit
with db.get_db() as (c, cur):
    cur.execute("SELECT action, actor_user_id, actor_role FROM business_audit_log WHERE action='staff.create' AND business_id=%s", (b_pharm,))
    r = cur.fetchone()
assert r and r["actor_user_id"] == o1 and r["actor_role"] == "owner"
assert audit.get_activity(b_pharm, o1)["total"] >= 4
try:
    audit.get_activity(b_pharm, o2)
    raise SystemExit("another owner read this business's history")
except access.AccessDenied:
    pass
print("adding staff is recorded; only the owner can read the history: OK")
print("MIGRATION CHECK (5D) PASSED")
srv.cleanup()
