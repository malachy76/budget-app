# inventory.py — Business Mode: products + inventory movements (Phase 2)
#
# SAME RULE as business.py: every function here takes business_id AND the
# logged-in owner_user_id, and the very first thing every function does is
# re-verify ownership via business.get_business() — which returns None if
# the business doesn't exist OR belongs to someone else. business_id alone
# is never trusted. product_id is additionally always scoped by
# business_id in its own WHERE clause too, so a product_id can't be used
# to reach across businesses even if guessed.
#
# NUMERIC, not float, throughout — psycopg2 returns NUMERIC columns as
# Python Decimal, which we keep as Decimal end-to-end to avoid floating
# point drift in stock math.

from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from db import get_db
from guard import guarded
from business import get_business
import costing
import integrity
from costing import CostingError, snapshot_cost

UNITS = [
    # General / packaging
    "piece", "pack", "box", "carton",
    # Oral solid forms
    "tablet", "caplet", "capsule", "syrup",
    # Injectable forms
    "injection", "vial", "ampoule",
    # Other dosage/packaging forms
    "bottle", "sachet", "tube", "strip", "card", "card", "card",
    # Measurement units
    "ml", "litre", "gram", "kg",
    "dozen", "other",
]
# Every value that existed before this list was expanded for Phase 4
# (piece, tablet, capsule, bottle, sachet, pack, box, carton, kg, litre,
# dozen, other) is still present unchanged above — existing products that
# stored one of those as their unit are unaffected; nothing to migrate.
# Deliberately NOT added as separate entries: "tablets"/"caplets"/
# "capsules"/"bottles" as distinct values alongside their singular forms.
# UNITS is a closed dropdown specifically so the same real-world unit is
# never stored as two different strings (which would silently fragment
# stock reporting later) — the singular form already covers the plural
# case; the UI can pluralize for display without a second stored value.

# Reasons shown in the UI -> the movement_type actually stored. Several
# reasons can share a movement_type; the specific reason stays in `note`.
ADD_REASONS = {
    "New delivery / Purchase": "purchase",
    "Physical stock count (correction)": "adjustment_in",
}
REMOVE_REASONS = {
    "Physical stock count (correction)": "adjustment_out",
    "Damaged": "damaged",
    "Expired": "expired",
    "Missing / Lost": "adjustment_out",
}

LOW_STOCK_DAYS_SOON = 30


class NotOwner(Exception):
    """Raised when business_id doesn't exist or doesn't belong to this user."""
    pass


class StockError(Exception):
    """Raised for validation failures inside adjust_stock()'s transaction, so db.get_db() rolls back instead of committing partial work — same discipline as sales.SaleError / customers.CreditError / treatments.TreatmentError."""
    pass


def _require_business(business_id, owner_user_id):
    biz = get_business(business_id, owner_user_id)
    if biz is None:
        raise NotOwner("This business was not found, or does not belong to you.")
    return biz


def _to_decimal(value, field_name):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid number.")
    return d


# ── Products ─────────────────────────────────────────────────────────────────

