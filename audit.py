# audit.py — Phase 5D, Batch 6: the business activity history.
#
# Two ways a row reaches business_audit_log, both in the SAME transaction as the action:
#   1. Money and stock actions (sales, payments, returns, stock, products, customers, bad debts,
#      treatments, the Treatment Management switch) are recorded by database triggers
#      (schema_5d.business_audit_capture). No code path can skip them, and they name the real person
#      who did it: the row's own "created by", else the staff member bound to the transaction, else
#      the owner.
#   2. Staff-management actions (add staff, change role / permissions, switch off or on, password
#      reset) are recorded by staff.py through record() below.
#
# The log is append-only (a database trigger refuses every UPDATE, DELETE and TRUNCATE). Staff can
# neither read nor change it: view_audit_log is an owner-only permission that can never be granted.
#
# Nothing sensitive is ever written: details are an allow-list of ids, amounts and short codes.
# record() refuses any key that looks like a password, secret, token, hash, PIN, email, phone,
# note or free text, so a future change cannot leak one by accident.
from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg2.extras

import access
import permissions as perms
from db import get_db
from guard import guarded

BUSINESS_TZ = ZoneInfo("Africa/Lagos")
_FORBIDDEN_FRAGMENTS = ("password", "passwd", "secret", "token", "hash", "pin", "email", "phone", "note",
                        "free_text", "message")
_ALLOWED_EXACT = {"reason_category"}                 # a controlled list, not free text

# action -> (group, short past-tense sentence, "who did it" wording is added by the viewer)
ACTIONS = {
    "sale.create": ("Sales & payments", "recorded a sale"),
    "payment.receive": ("Sales & payments", "received a payment"),
    "payment.reverse": ("Sales & payments", "reversed a payment"),
    "return.create": ("Returns & refunds", "processed a return"),
    "stock.adjust": ("Stock & products", "adjusted stock"),
    "product.cost_set": ("Stock & products", "changed a product's cost"),
    "product.create": ("Stock & products", "added a product"),
    "product.delete": ("Stock & products", "deleted a product"),
    "product.archive": ("Stock & products", "archived a product"),
    "product.restore": ("Stock & products", "restored a product"),
    "customer.create": ("Customers & debts", "added a customer"),
    "customer.phone_change": ("Customers & debts", "changed a customer's phone number"),
    "debt.write_off": ("Customers & debts", "wrote off a debt"),
    "debt.write_off_reverse": ("Customers & debts", "reversed a debt write-off"),
    "debt.recovery": ("Customers & debts", "recorded a recovery of written-off debt"),
    "treatment.create": ("Treatments", "recorded a treatment"),
    "treatment.status": ("Treatments", "changed a treatment's status"),
    "treatment.dispense": ("Treatments", "dispensed treatment items"),
    "treatment.payment": ("Treatments", "received a treatment payment"),
    "treatment.payment_reverse": ("Treatments", "reversed a treatment payment"),
    "settings.treatment_management": ("Staff & settings", "changed the Treatment Management setting"),
    "staff.create": ("Staff & settings", "added a staff member"),
    "staff.details_update": ("Staff & settings", "changed a staff member's details"),
    "staff.role_change": ("Staff & settings", "changed a staff member's role"),
    "staff.permissions_change": ("Staff & settings", "changed what a staff member can do"),
    "staff.deactivate": ("Staff & settings", "switched off a staff member's access"),
    "staff.reactivate": ("Staff & settings", "switched a staff member's access back on"),
    "staff.password_reset": ("Staff & settings", "reset a staff member's password"),
    "staff.password_change": ("Staff & settings", "changed their own password"),
}
GROUPS = ("Sales & payments", "Returns & refunds", "Stock & products", "Customers & debts", "Treatments",
          "Staff & settings")
_MOVEMENT_LABELS = {"purchase": "delivery / purchase", "adjustment_in": "stock count (added)",
                    "adjustment_out": "stock count / missing (removed)", "damaged": "damaged", "expired": "expired"}


def actions_in_group(group):
    return sorted(a for a, (g, _) in ACTIONS.items() if g == group)


# ── recording (staff-management events) ──────────────────────────────────────

def scrub(detail):
    """Return a JSON-safe copy of `detail`, or raise ValueError if it carries anything that looks like a
    secret or personal data. Allowed: ids, amounts, booleans, short codes, lists of those."""
    def clean(v):
        if isinstance(v, bool) or v is None or isinstance(v, (int, float)):
            return v
        if isinstance(v, Decimal):
            return str(v)
        if isinstance(v, str):
            if len(v) > 120:
                raise ValueError("audit detail text too long")
            return v
        if isinstance(v, (list, tuple, set, frozenset)):
            return [clean(x) for x in (sorted(v) if isinstance(v, (set, frozenset)) else v)]
        raise ValueError(f"audit detail value of type {type(v).__name__} is not allowed")
    out = {}
    for k, v in (detail or {}).items():
        key = str(k).lower()
        if key not in _ALLOWED_EXACT and any(f in key for f in _FORBIDDEN_FRAGMENTS):
            raise ValueError(f"audit detail key '{k}' is not allowed")
        out[str(k)] = clean(v)
    return out


