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

ALTER TABLE users ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT 'user';

ALTER TABLE users ADD COLUMN IF NOT EXISTS must_change_password BOOLEAN NOT NULL DEFAULT FALSE;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_users_account_type' AND conrelid = 'users'::regclass) THEN
    ALTER TABLE users ADD CONSTRAINT chk_users_account_type CHECK (account_type IN ('user', 'staff')) NOT VALID;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS business_members ( id SERIAL PRIMARY KEY, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, role TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT, status TEXT NOT NULL DEFAULT 'active', created_by INTEGER REFERENCES users(id) ON DELETE SET NULL, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), deactivated_at TIMESTAMPTZ, deactivated_by INTEGER REFERENCES users(id) ON DELETE SET NULL, last_access_at TIMESTAMPTZ, CONSTRAINT uq_business_members_user UNIQUE (user_id), CONSTRAINT uq_business_members_id_business UNIQUE (id, business_id), CONSTRAINT chk_business_members_role CHECK (role IN ('manager', 'cashier', 'employee')), CONSTRAINT chk_business_members_status CHECK (status IN ('active', 'inactive')), CONSTRAINT chk_business_members_name CHECK (btrim(full_name) <> '') );

CREATE TABLE IF NOT EXISTS business_member_permissions ( id SERIAL PRIMARY KEY, member_id INTEGER NOT NULL, business_id INTEGER NOT NULL REFERENCES businesses(id) ON DELETE CASCADE, permission TEXT NOT NULL, granted_by INTEGER REFERENCES users(id) ON DELETE SET NULL, granted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT uq_member_permission UNIQUE (member_id, permission), CONSTRAINT fk_member_permission_member FOREIGN KEY (member_id, business_id) REFERENCES business_members (id, business_id) ON DELETE CASCADE, CONSTRAINT chk_member_permission_name CHECK (btrim(permission) <> '') );

CREATE TABLE IF NOT EXISTS business_audit_log ( id BIGSERIAL PRIMARY KEY, business_id INTEGER NOT NULL, actor_user_id INTEGER, actor_member_id INTEGER, actor_username TEXT NOT NULL, actor_name TEXT, actor_role TEXT NOT NULL, action TEXT NOT NULL, entity_type TEXT, entity_id BIGINT, reference TEXT, detail JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), CONSTRAINT chk_audit_action CHECK (btrim(action) <> ''), CONSTRAINT chk_audit_actor_role CHECK (btrim(actor_role) <> '') );

CREATE OR REPLACE FUNCTION business_audit_log_append_only() RETURNS trigger AS $$
BEGIN
  RAISE EXCEPTION 'business_audit_log is append-only: % is not allowed', TG_OP
    USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_business_audit_log_no_update_delete' AND tgrelid = 'business_audit_log'::regclass) THEN
    CREATE TRIGGER trg_business_audit_log_no_update_delete BEFORE UPDATE OR DELETE ON business_audit_log FOR EACH ROW EXECUTE FUNCTION business_audit_log_append_only();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_business_audit_log_no_truncate' AND tgrelid = 'business_audit_log'::regclass) THEN
    CREATE TRIGGER trg_business_audit_log_no_truncate BEFORE TRUNCATE ON business_audit_log FOR EACH STATEMENT EXECUTE FUNCTION business_audit_log_append_only();
  END IF;
END $$;

CREATE OR REPLACE FUNCTION guard_business_owner_not_staff() RETURNS trigger AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM users WHERE id = NEW.owner_user_id AND account_type = 'staff') THEN
    RAISE EXCEPTION 'A staff account cannot own a business.'
      USING ERRCODE = 'integrity_constraint_violation';
  END IF;
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_businesses_owner_not_staff' AND tgrelid = 'businesses'::regclass) THEN
    CREATE TRIGGER trg_businesses_owner_not_staff BEFORE INSERT OR UPDATE OF owner_user_id ON businesses FOR EACH ROW EXECUTE FUNCTION guard_business_owner_not_staff();
  END IF;
END $$;

CREATE OR REPLACE FUNCTION guard_member_is_staff_not_owner() RETURNS trigger AS $$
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
$$ LANGUAGE plpgsql;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_business_members_staff_only' AND tgrelid = 'business_members'::regclass) THEN
    CREATE TRIGGER trg_business_members_staff_only BEFORE INSERT OR UPDATE OF user_id ON business_members FOR EACH ROW EXECUTE FUNCTION guard_member_is_staff_not_owner();
  END IF;
