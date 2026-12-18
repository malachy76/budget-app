# permissions.py — Phase 5D: the permission catalogue and the role templates.
#
# Pure data + tiny pure functions: no streamlit, no database. access.py enforces
# these; the Staff Management page (a later batch) renders them.
#
# Principles
# * One permission = one thing a person can see or do. Viewing a page never implies
#   being allowed to act on it, so "view" and "action" permissions are separate.
# * A ROLE is only a starting template. Assigning a role copies its permissions into
#   explicit per-person rows, which the owner can then tick or untick. Editing a
#   template here later never silently changes anyone's existing access.
# * OWNER is not a template: the owner of a business always has every permission,
#   derived from businesses.owner_user_id, never from a table row.
# * OWNER_ONLY permissions can never be held by staff, whatever a database row says.
# * Treatment permissions only mean anything while the business has Treatment
#   Management switched on (see TREATMENT_PERMISSIONS and access.py).

from collections import namedtuple

Permission = namedtuple(
    "Permission",
    "key label group kind description sensitive owner_only treatment requires",
)
# kind:       "view" | "action"
# sensitive:  touches money, cost, profit or customer debt — shown with extra care in the UI
# owner_only: can never be granted to staff
# treatment:  only applies when the business has Treatment Management enabled
# requires:   permissions that are normally needed for this one to be USEFUL. Used only
#             to warn the owner; it is never granted or enforced automatically.


def _p(key, label, group, kind, description, *, sensitive=False, owner_only=False,
       treatment=False, requires=()):
    return Permission(key, label, group, kind, description, sensitive, owner_only,
                      treatment, tuple(requires))


GROUPS = (
    "Overview", "Sales", "Returns & refunds", "Inventory", "Customers & debts",
    "Treatments", "Reports & money", "Business",
)

_CATALOGUE = (
    # ── Overview
    _p("view_dashboard", "See the business home screen", "Overview", "view",
       "Open the Business Home screen and its day-to-day overview."),

    # ── Sales
    _p("record_sales", "Record sales", "Sales", "action",
       "Ring up a sale and take the payment made at the time of sale.",
       sensitive=True, requires=("view_inventory",)),
    _p("view_sales", "View sales", "Sales", "view",
       "See the list and details of past sales."),

    # ── Returns & refunds
    _p("process_returns", "Process returns and refunds", "Returns & refunds", "action",
       "Take goods back, reduce a customer's balance and pay money back.",
       sensitive=True, requires=("view_sales",)),

    # ── Inventory
    _p("view_inventory", "View inventory", "Inventory", "view",
       "See products, selling prices and stock levels."),
    _p("view_cost_prices", "See what products cost", "Inventory", "view",
       "See purchase / cost prices and stock value.", sensitive=True,
       requires=("view_inventory",)),
    _p("add_products", "Add products", "Inventory", "action",
       "Create new products, including their opening stock.", sensitive=True,
       requires=("view_inventory",)),
    _p("edit_products", "Edit products", "Inventory", "action",
       "Change product names, categories, prices and thresholds.", sensitive=True,
       requires=("view_inventory",)),
    _p("set_product_cost", "Change a product's cost", "Inventory", "action",
       "State a product's current cost. This changes future profit figures.",
       sensitive=True, requires=("view_inventory", "view_cost_prices")),
    _p("adjust_stock", "Adjust stock", "Inventory", "action",
       "Record deliveries, damages, expiries and other stock changes.", sensitive=True,
       requires=("view_inventory",)),
    _p("delete_products", "Delete products", "Inventory", "action",
       "Remove a product from the business.", sensitive=True,
       requires=("view_inventory",)),

    # ── Customers & debts
    _p("view_customers", "View customers", "Customers & debts", "view",
       "See customer names and phone numbers."),
    _p("add_customers", "Add customers", "Customers & debts", "action",
       "Add a new customer or update a customer's phone number.",
       requires=("view_customers",)),
    _p("view_customer_debts", "View customer debts", "Customers & debts", "view",
       "See what each customer owes.", sensitive=True, requires=("view_customers",)),
    _p("receive_debt_payments", "Receive customer debt payments", "Customers & debts",
       "action", "Record money a customer pays towards what they owe.",
       sensitive=True, requires=("view_customers", "view_customer_debts")),
    _p("reverse_payments", "Reverse a payment", "Customers & debts", "action",
       "Cancel a payment that was recorded by mistake.", sensitive=True,
       requires=("view_customers", "view_customer_debts")),
    _p("view_bad_debts", "View bad debts", "Customers & debts", "view",
       "See written-off debts and recoveries.", sensitive=True),
    _p("manage_bad_debts", "Write off and recover bad debts", "Customers & debts",
       "action", "Write off a debt, undo a write-off, or record a recovery.",
       sensitive=True, requires=("view_bad_debts",)),

    # ── Treatments (only when Treatment Management is enabled for the business)
    _p("view_treatments", "View treatment records", "Treatments", "view",
       "See treatment records, medicines used and balances.", treatment=True),
    _p("record_treatments", "Record treatments", "Treatments", "action",
       "Create a treatment and change its status.", sensitive=True, treatment=True,
       requires=("view_treatments", "view_inventory")),
    _p("dispense_treatments", "Dispense treatment items", "Treatments", "action",
       "Record medicines or supplies given out, which reduces stock.",
       sensitive=True, treatment=True, requires=("view_treatments",)),
    _p("receive_treatment_payments", "Receive treatment payments", "Treatments",
       "action", "Record money paid towards a treatment bill.", sensitive=True,
       treatment=True, requires=("view_treatments",)),

    # ── Reports & money
    _p("view_daily_reports", "View daily reports", "Reports & money", "view",
       "Open the End-of-Day Summary."),
    _p("view_sales_totals", "See sales totals", "Reports & money", "view",
       "See how much has been sold and received.", sensitive=True),
    _p("view_profit", "See business profit", "Reports & money", "view",
       "See cost of goods, gross profit and margins.", sensitive=True),
    _p("view_expenses", "View expenses", "Reports & money", "view",
       "See business expenses.", sensitive=True),
    _p("view_financial_summaries", "View financial summaries", "Reports & money",
       "view", "See combined financial summaries and the records check.",
       sensitive=True),

    # ── Business (owner only)
    _p("manage_staff", "Manage staff", "Business", "action",
       "Add, edit, deactivate staff and change what they can do.",
       sensitive=True, owner_only=True),
    _p("manage_settings", "Manage business settings", "Business", "action",
       "Change business settings such as Treatment Management.",
       sensitive=True, owner_only=True),
    _p("view_audit_log", "View staff activity records", "Business", "view",
       "See who did what in the business.", sensitive=True, owner_only=True),
)

