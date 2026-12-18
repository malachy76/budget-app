# schema_5d.py — Phase 5D (Staff Accounts & Role-Based Permissions) database changes, as plain SQL.
#
# Pure data (no streamlit, no database access) so models.py, the tests and the
# migration-file generator can all import it.
#
# ADDITIVE and REPEATABLE only:
#   * two NEW columns on users (ADD COLUMN IF NOT EXISTS, with a constant default,
#     so every existing user — every existing business owner — becomes
#     account_type = 'user', must_change_password = FALSE and nothing else changes)
#   * three NEW tables (CREATE TABLE IF NOT EXISTS)
#   * CREATE [UNIQUE] INDEX IF NOT EXISTS
#   * one CHECK constraint on users, added NOT VALID and only if absent (enforced for
#     new writes only; no existing row is scanned or changed)
#   * NEW functions + triggers: audit log append-only, account-type guards, activity-history capture
# No existing table, column, constraint or row is dropped, renamed, rewritten or reset.
# Nothing is back-filled: business OWNERS are never copied into the staff tables.
# An owner is, and stays, whoever businesses.owner_user_id says it is.
#
# users.account_type          'user' (everyone today, incl. all owners) or 'staff'
# users.must_change_password  forced password change on a staff member's next login
#
# business_members            one row per STAFF member: which business, role, status.
#                             UNIQUE(user_id): a staff login belongs to exactly ONE
#                             business. (A person who works for two owners gets two
#                             logins — this keeps "which business?" unambiguous.)
#                             'owner' is deliberately NOT an allowed role here.
# business_member_permissions the explicit permissions granted to that member. A role is
#                             only a starting template that is COPIED into these rows,
#                             so editing a template later never silently changes access.
#                             The composite foreign key guarantees a permission row can
#                             never point at a member of a different business.
# business_audit_log          who did what, when. Append-only: a trigger rejects every
#                             UPDATE, DELETE and TRUNCATE. It deliberately has NO foreign
#                             keys, so the history survives even if a business or user
#                             row is ever removed, and it stores a username / name
#                             snapshot of the actor. Never store passwords, PINs or
#                             secrets in it.
#
# Activity history (added in Batch 6; one NEW function + 16 NEW AFTER-triggers, additive): every sale,
#   payment (and reversal), return/refund, stock adjustment, product cost change, product create/delete/
#   archive, customer create / phone change, bad-debt write-off / reversal / recovery, treatment create /
#   status / dispensing / payment, and the Treatment Management switch writes one business_audit_log row,
#   in the same transaction as the action. The row names WHO did it: the row's own "created by", else the
#   staff member bound to the transaction (app.actor_user_id), else the owner. Details are an allow-list of
#   ids and amounts: never a password, a phone number, an email, a note or free text.
#   If the log itself ever fails, the action still succeeds and a WARNING is written to the database log;
#   a database with app.audit_strict = 'on' (the test database) raises instead.
#
# Account-type guards (added in Batch 2; three NEW functions + three NEW triggers, additive):
#   a staff account can never own a business; only a staff account can be a business member and
#   never someone who already owns a business; a staff account's type can never change, and an
#   account that already owns a business can never be turned into a staff account.

STAFF_ROLES = ("manager", "cashier", "employee")      # 'owner' is never a membership row
ACCOUNT_TYPES = ("user", "staff")
MEMBER_STATUSES = ("active", "inactive")

_ROLE_LIST = ", ".join(f"'{r}'" for r in STAFF_ROLES)
_STATUS_LIST = ", ".join(f"'{s}'" for s in MEMBER_STATUSES)
_ACCOUNT_LIST = ", ".join(f"'{a}'" for a in ACCOUNT_TYPES)

# (constraint name, table, boolean expression) — added NOT VALID, only if absent.
CHECKS = (
    ("chk_users_account_type", "users", f"account_type IN ({_ACCOUNT_LIST})"),
)


def _add_check_sql(name, table, expr):
    return (
        "DO $$ BEGIN\n"
        f"  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}' "
        f"AND conrelid = '{table}'::regclass) THEN\n"
        f"    ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr}) NOT VALID;\n"
        "  END IF;\n"
        "END $$"
    )