END $$;

CREATE OR REPLACE FUNCTION guard_account_type_change() RETURNS trigger AS $$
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
$$ LANGUAGE plpgsql;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_users_account_type_guard' AND tgrelid = 'users'::regclass) THEN
    CREATE TRIGGER trg_users_account_type_guard BEFORE UPDATE OF account_type ON users FOR EACH ROW EXECUTE FUNCTION guard_account_type_change();
  END IF;
END $$;

CREATE OR REPLACE FUNCTION business_audit_capture() RETURNS trigger AS $$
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
$$ LANGUAGE plpgsql;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_sales' AND tgrelid = 'sales'::regclass) THEN
    CREATE TRIGGER trg_audit_sales AFTER INSERT ON sales FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_payments' AND tgrelid = 'payments'::regclass) THEN
    CREATE TRIGGER trg_audit_payments AFTER INSERT ON payments FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_sale_returns' AND tgrelid = 'sale_returns'::regclass) THEN
    CREATE TRIGGER trg_audit_sale_returns AFTER INSERT ON sale_returns FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_inventory_movements' AND tgrelid = 'inventory_movements'::regclass) THEN
    CREATE TRIGGER trg_audit_inventory_movements AFTER INSERT ON inventory_movements FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_products_ins_del' AND tgrelid = 'products'::regclass) THEN
    CREATE TRIGGER trg_audit_products_ins_del AFTER INSERT OR DELETE ON products FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_products_active' AND tgrelid = 'products'::regclass) THEN
    CREATE TRIGGER trg_audit_products_active AFTER UPDATE OF is_active ON products FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_customers_ins' AND tgrelid = 'customers'::regclass) THEN
    CREATE TRIGGER trg_audit_customers_ins AFTER INSERT ON customers FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_customers_phone' AND tgrelid = 'customers'::regclass) THEN
    CREATE TRIGGER trg_audit_customers_phone AFTER UPDATE OF phone ON customers FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_debt_write_offs' AND tgrelid = 'debt_write_offs'::regclass) THEN
    CREATE TRIGGER trg_audit_debt_write_offs AFTER INSERT ON debt_write_offs FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_debt_write_off_reversals' AND tgrelid = 'debt_write_off_reversals'::regclass) THEN
    CREATE TRIGGER trg_audit_debt_write_off_reversals AFTER INSERT ON debt_write_off_reversals FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_debt_recoveries' AND tgrelid = 'debt_recoveries'::regclass) THEN
    CREATE TRIGGER trg_audit_debt_recoveries AFTER INSERT ON debt_recoveries FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_treatments_ins' AND tgrelid = 'treatments'::regclass) THEN
    CREATE TRIGGER trg_audit_treatments_ins AFTER INSERT ON treatments FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_treatments_status' AND tgrelid = 'treatments'::regclass) THEN
    CREATE TRIGGER trg_audit_treatments_status AFTER UPDATE OF status ON treatments FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_treatment_dispensing' AND tgrelid = 'treatment_dispensing'::regclass) THEN
    CREATE TRIGGER trg_audit_treatment_dispensing AFTER INSERT ON treatment_dispensing FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_treatment_payments' AND tgrelid = 'treatment_payments'::regclass) THEN
    CREATE TRIGGER trg_audit_treatment_payments AFTER INSERT ON treatment_payments FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'trg_audit_businesses_tm' AND tgrelid = 'businesses'::regclass) THEN
    CREATE TRIGGER trg_audit_businesses_tm AFTER UPDATE OF treatment_management_enabled ON businesses FOR EACH ROW EXECUTE FUNCTION business_audit_capture();
  END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_business_members_business ON business_members(business_id, status);

CREATE INDEX IF NOT EXISTS idx_member_permissions_member ON business_member_permissions(member_id);

CREATE INDEX IF NOT EXISTS idx_member_permissions_business ON business_member_permissions(business_id);

CREATE INDEX IF NOT EXISTS idx_audit_business_created ON business_audit_log(business_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_business_actor ON business_audit_log(business_id, actor_user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_business_action ON business_audit_log(business_id, action, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_business_entity ON business_audit_log(business_id, entity_type, entity_id);