@guarded("add_products")
def create_product(business_id, owner_user_id, created_by_user_id, name, category, sku, unit, purchase_price, selling_price, opening_stock, low_stock_threshold, expiry_date):
    """purchase_price semantics (Phase 5B-2): * a number (including an explicit 0) -> the cost is KNOWN. 0 means the owner states the product genuinely costs nothing. * None / blank -> the cost is UNKNOWN. Sales of it will be recorded with an unknown cost and excluded from gross profit (with a warning) until the owner sets a cost. Unit costs are stored to 6 decimals; quantities must have <= 3 decimals."""
    _require_business(business_id, owner_user_id)

    name = (name or "").strip()
    if not name:
        return None, "Product name is required."

    cost_known = not (purchase_price is None or str(purchase_price).strip() == "")
    try:
        purchase_price = costing.unit_cost(purchase_price, "Purchase price") if cost_known else Decimal("0")
        selling_price = _to_decimal(selling_price, "Selling price")
        opening_stock = costing.quantity(opening_stock, "Opening stock")
        low_stock_threshold = costing.quantity(low_stock_threshold, "Low-stock threshold")
    except (ValueError, CostingError) as e:
        return None, str(e)

    if purchase_price < 0 or selling_price < 0:
        return None, "Prices cannot be negative."
    if opening_stock < 0:
        return None, "Opening stock cannot be negative."
    if low_stock_threshold < 0:
        return None, "Low-stock threshold cannot be negative."

    try:
        # Single transaction: product row + its opening-stock movement (if
        # any) either both land or neither does — db.get_db() commits on
        # clean exit and rolls back on any exception.
        with get_db() as (conn, cursor):
            cursor.execute(
                "INSERT INTO products (business_id, name, category, sku, unit, "
                "purchase_price, selling_price, current_stock, low_stock_threshold, "
                "expiry_date, cost_known) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "RETURNING id",
                (business_id, name, category or None, sku or None, unit,
                 purchase_price, selling_price, opening_stock, low_stock_threshold,
                 expiry_date, cost_known),
            )
            product_id = cursor.fetchone()["id"]

            if opening_stock > 0:
                cursor.execute(
                    "INSERT INTO inventory_movements (business_id, product_id, "
                    "movement_type, quantity, quantity_before, quantity_after, "
                    "unit_cost, note, created_by) "
                    "VALUES (%s, %s, 'opening_stock', %s, 0, %s, %s, %s, %s)",
                    (business_id, product_id, opening_stock, opening_stock,
                     purchase_price if cost_known else None, "Opening stock", created_by_user_id),
                )
        return product_id, "Product created"
    except NotOwner as e:
        return None, str(e)
    except Exception as e:
        return None, str(e)


@guarded("view_inventory", redact=(("view_cost_prices", ("purchase_price", "cost_known")),))
def get_products(business_id, owner_user_id, include_inactive=False):
    _require_business(business_id, owner_user_id)
    with get_db() as (conn, cursor):
        if include_inactive:
            cursor.execute(
                "SELECT * FROM products WHERE business_id=%s ORDER BY name",
                (business_id,),
            )
        else:
            cursor.execute(
                "SELECT * FROM products WHERE business_id=%s AND is_active=1 ORDER BY name",
                (business_id,),
            )
        return cursor.fetchall()


@guarded("view_inventory", redact=(("view_cost_prices", ("purchase_price", "cost_known")),))
def get_product(product_id, business_id, owner_user_id):
    _require_business(business_id, owner_user_id)
    with get_db() as (conn, cursor):
        cursor.execute(
            "SELECT * FROM products WHERE id=%s AND business_id=%s",
            (product_id, business_id),
        )
        return cursor.fetchone()


def stock_status(product):
    """IN_STOCK / LOW_STOCK / OUT_OF_STOCK, purely from DB values."""
    stock = product["current_stock"]
    threshold = product["low_stock_threshold"] or 0
    if stock <= 0:
        return "OUT_OF_STOCK"
    if stock <= threshold:
        return "LOW_STOCK"
    return "IN_STOCK"


def expiry_status(product):
    """EXPIRED / EXPIRING_SOON / OK / NONE."""
    exp = product["expiry_date"]
    if exp is None:
        return "NONE"
    today = date.today()
    if exp < today:
        return "EXPIRED"
    if exp <= today + timedelta(days=LOW_STOCK_DAYS_SOON):
        return "EXPIRING_SOON"
    return "OK"


# ── Stock adjustments ────────────────────────────────────────────────────────