def _actor_snapshot(cursor, user_id, business_id):
    """(username, display name, role, member id) for the person, as the capture trigger works it out."""
    cursor.execute("SELECT username, surname, other_names FROM users WHERE id=%s", (user_id,))
    u = cursor.fetchone()
    name = None
    if u:
        name = " ".join(x for x in ((u["surname"] or "").strip(), (u["other_names"] or "").strip()) if x) or None
    cursor.execute("SELECT id, role, full_name FROM business_members WHERE user_id=%s AND business_id=%s",
                   (user_id, business_id))
    m = cursor.fetchone()
    if m:
        return (u["username"] if u else "unknown"), m["full_name"], m["role"], m["id"]
    cursor.execute("SELECT 1 FROM businesses WHERE id=%s AND owner_user_id=%s", (business_id, user_id))
    role = "owner" if cursor.fetchone() else "unknown"
    return (u["username"] if u else "unknown"), name, role, None


def record(cursor, business_id, actor_user_id, action, entity_type=None, entity_id=None, reference=None, detail=None):
    """Write one activity row in the CALLER's transaction. Used by staff.py for staff-management events."""
    if action not in ACTIONS:
        raise ValueError(f"unknown audit action '{action}'")
    safe = scrub(detail)
    username, name, role, member_id = _actor_snapshot(cursor, actor_user_id, business_id)
    cursor.execute(
        "INSERT INTO business_audit_log (business_id, actor_user_id, actor_member_id, actor_username, actor_name, "
        "actor_role, action, entity_type, entity_id, reference, detail) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
        (business_id, actor_user_id, member_id, username or "unknown", name, role, action, entity_type, entity_id,
         reference, psycopg2.extras.Json(safe)))


# ── reading (owner only) ─────────────────────────────────────────────────────

def _require_owned(cursor, business_id, owner_user_id):
    """The caller must really OWN this business. (The service guard lets an owner through without a
    database check, exactly as for the other services, so every service function verifies ownership
    itself — an owner can never read another owner's business by naming it.)"""
    ctx = access.resolve_access(owner_user_id, business_id, cursor=cursor)
    if ctx is None or not ctx.is_owner:
        raise access.NotAMember(access.MSG_NOT_A_MEMBER)


def _filters(actor_user_id, group, since, until):
    where, args = [], []
    if actor_user_id is not None:
        where.append("a.actor_user_id = %s"); args.append(int(actor_user_id))
    if group is not None:
        if group not in GROUPS:
            raise ValueError("unknown activity group")
        where.append("a.action = ANY(%s)"); args.append(actions_in_group(group))
    if since is not None:
        where.append("a.created_at >= %s"); args.append(since)
    if until is not None:
        where.append("a.created_at < %s"); args.append(until)
    return (" AND " + " AND ".join(where)) if where else "", args


@guarded("view_audit_log")
def get_activity(business_id, owner_user_id, actor_user_id=None, group=None, since=None, until=None,
                 limit=50, offset=0):
    """Newest-first activity for this business. OWNER ONLY (view_audit_log can never be granted to staff).
    Returns {"rows": [...], "total": n}. Each row has the recorded fields plus `target_name` for staff events."""
    limit = max(1, min(int(limit), 200)); offset = max(0, int(offset))
    extra, args = _filters(actor_user_id, group, since, until)
    with get_db() as (conn, cursor):
        _require_owned(cursor, business_id, owner_user_id)
        cursor.execute(f"SELECT COUNT(*) AS n FROM business_audit_log a WHERE a.business_id=%s{extra}", [business_id] + args)
        total = cursor.fetchone()["n"]
        cursor.execute(
            "SELECT a.id, a.created_at, a.actor_user_id, a.actor_member_id, a.actor_username, a.actor_name, a.actor_role, "
            "a.action, a.entity_type, a.entity_id, a.reference, a.detail, tm.full_name AS target_name "
            "FROM business_audit_log a "
            "LEFT JOIN business_members tm ON a.entity_type = 'staff' AND tm.id = a.entity_id AND tm.business_id = a.business_id "
            f"WHERE a.business_id=%s{extra} ORDER BY a.created_at DESC, a.id DESC LIMIT %s OFFSET %s",
            [business_id] + args + [limit, offset])
        return {"rows": [dict(r) for r in cursor.fetchall()], "total": total}


@guarded("view_audit_log")
def get_activity_people(business_id, owner_user_id):
    """Everyone who appears in this business's history: [{user_id, name, role}], for the filter. OWNER ONLY."""
    with get_db() as (conn, cursor):
        _require_owned(cursor, business_id, owner_user_id)
        cursor.execute(
            "SELECT DISTINCT ON (a.actor_user_id) a.actor_user_id AS user_id, "
            "COALESCE(a.actor_name, a.actor_username) AS name, a.actor_role AS role "
            "FROM business_audit_log a WHERE a.business_id=%s AND a.actor_user_id IS NOT NULL "
            "ORDER BY a.actor_user_id, a.created_at DESC", (business_id,))
        return sorted((dict(r) for r in cursor.fetchall()), key=lambda r: (r["role"] != "owner", (r["name"] or "").lower()))


