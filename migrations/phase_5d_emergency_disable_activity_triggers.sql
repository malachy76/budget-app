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

DROP TRIGGER IF EXISTS trg_audit_sales ON sales;
DROP TRIGGER IF EXISTS trg_audit_payments ON payments;
DROP TRIGGER IF EXISTS trg_audit_sale_returns ON sale_returns;
DROP TRIGGER IF EXISTS trg_audit_inventory_movements ON inventory_movements;
DROP TRIGGER IF EXISTS trg_audit_products_ins_del ON products;
DROP TRIGGER IF EXISTS trg_audit_products_active ON products;
DROP TRIGGER IF EXISTS trg_audit_customers_ins ON customers;
DROP TRIGGER IF EXISTS trg_audit_customers_phone ON customers;
DROP TRIGGER IF EXISTS trg_audit_debt_write_offs ON debt_write_offs;
DROP TRIGGER IF EXISTS trg_audit_debt_write_off_reversals ON debt_write_off_reversals;
DROP TRIGGER IF EXISTS trg_audit_debt_recoveries ON debt_recoveries;
DROP TRIGGER IF EXISTS trg_audit_treatments_ins ON treatments;
DROP TRIGGER IF EXISTS trg_audit_treatments_status ON treatments;
DROP TRIGGER IF EXISTS trg_audit_treatment_dispensing ON treatment_dispensing;
DROP TRIGGER IF EXISTS trg_audit_treatment_payments ON treatment_payments;
DROP TRIGGER IF EXISTS trg_audit_businesses_tm ON businesses;