_APPEND_ONLY_FUNCTION = """CREATE OR REPLACE FUNCTION business_audit_log_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'business_audit_log is append-only: % is not allowed', TG_OP
    USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql"""


def _add_trigger_sql(name, table, event_clause, level, function="business_audit_log_append_only", timing="BEFORE"):
    return (
        "DO $$ BEGIN\n"
        f"  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = '{name}' "
        f"AND tgrelid = '{table}'::regclass) THEN\n"
        f"    CREATE TRIGGER {name} {timing} {event_clause} ON {table} "
        f"FOR EACH {level} EXECUTE FUNCTION {function}();\n"
        "  END IF;\n"
        "END $$"
    )


# ── Account-type guards (Batch 2) ────────────────────────────────────────────
# Hard database guarantees behind the application checks:
#   * a STAFF account can never own a business (so a staff member can never become an owner);
#   * only a STAFF account can be a business member, and never someone who already owns a business
#     (so an existing owner can never be turned into staff);
#   * a staff account can never be changed back into an ordinary account, and an account that
#     already owns a business can never be changed into a staff account.
_GUARD_BUSINESS_OWNER_FUNCTION = """CREATE OR REPLACE FUNCTION guard_business_owner_not_staff() RETURNS trigger AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM users WHERE id = NEW.owner_user_id AND account_type = 'staff') THEN
    RAISE EXCEPTION 'A staff account cannot own a business.'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql"""

_GUARD_MEMBER_FUNCTION = """CREATE OR REPLACE FUNCTION guard_member_is_staff_not_owner() RETURNS trigger AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM users WHERE id = NEW.user_id AND account_type = 'staff') THEN
    RAISE EXCEPTION 'Only a staff account can be a business member.'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  IF EXISTS (SELECT 1 FROM businesses WHERE owner_user_id = NEW.user_id) THEN
    RAISE EXCEPTION 'A business owner cannot be a staff member.'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql"""

_GUARD_ACCOUNT_TYPE_FUNCTION = """CREATE OR REPLACE FUNCTION guard_account_type_change() RETURNS trigger AS $$
BEGIN
  IF NEW.account_type IS DISTINCT FROM OLD.account_type THEN
    IF OLD.account_type = 'staff' THEN
      RAISE EXCEPTION 'A staff account cannot be changed into another account type.'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    IF NEW.account_type = 'staff' AND EXISTS (SELECT 1 FROM businesses WHERE owner_user_id = OLD.id) THEN
      RAISE EXCEPTION 'A business owner cannot be changed into a staff account.'
        USING ERRCODE = 'integrity_constraint_violation';
    END IF;
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql"""