# ── plain language ───────────────────────────────────────────────────────────

def money(v):
    try:
        return f"\u20A6{Decimal(str(v)):,.2f}"
    except Exception:
        return str(v)


def local_time(when, now=None):
    now = (now or datetime.now(BUSINESS_TZ)).astimezone(BUSINESS_TZ)
    local = when.astimezone(BUSINESS_TZ) if when.tzinfo else when.replace(tzinfo=BUSINESS_TZ)
    clock = local.strftime("%I:%M %p").lstrip("0")
    days = (now.date() - local.date()).days
    if days == 0:
        return f"Today, {clock}"
    if days == 1:
        return f"Yesterday, {clock}"
    return f"{local.day} {local.strftime('%b %Y')}, {clock}"


def who(row, viewer_user_id=None):
    name = row["actor_name"] or row["actor_username"] or "Someone"
    if viewer_user_id is not None and row["actor_user_id"] == viewer_user_id:
        name = "You"
    role = perms.ROLE_LABELS.get(row["actor_role"], "")
    return name, role


def _perm_names(keys):
    return ", ".join(perms.CATALOGUE[k].label for k in (keys or []) if k in perms.CATALOGUE)


def describe(row, viewer_user_id=None):
    """(headline, [detail lines]) in plain words, e.g. ("Ngozi Okafor recorded a sale (Sale #12)", ["Total ₦2,000.00 ..."])."""
    name, _role = who(row, viewer_user_id)
    action, d, ref = row["action"], (row["detail"] or {}), row["reference"]
    verb = ACTIONS.get(action, ("", action))[1]
    tail = f" ({ref})" if ref else ""
    lines = []
    if action == "sale.create":
        lines = [f"Total {money(d.get('total_amount'))}; paid at the time {money(d.get('amount_paid'))}."]
    elif action in ("payment.receive", "payment.reverse"):
        amt = abs(Decimal(str(d.get("amount") or 0)))
        lines = [f"{money(amt)}" + (f" by {d['method']}" if d.get("method") else "") + "."]
    elif action == "return.create":
        lines = [f"Value {money(d.get('return_value'))}; refunded {money(d.get('refund_amount'))}"
                 + (f" by {d['refund_method']}" if d.get("refund_method") else "")
                 + f"; customer's debt reduced by {money(d.get('debt_reduction'))}."]
    elif action == "stock.adjust":
        q = Decimal(str(d.get("quantity") or 0))
        lines = [f"{'Added' if q > 0 else 'Removed'} {abs(q):g} ({_MOVEMENT_LABELS.get(d.get('movement_type'), d.get('movement_type'))}); "
                 f"stock went from {Decimal(str(d.get('quantity_before'))):g} to {Decimal(str(d.get('quantity_after'))):g}."]
    elif action == "product.cost_set":
        lines = [f"New cost per unit: {money(d.get('unit_cost'))}."]
    elif action.startswith("product.") and d.get("name"):
        tail = f" \u201c{d['name']}\u201d" + tail
    elif action == "customer.phone_change":
        lines = ["A phone number was " + ("changed." if d.get("had_phone") else "added.")]
    elif action == "debt.write_off":
        lines = [f"{money(d.get('amount'))} \u2014 {d.get('reason_category')}."]
    elif action == "debt.recovery":
        lines = [f"{money(d.get('amount'))}" + (f" by {d['method']}" if d.get("method") else "") + "."]
    elif action == "treatment.status":
        lines = [f"From {d.get('from')} to {d.get('to')}."]
    elif action == "treatment.dispense":
        lines = [f"Quantity {Decimal(str(d.get('quantity') or 0)):g}."]
    elif action in ("treatment.payment", "treatment.payment_reverse"):
        lines = [f"{money(abs(Decimal(str(d.get('amount') or 0))))}" + (f" by {d['method']}" if d.get("method") else "") + "."]
    elif action == "settings.treatment_management":
        verb = "switched Treatment Management " + ("on" if d.get("enabled") else "off")
        tail = ""
    elif action.startswith("staff."):
        target = row.get("target_name")
        tail = f": {target}" if target else (f" ({ref})" if ref else "")
        if action == "staff.create":
            lines = [f"Role: {perms.ROLE_LABELS.get(d.get('role'), d.get('role'))}."]
        elif action == "staff.role_change":
            lines = [f"From {perms.ROLE_LABELS.get(d.get('role_before'), d.get('role_before'))} to "
                     f"{perms.ROLE_LABELS.get(d.get('role_after'), d.get('role_after'))}."]
        elif action == "staff.permissions_change":
            if d.get("added"):
                lines.append("Added: " + _perm_names(d["added"]) + ".")
            if d.get("removed"):
                lines.append("Removed: " + _perm_names(d["removed"]) + ".")
        elif action == "staff.details_update":
            changed = [x for x, k in (("name", "name_changed"), ("phone number", "number_changed")) if d.get(k)]
            lines = ["Changed: " + " and ".join(changed) + "."] if changed else []
        elif action == "staff.password_change":
            tail = ""
    return f"{name} {verb}{tail}", lines
