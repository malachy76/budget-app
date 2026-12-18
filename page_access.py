# page_access.py — Phase 5D, Batch 4: which business pages a person may open, and the
# per-page gate every business page runs first.
#
# This is a thin layer ON TOP of access.py (who may do what in which business) and
# guard.py (the service-layer enforcement). It adds no permission system of its own:
# the permission names are the catalogue's, and the real security boundary is still the
# guard in the service layer. What this module adds is USABILITY and defence in depth:
#
#   * PAGE_REQUIREMENTS   which permission(s) make each business page worth showing.
#   * allowed_pages()     the navigation for a person, from their ACTUAL stored permissions
#                         (never from their role name).
#   * require_page()      the gate each page calls first. It re-reads everything from the
#                         database on every run and ignores anything the browser or the
#                         session could have supplied:
#                           - the business of a STAFF member comes from their membership,
#                             never from session_state["active_business_id"];
#                           - an owner's business id (from the session) is verified as
#                             theirs by access.resolve_access();
#                           - a deactivated staff member, or one still on a temporary
#                             password, gets nothing;
#                           - a page the person has no permission for shows a plain
#                             "You do not have permission" message instead of its content;
#                           - a staff member is BOUND as the acting user for the service
#                             guard even if a page is called directly; an acting user that
#                             disagrees with the person asking is refused.
#   * can()               "may the current person do X on this page?" for showing or
#                         hiding buttons and fields. It never replaces the service guard.
#   * acting_user_id()    the user id to record as the actor: the bound staff member, or
#                         the owner when the owner is acting. Pages use it wherever they
#                         pass created_by_user_id.
#   * technical_details() error text for owners only; staff never see raw error text.
#
# The owner is never restricted here: an owner's context can open every page and can do
# everything the page offers, exactly as before Phase 5D.
import contextvars
from dataclasses import dataclass

import access
import guard
import permissions as perms
from db import get_db

MSG_NO_PERMISSION = "You do not have permission to access this feature."
MSG_NOT_ACTIVE = "Your access to this business is not active. Please contact the business owner."
MSG_NO_BUSINESS = "Select or create a business first, from Business Home."

HOME = "Business Home"
INVENTORY = "Products / Inventory"
SALES = "Sales / Point of Sale"
RETURNS = "Sales Returns"
CUSTOMERS = "Customers / Credit"
REPORT = "End-of-Day Summary"
BAD_DEBTS = "Bad Debts"
TREATMENTS = "Treatment Management"
STAFF_MGMT = "Staff Management"            # owner only: manage_staff can never be granted to staff
ACTIVITY = "Activity History"              # owner only: view_audit_log can never be granted to staff

# page -> permissions of which ONE is enough to open it (display order = menu order).
# Action buttons inside a page still need their own action permission.
PAGE_REQUIREMENTS = {
    HOME: ("view_dashboard",),
    INVENTORY: ("view_inventory",),
    SALES: ("record_sales",),
    RETURNS: ("process_returns", "view_sales"),
    CUSTOMERS: ("view_customers", "view_customer_debts"),
    REPORT: ("view_daily_reports",),
    BAD_DEBTS: ("view_bad_debts",),
    TREATMENTS: ("view_treatments",),
    STAFF_MGMT: ("manage_staff",),
    ACTIVITY: ("view_audit_log",),
}
PAGE_ORDER = tuple(PAGE_REQUIREMENTS)

for _page, _needs in PAGE_REQUIREMENTS.items():                 # the registry can only name real permissions
    for _p in _needs:
        assert perms.is_valid_permission(_p), (_page, _p)


def allowed_pages(permission_set):
    """The business pages a staff member may see, in menu order, from their effective permissions.
    (Treatment permissions are already removed from the set while Treatment Management is off.)"""
    held = set(permission_set or ())
    return [p for p, needs in PAGE_REQUIREMENTS.items() if any(n in held for n in needs)]


# ── the per-run context ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class PageContext:
    business_id: int
    owner_user_id: int          # what the service functions take as owner_user_id
    actor_user_id: int          # the person actually using the page
    role: str
    is_owner: bool
    permissions: frozenset
    treatment_enabled: bool

    def can(self, permission):
        if not perms.is_valid_permission(permission):
            raise access.UnknownPermission(f"'{permission}' is not a known permission.")
        return True if self.is_owner else permission in self.permissions

    def can_open(self, page):
        if self.is_owner:
            return True
        needs = PAGE_REQUIREMENTS.get(page)
        return bool(needs) and any(n in self.permissions for n in needs)


_PAGE_CTX = contextvars.ContextVar("budget_page_context", default=None)