_AUDIT_CAPTURE_FUNCTION = """CREATE OR REPLACE FUNCTION business_audit_capture() RETURNS trigger AS $$
DECLARE
  r jsonb; o jsonb;
  v_action text; v_type text; v_id bigint; v_ref text; v_detail jsonb := '{}'::jsonb;
  v_biz integer; v_by integer; v_actor integer;
  v_uname text; v_name text; v_role text; v_mid integer; v_mname text;
BEGIN
  BEGIN
    IF TG_OP = 'DELETE' THEN
      r := to_jsonb(OLD);
    ELSE
      r := to_jsonb(NEW);
      IF TG_OP = 'UPDATE' THEN o := to_jsonb(OLD); END IF;
    END IF;
    IF TG_TABLE_NAME = 'businesses' THEN
      v_biz := (r->>'id')::integer;
    ELSE
      v_biz := (r->>'business_id')::integer;
    END IF;
    v_by := NULLIF(r->>'created_by', '')::integer;
    v_id := NULLIF(r->>'id', '')::bigint;

    IF TG_TABLE_NAME = 'sales' THEN
      v_action := 'sale.create'; v_type := 'sale'; v_ref := 'Sale #' || v_id::text;
      v_detail := jsonb_build_object('total_amount', r->'total_amount', 'amount_paid', r->'amount_paid');
    ELSIF TG_TABLE_NAME = 'payments' THEN
      v_type := 'payment'; v_ref := 'Sale #' || (r->>'sale_id');
      IF r->>'reverses_payment_id' IS NOT NULL THEN v_action := 'payment.reverse'; ELSE v_action := 'payment.receive'; END IF;
      v_detail := jsonb_build_object('amount', r->'amount', 'method', r->'payment_method',
                                     'sale_id', r->'sale_id', 'reverses_payment_id', r->'reverses_payment_id');
    ELSIF TG_TABLE_NAME = 'sale_returns' THEN
      v_action := 'return.create'; v_type := 'return';
      v_ref := 'Return #' || v_id::text || ' (Sale #' || (r->>'sale_id') || ')';
      v_detail := jsonb_build_object('sale_id', r->'sale_id', 'return_value', r->'return_value',
                                     'refund_amount', r->'refund_amount', 'debt_reduction', r->'debt_reduction',
                                     'refund_method', r->'refund_method');
    ELSIF TG_TABLE_NAME = 'inventory_movements' THEN
      v_type := 'product'; v_id := (r->>'product_id')::bigint; v_ref := 'Product #' || (r->>'product_id');
      IF r->>'movement_type' IN ('purchase', 'adjustment_in', 'adjustment_out', 'damaged', 'expired') THEN
        v_action := 'stock.adjust';
        v_detail := jsonb_build_object('movement_type', r->'movement_type', 'quantity', r->'quantity',
                                       'quantity_before', r->'quantity_before', 'quantity_after', r->'quantity_after',
                                       'unit_cost', r->'unit_cost');
      ELSIF r->>'movement_type' = 'cost_set' THEN
        v_action := 'product.cost_set';
        v_detail := jsonb_build_object('unit_cost', r->'unit_cost');
      ELSE
        RETURN NULL;
      END IF;
    ELSIF TG_TABLE_NAME = 'products' THEN
      v_type := 'product'; v_ref := 'Product #' || v_id::text;
      IF TG_OP = 'INSERT' THEN
        v_action := 'product.create';
      ELSIF TG_OP = 'DELETE' THEN
        v_action := 'product.delete';
      ELSE
        IF (o->>'is_active') IS NOT DISTINCT FROM (r->>'is_active') THEN RETURN NULL; END IF;
        IF COALESCE((r->>'is_active')::integer, 1) = 0 THEN v_action := 'product.archive'; ELSE v_action := 'product.restore'; END IF;
      END IF;
      v_detail := jsonb_build_object('name', r->'name');
    ELSIF TG_TABLE_NAME = 'customers' THEN
      v_type := 'customer'; v_ref := 'Customer #' || v_id::text;
      IF TG_OP = 'INSERT' THEN
        v_action := 'customer.create';
      ELSE
        IF (o->>'phone') IS NOT DISTINCT FROM (r->>'phone') THEN RETURN NULL; END IF;
        v_action := 'customer.phone_change';
        v_detail := jsonb_build_object('had_phone', COALESCE(btrim(o->>'phone'), '') <> '');
      END IF;
    ELSIF TG_TABLE_NAME = 'debt_write_offs' THEN
      v_action := 'debt.write_off'; v_type := 'debt_write_off';
      v_ref := CASE WHEN r->>'source_type' = 'sale' THEN 'Sale #' || (r->>'sale_id') ELSE 'Treatment #' || (r->>'treatment_id') END;
      v_detail := jsonb_build_object('amount', r->'amount', 'source_type', r->'source_type', 'reason_category', r->'reason_category');
    ELSIF TG_TABLE_NAME = 'debt_write_off_reversals' THEN
      v_action := 'debt.write_off_reverse'; v_type := 'debt_write_off'; v_id := (r->>'write_off_id')::bigint;
      v_ref := 'Write-off #' || (r->>'write_off_id');
      v_detail := jsonb_build_object('write_off_id', r->'write_off_id');
    ELSIF TG_TABLE_NAME = 'debt_recoveries' THEN
      v_action := 'debt.recovery'; v_type := 'debt_recovery';
      v_ref := CASE WHEN r->>'source_type' = 'sale' THEN 'Sale #' || (r->>'sale_id') ELSE 'Treatment #' || (r->>'treatment_id') END;
      v_detail := jsonb_build_object('amount', r->'amount', 'method', r->'payment_method', 'source_type', r->'source_type');
    ELSIF TG_TABLE_NAME = 'treatments' THEN
      v_type := 'treatment'; v_ref := 'Treatment #' || v_id::text;
      IF TG_OP = 'INSERT' THEN
        v_action := 'treatment.create'; v_detail := jsonb_build_object('status', r->'status');
      ELSE
        IF (o->>'status') IS NOT DISTINCT FROM (r->>'status') THEN RETURN NULL; END IF;
        v_action := 'treatment.status'; v_detail := jsonb_build_object('from', o->'status', 'to', r->'status');
      END IF;
    ELSIF TG_TABLE_NAME = 'treatment_dispensing' THEN
      v_action := 'treatment.dispense'; v_type := 'treatment_item'; v_id := (r->>'treatment_item_id')::bigint;
      v_ref := 'Treatment item #' || (r->>'treatment_item_id');
      v_detail := jsonb_build_object('quantity', r->'quantity');
    ELSIF TG_TABLE_NAME = 'treatment_payments' THEN
      v_type := 'treatment_payment'; v_ref := 'Treatment #' || (r->>'treatment_id');
      IF r->>'reverses_payment_id' IS NOT NULL THEN v_action := 'treatment.payment_reverse'; ELSE v_action := 'treatment.payment'; END IF;
      v_detail := jsonb_build_object('amount', r->'amount', 'method', r->'payment_method',
                                     'treatment_id', r->'treatment_id', 'reverses_payment_id', r->'reverses_payment_id');
    ELSIF TG_TABLE_NAME = 'businesses' THEN
      IF (o->>'treatment_management_enabled') IS NOT DISTINCT FROM (r->>'treatment_management_enabled') THEN RETURN NULL; END IF;
      v_action := 'settings.treatment_management'; v_type := 'business'; v_ref := 'Business #' || v_id::text;
      v_detail := jsonb_build_object('enabled', r->'treatment_management_enabled');
    ELSE
      RETURN NULL;
    END IF;

    -- WHO: the row's own "created by", else the staff member bound to this transaction (db.get_db sets
    -- app.actor_user_id for a staff session), else the owner of the business.
    v_actor := COALESCE(v_by, NULLIF(current_setting('app.actor_user_id', true), '')::integer);
    IF v_actor IS NULL THEN
      SELECT owner_user_id INTO v_actor FROM businesses WHERE id = v_biz;
    END IF;
    SELECT u.username, NULLIF(btrim(COALESCE(u.surname, '') || ' ' || COALESCE(u.other_names, '')), '')
      INTO v_uname, v_name FROM users u WHERE u.id = v_actor;
    SELECT bm.id, bm.role, bm.full_name INTO v_mid, v_role, v_mname
      FROM business_members bm WHERE bm.user_id = v_actor AND bm.business_id = v_biz;
    IF v_mid IS NOT NULL THEN
      v_name := v_mname;
    ELSIF EXISTS (SELECT 1 FROM businesses WHERE id = v_biz AND owner_user_id = v_actor) THEN
      v_role := 'owner';
    ELSE
      v_role := 'unknown';
    END IF;

    INSERT INTO business_audit_log (business_id, actor_user_id, actor_member_id, actor_username, actor_name,
                                    actor_role, action, entity_type, entity_id, reference, detail)
    VALUES (v_biz, v_actor, v_mid, COALESCE(v_uname, 'unknown'), v_name, v_role,
            v_action, v_type, v_id, v_ref, v_detail);
  EXCEPTION WHEN OTHERS THEN
    -- A fault in the activity log must never stop a sale or a payment. It is reported loudly in the
    -- database log; a database set to app.audit_strict = 'on' (the test database) fails instead.
    IF current_setting('app.audit_strict', true) = 'on' THEN
      RAISE;
    END IF;
    RAISE WARNING 'business_audit_capture failed on % (%): % [%]', TG_TABLE_NAME, TG_OP, SQLERRM, SQLSTATE;
  END;
  RETURN NULL;
END;
$$ LANGUAGE plpgsql"""