@guarded("adjust_stock")
def adjust_stock(product_id, business_id, owner_user_id, created_by_user_id, direction, quantity, reason, unit_cost=None, idempotency_key=None):
    """direction: 'add' or 'remove'. reason must be a key from ADD_REASONS / REMOVE_REASONS matching the direction. WEIGHTED-AVERAGE COSTING (Phase 5B-2) applies ONLY to the one reason that is a genuine stock receipt: 'New delivery / Purchase' (movement_type='purchase'). unit_cost is required for it (0 is allowed = a free delivery) and products.purchase_price — the running average cost per unit — becomes (stock_before x avg_cost + qty x unit_cost) / (stock_before + qty) at 6-decimal precision (costing.weighted_average). Special cases: * no stock on hand -> the new cost simply becomes the cost. * stock on hand has an UNKNOWN cost -> the average cannot be known, so the product's cost STAYS unknown (the delivery's own cost is still recorded on the movement). The owner can fix it with set_product_cost or it resolves itself once the old stock is gone. Never guessed as 0. Sales, debt payments, corrections, damaged/expired/lost stock never touch the cost: they carry no purchase information. Phase 5B-3: idempotency_key — the same submission reference sent again returns (True, "...already recorded...") and changes nothing, so a double-click / rerun / timeout-retry can't add (or remove) the same delivery twice or average its cost in twice. Every adjustment already records its reason (movement note) and who made it. """
    _require_business(business_id, owner_user_id)
    try:
        key = integrity.clean_key(idempotency_key)
    except ValueError as e:
        return False, str(e)

    if direction not in ("add", "remove"):
        return False, "Invalid direction."
    reasons = ADD_REASONS if direction == "add" else REMOVE_REASONS
    if reason not in reasons:
        return False, "Invalid reason."

    try:
        quantity = costing.quantity(quantity, "Quantity")
    except CostingError as e:
        return False, str(e)
    if quantity <= 0:
        return False, "Quantity must be greater than zero."

    movement_type = reasons[reason]
    signed_qty = quantity if direction == "add" else -quantity
    is_purchase = (movement_type == "purchase")

    if is_purchase:
        try:
            unit_cost = costing.unit_cost(unit_cost, "Unit cost")
        except CostingError as e:
            return False, str(e)
        if unit_cost < 0:
            return False, "Unit cost cannot be negative."
    else:
        unit_cost = None

    note_suffix = ""
    try:
        with get_db() as (conn, cursor):
            if key is not None:
                integrity.lock_key(cursor, business_id, "stock", key)
                cursor.execute(
                    "SELECT id, product_id, quantity FROM inventory_movements "
                    "WHERE business_id=%s AND idempotency_key=%s", (business_id, key))
                prior = cursor.fetchone()
                if prior:
                    if prior["product_id"] != product_id or prior["quantity"] != signed_qty:
                        raise StockError(
                            "This submission reference was already used for a different stock change. "
                            "Please reopen the form and try again.")
                    return True, f"This stock change (ref #{prior['id']}) was {integrity.REPLAY_NOTE}."

            # Lock the row for the duration of this transaction so two
            # concurrent adjustments can't both read the same stale
            # current_stock and overwrite each other.
            cursor.execute(
                "SELECT current_stock, purchase_price, cost_known FROM products "
                "WHERE id=%s AND business_id=%s FOR UPDATE",
                (product_id, business_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise StockError("Product not found.")

            before = row["current_stock"]
            after = before + signed_qty
            if after < 0:
                raise StockError(f"Cannot remove {quantity} \u2014 only {before} in stock.")

            if is_purchase:
                old_cost = snapshot_cost(row)          # None = unknown
                if before <= 0:
                    new_avg_cost, known = unit_cost, True
                elif old_cost is not None:
                    new_avg_cost = costing.weighted_average(before, old_cost, quantity, unit_cost)
                    known = True
                else:
                    new_avg_cost, known = None, False
                    note_suffix = (" The cost of the stock you already had is unknown, so the "
                                   "product's cost is still unknown. Set its cost to fix this.")
                if known:
                    cursor.execute(
                        "UPDATE products SET current_stock=%s, purchase_price=%s, cost_known=TRUE, "
                        "updated_at=NOW() WHERE id=%s AND business_id=%s",
                        (after, new_avg_cost, product_id, business_id),
                    )
                else:
                    cursor.execute(
                        "UPDATE products SET current_stock=%s, updated_at=NOW() "
                        "WHERE id=%s AND business_id=%s",
                        (after, product_id, business_id),
                    )
            else:
                cursor.execute(
                    "UPDATE products SET current_stock=%s, updated_at=NOW() "
                    "WHERE id=%s AND business_id=%s",
                    (after, product_id, business_id),
                )

            cursor.execute(
                "INSERT INTO inventory_movements (business_id, product_id, "
                "movement_type, quantity, quantity_before, quantity_after, "
                "unit_cost, note, created_by, idempotency_key) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (business_id, product_id, movement_type, signed_qty, before, after,
                 unit_cost, reason, created_by_user_id, key),
            )
            movement_id = cursor.fetchone()["id"]
        msg = f"Stock updated: {before:g} \u2192 {after:g} (ref #{movement_id})"
        if is_purchase and known:
            msg += f" (new average cost: \u20A6{new_avg_cost:,.2f}/unit)"
        return True, msg + note_suffix
    except StockError as e:
        return False, str(e)
    except NotOwner as e:
        return False, str(e)
    except Exception as e:
        return False, integrity.friendly_db_error(e)


@guarded("set_product_cost")
def set_product_cost(product_id, business_id, owner_user_id, created_by_user_id, new_cost, idempotency_key=None):
    """Owner states the product's CURRENT cost per unit (including an explicit 0 = genuinely costs nothing). Changes the cost basis going FORWARD only: sales already recorded keep the cost they were made with. Logged as a zero-quantity 'cost_set' movement so there is an audit trail. This is the only way, besides a delivery onto empty stock, to turn an unknown cost into a known one — it is never filled in automatically."""
    _require_business(business_id, owner_user_id)
    try:
        key = integrity.clean_key(idempotency_key)
        new_cost = costing.unit_cost(new_cost, "Cost")
    except (CostingError, ValueError) as e:
        return False, str(e)
    if new_cost < 0:
        return False, "Cost cannot be negative."
    try:
        with get_db() as (conn, cursor):
            if key is not None:
                integrity.lock_key(cursor, business_id, "stock", key)
                cursor.execute(
                    "SELECT id FROM inventory_movements WHERE business_id=%s AND idempotency_key=%s",
                    (business_id, key))
                if cursor.fetchone():
                    return True, f"This cost change was {integrity.REPLAY_NOTE}."
            cursor.execute(
                "SELECT current_stock FROM products WHERE id=%s AND business_id=%s FOR UPDATE",
                (product_id, business_id),
            )
            row = cursor.fetchone()
            if row is None:
                raise StockError("Product not found.")
            cursor.execute(
                "UPDATE products SET purchase_price=%s, cost_known=TRUE, updated_at=NOW() "
                "WHERE id=%s AND business_id=%s",
                (new_cost, product_id, business_id),
            )
            cursor.execute(
                "INSERT INTO inventory_movements (business_id, product_id, movement_type, "
                "quantity, quantity_before, quantity_after, unit_cost, note, created_by, idempotency_key) "
                "VALUES (%s, %s, 'cost_set', 0, %s, %s, %s, %s, %s, %s)",
                (business_id, product_id, row["current_stock"], row["current_stock"], new_cost,
                 "Cost set by owner", created_by_user_id, key),
            )
        return True, f"Cost set to \u20A6{new_cost:,.2f} per unit. Past sales are not changed."
    except StockError as e:
        return False, str(e)
    except Exception as e:
        return False, integrity.friendly_db_error(e)


@guarded("view_inventory", redact=(("view_cost_prices", ("unit_cost",)),))
def get_movement_history(product_id, business_id, owner_user_id):
    _require_business(business_id, owner_user_id)
    with get_db() as (conn, cursor):
        cursor.execute(
            "SELECT m.*, u.username AS recorded_by_username "
            "FROM inventory_movements m "
            "LEFT JOIN users u ON m.created_by = u.id "
            "WHERE m.product_id=%s AND m.business_id=%s "
            "ORDER BY m.created_at DESC",
            (product_id, business_id),
        )
        return cursor.fetchall()


# ── Delete ───────────────────────────────────────────────────────────────────

@guarded("delete_products")
def delete_product(product_id, business_id, owner_user_id):
    """Permanently deletes a product that has no inventory history, or archives (is_active=0) one that does, so accounting/stock history is never silently lost. Returns (action, message) where action is 'deleted', 'archived', or None on failure."""
    _require_business(business_id, owner_user_id)
    try:
        with get_db() as (conn, cursor):
            cursor.execute(
                "SELECT id, name FROM products WHERE id=%s AND business_id=%s",
                (product_id, business_id),
            )
            product = cursor.fetchone()
            if product is None:
                return None, "Product not found."

            # Phase 5B-3: ANY record that refers to the product counts as
            # history — stock movements, sale lines, or treatment lines.
            # (Before, a product that only appeared in a planned treatment —
            # no movement yet — went down the hard-delete path and failed on
            # the database's foreign key with a raw error.) Such a product is
            # archived instead, so no sale, treatment or stock record is ever
            # lost or orphaned.
            cursor.execute(
                "SELECT "
                " (SELECT COUNT(*) FROM inventory_movements WHERE product_id=%s AND business_id=%s) "
                " + (SELECT COUNT(*) FROM sale_items WHERE product_id=%s AND business_id=%s) "
                " + (SELECT COUNT(*) FROM treatment_items WHERE product_id=%s AND business_id=%s) AS cnt",
                (product_id, business_id) * 3,
            )
            has_history = cursor.fetchone()["cnt"] > 0

            if has_history:
                cursor.execute(
                    "UPDATE products SET is_active=0, updated_at=NOW() "
                    "WHERE id=%s AND business_id=%s",
                    (product_id, business_id),
                )
                return "archived", (
                    f"'{product['name']}' has been removed from your product "
                    f"list. Its stock history is kept for your records."
                )
            else:
                cursor.execute(
                    "DELETE FROM products WHERE id=%s AND business_id=%s",
                    (product_id, business_id),
                )
                return "deleted", f"'{product['name']}' has been permanently deleted."
    except NotOwner as e:
        return None, str(e)
    except Exception as e:
        return None, str(e)


# ── Summary ──────────────────────────────────────────────────────────────────

@guarded("view_inventory", redact=(("view_cost_prices", ("inventory_value", "unknown_cost_products")),))
def get_inventory_summary(business_id, owner_user_id):
    _require_business(business_id, owner_user_id)
    with get_db() as (conn, cursor):
        cursor.execute(
            "SELECT "
            " COUNT(*) AS total_products, "
            " COUNT(*) FILTER (WHERE current_stock <= 0) AS out_of_stock, "
            " COUNT(*) FILTER (WHERE current_stock > 0 AND current_stock <= low_stock_threshold) AS low_stock, "
            " COUNT(*) FILTER (WHERE current_stock > low_stock_threshold) AS in_stock, "
            " COUNT(*) FILTER (WHERE expiry_date IS NOT NULL AND expiry_date < CURRENT_DATE) AS expired, "
            " COUNT(*) FILTER (WHERE expiry_date IS NOT NULL AND expiry_date >= CURRENT_DATE "
            " AND expiry_date <= CURRENT_DATE + make_interval(days => %s)) AS expiring_soon, "
            " COALESCE(SUM(current_stock * purchase_price) FILTER (WHERE "
            " cost_known IS TRUE OR (cost_known IS NULL AND purchase_price > 0)), 0) AS inventory_value, "
            " COUNT(*) FILTER (WHERE current_stock > 0 AND NOT "
            " (cost_known IS TRUE OR (cost_known IS NULL AND purchase_price > 0))) AS unknown_cost_products "
            "FROM products WHERE business_id=%s AND is_active=1",
            (LOW_STOCK_DAYS_SOON, business_id),
        )
        return cursor.fetchone()