def account_kind(user_id):
    """'staff', 'user' or None (no such account)."""
    uid = access.parse_id(user_id)
    if uid is None:
        return None
    with get_db() as (conn, cursor):
        cursor.execute("SELECT account_type FROM users WHERE id=%s", (uid,))
        row = cursor.fetchone()
    return row["account_type"] if row else None


def is_staff_user(user_id):
    return account_kind(user_id) == "staff"


def resolve_page_context(user_id, session_business_id=None):
    """Who is this and which business are they in — read fresh from the database.
    STAFF: the business is their own membership (session_business_id is ignored).
    OWNER: session_business_id must be a business they own. Returns None for anything else."""
    uid = access.parse_id(user_id)
    if uid is None:
        return None
    with get_db() as (conn, cursor):
        cursor.execute("SELECT account_type FROM users WHERE id=%s", (uid,))
        row = cursor.fetchone()
        if row is None:
            return None
        if row["account_type"] == "staff":
            cursor.execute("SELECT business_id FROM business_members WHERE user_id=%s AND status='active'", (uid,))
            m = cursor.fetchone()
            business_id = m["business_id"] if m else None
        else:
            business_id = access.parse_id(session_business_id)
        if business_id is None:
            return None
        ctx = access.resolve_access(uid, business_id, cursor=cursor)
    if ctx is None:
        return None
    return PageContext(
        business_id=ctx.business_id, owner_user_id=ctx.owner_user_id, actor_user_id=uid, role=ctx.role,
        is_owner=ctx.is_owner, permissions=ctx.permissions, treatment_enabled=ctx.treatment_enabled)


def bind_actor(ctx):
    """Make the service guard check everything in this run against the staff member who is using
    the page — even if the page was called directly rather than through the staff area.
    Raises if a DIFFERENT acting user is already bound (the binding cannot be overwritten)."""
    ambient = guard.current_actor()
    if ctx.is_owner:
        if ambient is not None and access.parse_id(ambient) != ctx.actor_user_id:
            raise access.MissingPermission(access.MSG_MISSING)
        return
    if ambient is None:
        guard.set_acting(ctx.actor_user_id)
    elif access.parse_id(ambient) != ctx.actor_user_id:
        raise access.MissingPermission(access.MSG_MISSING)


def require_page(user_id, page_name):
    """The gate every business page calls first. Shows the right message and returns None when
    the person may not be here; otherwise returns the PageContext (and remembers it for can())."""
    import streamlit as st
    _PAGE_CTX.set(None)
    uid = access.parse_id(user_id)
    ambient = guard.current_actor()
    if uid is None or (ambient is not None and access.parse_id(ambient) != uid):
        st.error(MSG_NO_PERMISSION)                               # someone else's identity is bound to this run
        return None
    ctx = resolve_page_context(uid, st.session_state.get("active_business_id"))
    if ctx is None:
        if account_kind(uid) == "staff":
            st.warning(MSG_NOT_ACTIVE)
        else:
            st.info(MSG_NO_BUSINESS)
        return None
    try:
        bind_actor(ctx)
    except access.AccessDenied:
        st.error(MSG_NO_PERMISSION)
        return None
    if not ctx.can_open(page_name):
        st.warning(MSG_NO_PERMISSION)
        return None
    _PAGE_CTX.set(ctx)
    return ctx


def current_context():
    return _PAGE_CTX.get()


def can(permission):
    """May the person using this page do this? Fail-closed: False if no page gate has run."""
    ctx = _PAGE_CTX.get()
    return ctx.can(permission) if ctx is not None else False


def acting_user_id(owner_user_id):
    """The user id to record as the actor. A bound staff member wins over whatever the page holds;
    otherwise it is the owner acting on their own business."""
    ambient = guard.current_actor()
    return ambient if ambient is not None else owner_user_id


def technical_details(exc):
    """Show an error's technical text to the OWNER only. Staff get a plain message, never raw text;
    a permission refusal is explained in plain words for everyone."""
    import streamlit as st
    if isinstance(exc, access.MissingPermission):
        st.warning(MSG_NO_PERMISSION)
        return
    if isinstance(exc, access.AccessDenied):
        st.warning(MSG_NOT_ACTIVE)
        return
    ctx = _PAGE_CTX.get()
    if ctx is not None and not ctx.is_owner:
        return
    with st.expander("Technical details"):
        st.code(str(exc))


def friendly_denials(fn):
    """Decorator for a page function: a refusal from the service guard (permission changed or
    access switched off mid-click) becomes a friendly message, not a crash. Page state is kept."""
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except access.AccessDenied as e:
            import streamlit as st
            st.warning(MSG_NO_PERMISSION if isinstance(e, access.MissingPermission) else MSG_NOT_ACTIVE)
            return None
    return wrapper