# (trigger name, table, event clause) — all AFTER ... FOR EACH ROW
_AUDIT_TRIGGERS = (
    ("trg_audit_sales", "sales", "INSERT"),
    ("trg_audit_payments", "payments", "INSERT"),
    ("trg_audit_sale_returns", "sale_returns", "INSERT"),
    ("trg_audit_inventory_movements", "inventory_movements", "INSERT"),
    ("trg_audit_products_ins_del", "products", "INSERT OR DELETE"),
    ("trg_audit_products_active", "products", "UPDATE OF is_active"),
    ("trg_audit_customers_ins", "customers", "INSERT"),
    ("trg_audit_customers_phone", "customers", "UPDATE OF phone"),
    ("trg_audit_debt_write_offs", "debt_write_offs", "INSERT"),
    ("trg_audit_debt_write_off_reversals", "debt_write_off_reversals", "INSERT"),
    ("trg_audit_debt_recoveries", "debt_recoveries", "INSERT"),
    ("trg_audit_treatments_ins", "treatments", "INSERT"),
    ("trg_audit_treatments_status", "treatments", "UPDATE OF status"),
    ("trg_audit_treatment_dispensing", "treatment_dispensing", "INSERT"),
    ("trg_audit_treatment_payments", "treatment_payments", "INSERT"),
    ("trg_audit_businesses_tm", "businesses", "UPDATE OF treatment_management_enabled"),
)