CATALOGUE = {p.key: p for p in _CATALOGUE}
ALL_PERMISSIONS = tuple(p.key for p in _CATALOGUE)
OWNER_ONLY_PERMISSIONS = frozenset(p.key for p in _CATALOGUE if p.owner_only)
TREATMENT_PERMISSIONS = frozenset(p.key for p in _CATALOGUE if p.treatment)
SENSITIVE_PERMISSIONS = frozenset(p.key for p in _CATALOGUE if p.sensitive)
GRANTABLE_PERMISSIONS = frozenset(ALL_PERMISSIONS) - OWNER_ONLY_PERMISSIONS

# ── Roles ─────────────────────────────────────────────────────────────────────
OWNER = "owner"
STAFF_ROLES = ("manager", "cashier", "employee")      # same list schema_5d.py allows
ROLES = (OWNER,) + STAFF_ROLES

ROLE_LABELS = {
    "owner": "Owner",
    "manager": "Manager",
    "cashier": "Cashier",
    "employee": "Employee",
}
ROLE_DESCRIPTIONS = {
    "owner": "Full control of the business.",
    "manager": "Runs daily operations: sales, stock, customers and returns. "
               "No profit figures, business settings or staff management unless you add them.",
    "cashier": "Records sales, receives payments and sees only what is needed to serve customers.",
    "employee": "Can do only what you tick for them. Starts with nothing.",
}

# Starting templates. Deliberately conservative: nothing here shows profit, cost prices,
# expenses, financial summaries, bad debts, or any owner-only function.
ROLE_TEMPLATES = {
    "manager": frozenset({
        "view_dashboard",
        "record_sales", "view_sales",
        "process_returns",
        "view_inventory", "add_products", "edit_products", "adjust_stock",
        "view_customers", "add_customers", "view_customer_debts", "receive_debt_payments",
        "view_daily_reports",
        "view_treatments", "record_treatments", "dispense_treatments",
        "receive_treatment_payments",
    }),
    "cashier": frozenset({
        "record_sales", "view_sales",
        "view_inventory",
        "view_customers", "add_customers", "view_customer_debts", "receive_debt_payments",
    }),
    "employee": frozenset(),
}


class CatalogueError(Exception):
    """Raised for an unknown permission or role name (a programming / data error)."""


def is_valid_permission(key):
    return key in CATALOGUE


def is_valid_staff_role(role):
    return role in STAFF_ROLES


def template_for_role(role):
    """The starting permissions for a staff role. 'owner' is not a template."""
    if role not in ROLE_TEMPLATES:
        raise CatalogueError(f"'{role}' is not a staff role.")
    return ROLE_TEMPLATES[role]


def validate_grantable(keys):
    """Return the keys as a frozenset, or raise if any is unknown or owner-only.
    This is the gate any code that GRANTS permissions to staff must pass through."""
    keys = frozenset(keys or ())
    unknown = sorted(k for k in keys if k not in CATALOGUE)
    if unknown:
        raise CatalogueError("Unknown permission: " + ", ".join(unknown))
    forbidden = sorted(k for k in keys if k in OWNER_ONLY_PERMISSIONS)
    if forbidden:
        raise CatalogueError("These can only be used by the owner: " + ", ".join(forbidden))
    return keys


def effective_permissions(granted, treatment_enabled):
    """What a STAFF member can really do: their stored grants, minus anything unknown,
    minus owner-only permissions (even if a row somehow exists), minus treatment
    permissions when the business has Treatment Management off."""
    out = set()
    for k in granted or ():
        if k not in GRANTABLE_PERMISSIONS:
            continue
        if k in TREATMENT_PERMISSIONS and not treatment_enabled:
            continue
        out.add(k)
    return frozenset(out)


def owner_permissions(treatment_enabled):
    """The owner has everything; treatment ones only exist while the feature is on."""
    return frozenset(
        k for k in ALL_PERMISSIONS
        if treatment_enabled or k not in TREATMENT_PERMISSIONS
    )


def missing_prerequisites(granted):
    """For the owner's screen: {permission: [prerequisites not ticked]}. Advisory only —
    nothing is granted or enforced from this."""
    granted = set(granted or ())
    out = {}
    for k in granted:
        p = CATALOGUE.get(k)
        if p is None:
            continue
        gaps = [r for r in p.requires if r not in granted]
        if gaps:
            out[k] = gaps
    return out


def grouped_catalogue(include_owner_only=False, treatment_enabled=True):
    """[(group, [Permission, ...]), ...] in display order, for the permission editor."""
    result = []
    for g in GROUPS:
        items = [
            p for p in _CATALOGUE
            if p.group == g
            and (include_owner_only or not p.owner_only)
            and (treatment_enabled or not p.treatment)
        ]
        if items:
            result.append((g, items))
    return result