STATEMENTS = [
    # ── users: two additive columns (constant defaults => existing rows become a plain user)
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT 'user'",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT FALSE",
    _add_check_sql(*CHECKS[0]),

    # ── staff membership
    f"""CREATE TABLE IF NOT EXISTS business_members ( id SERIAL PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, role TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT, status TEXT NOT NULL DEFAULT 'active', created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), deactivated_at TIMESTAMPTZ, deactivated_by INTEGER REFERENCES users(id) ON DELETE SET NULL, last_access_at TIMESTAMPTZ, CONSTRAINT uq_business_members_user UNIQUE (user_id), CONSTRAINT uq_business_members_id_business UNIQUE (id, business_id), CONSTRAINT chk_business_members_role CHECK (role IN ({_ROLE_LIST})), CONSTRAINT chk_business_members_status CHECK (status IN ({_STATUS_LIST})), CONSTRAINT chk_business_members_name CHECK (btrim(full_name) <> '') )""",

    # ── explicit permissions per member (composite FK => same business, always)
    """CREATE TABLE IF NOT EXISTS business_member_permissions ( id SERIAL PRIMARY KEY, member_id INTEGER NOT NULL, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE, permission TEXT NOT NULL, granted_by INTEGER REFERENCES users(id) ON DELETE SET NULL, granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT uq_member_permission UNIQUE (member_id, permission), CONSTRAINT fk_member_permission_member FOREIGN KEY (member_id, business_id) REFERENCES business_members (id, business_id) ON DELETE CASCADE, CONSTRAINT chk_member_permission_name CHECK (btrim(permission) <> '') )""",

    # ── append-only audit log (no foreign keys on purpose — see header)
    """CREATE TABLE IF NOT EXISTS business_audit_log ( id BIGSERIAL PRIMARY KEY, business_id INTEGER NOT NULL, actor_user_id INTEGER, actor_member_id INTEGER, actor_username TEXT NOT NULL, actor_name TEXT, actor_role TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT, entity_id BIGINT, reference TEXT, detail JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT chk_audit_action CHECK (btrim(action) <> ''), CONSTRAINT chk_audit_actor_role CHECK (btrim(actor_role) <> '') )""",

    _APPEND_ONLY_FUNCTION,
    _add_trigger_sql("trg_business_audit_log_no_update_delete", "business_audit_log", "UPDATE OR DELETE", "ROW"),
    _add_trigger_sql("trg_business_audit_log_no_truncate", "business_audit_log", "TRUNCATE", "STATEMENT"),

    # ── account-type guards (Batch 2)
    _GUARD_BUSINESS_OWNER_FUNCTION,
    _add_trigger_sql("trg_businesses_owner_not_staff", "businesses", "INSERT OR UPDATE OF owner_user_id", "ROW",
                     "guard_business_owner_not_staff"),
    _GUARD_MEMBER_FUNCTION,
    _add_trigger_sql("trg_business_members_staff_only", "business_members", "INSERT OR UPDATE OF user_id", "ROW",
                     "guard_member_is_staff_not_owner"),
    _GUARD_ACCOUNT_TYPE_FUNCTION,
    _add_trigger_sql("trg_users_account_type_guard", "users", "UPDATE OF account_type", "ROW",
                     "guard_account_type_change"),

    # ── activity history (Batch 6): AFTER-triggers write the record in the SAME transaction as the action
    _AUDIT_CAPTURE_FUNCTION,
    *[_add_trigger_sql(n, t, ev, "ROW", "business_audit_capture", "AFTER") for n, t, ev in _AUDIT_TRIGGERS],

    # ── indexes
    "CREATE INDEX IF NOT EXISTS idx_business_members_business ON business_members(business_id, status)",
    "CREATE INDEX IF NOT EXISTS idx_member_permissions_member ON business_member_permissions(member_id)",
    "CREATE INDEX IF NOT EXISTS idx_member_permissions_business ON business_member_permissions(business_id)",
    "CREATE INDEX IF NOT EXISTS idx_audit_business_created ON business_audit_log(business_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_business_actor ON business_audit_log(business_id, actor_user_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_business_action ON business_audit_log(business_id, action, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_audit_business_entity ON business_audit_log(business_id, entity_type, entity_id)",
]


def statements():
    return list(STATEMENTS)


HEADER = """\
-- Phase 5D — Staff Accounts & Role-Based Permissions.
--
-- You do NOT need to run this by hand: the app runs exactly these statements
-- automatically (models.create_tables) every time it starts. It is provided so you
-- can read it, review it, or run it yourself in the Supabase SQL editor.
--
-- GENERATED from schema_5d.py (a test checks the two never drift apart).
--
-- Safety
--  * Additive only: two new columns on users (constant defaults), three NEW tables,
--    some indexes, one CHECK (NOT VALID), an append-only trigger on the NEW audit table,
--    three account-type guard triggers (a staff account can never own a business; an
--    owner can never become staff), and 16 activity-history triggers that record each important
--    action in the same transaction. Nothing existing is dropped, renamed, deleted or rewritten
--    (the new triggers only ADD a record when something happens; they never change the action).
--  * Safe to run any number of times.
--  * Every existing user — including every business owner — becomes
--    account_type = 'user' and keeps exactly the access they have today. No owner is
--    copied into the staff tables; ownership still comes from businesses.owner_user_id.
--  * Until a staff member is created, no figure or screen in the app changes.
"""


def render_sql():
    return HEADER + "\n" + ";\n\n".join(statements()) + ";\n"


EMERGENCY_HEADER = """\
-- Phase 5D — EMERGENCY: switch the activity-history triggers OFF.
--
-- Use this ONLY if the activity-history triggers ever cause trouble in production. They are built so that a
-- fault in them never stops a sale or payment (it only writes a WARNING to the database log), so you should
-- never need this. It removes the 16 triggers that WRITE history rows. It does not delete anything:
--   * every history record already written stays (the append-only protection is untouched);
--   * no sale, payment, stock, customer or treatment data is touched;
--   * staff accounts, permissions and the account-type guards are untouched.
-- Until the triggers are back, new actions are simply not recorded.
--
-- TO TURN THEM BACK ON: restart the app. The start-up migration (models.create_tables) recreates any missing
-- trigger; nothing else is needed. (Or run migrations/phase_5d_staff_permissions.sql again.)
--
-- GENERATED from schema_5d.py (a test checks the two never drift apart).
"""


def render_emergency_disable_sql():
    drops = "\n".join(f"DROP TRIGGER IF EXISTS {n} ON {t};" for n, t, _ in _AUDIT_TRIGGERS)
    return EMERGENCY_HEADER + "\n" + drops + "\n"


if __name__ == "__main__":
    import sys
    sys.stdout.write(render_emergency_disable_sql() if "--emergency-disable" in sys.argv else render_sql())
