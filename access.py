# access.py — Phase 5D: who may do what in which business (enforced from the database).
#
# This module is the single place that answers "may THIS logged-in user do THIS in
# THAT business?". It is deliberately small, has no Streamlit dependency, and
# FAILS CLOSED: any doubt means "no access".
#
# What it guarantees
# * Nothing is taken on trust from the browser. A business id from session_state or a
#   form is only ever a CLAIM; resolve_access() re-checks it against the database
#   every single time it is called.
# * The OWNER of a business is whoever businesses.owner_user_id says (and whose
#   account_type is 'user'). Owners are never read from, or copied into, the staff
#   tables, so an existing owner can never be demoted by this phase.
# * STAFF get access only through an ACTIVE business_members row for exactly that
#   business, on an account_type = 'staff' user, who is not waiting to change a
#   temporary password. Deactivate the row and the very next call returns no access —
#   there is no cached copy to expire.
# * A staff member's permissions are their explicit rows, filtered again here:
#   unknown names, owner-only permissions and (while Treatment Management is off)
#   treatment permissions are dropped even if a row for them exists.
#
# Batch 1 adds only this foundation. Wiring it into pages and the financial service
# functions comes in later batches; until then nothing in the app calls it, so no
# existing behaviour changes.

import math
import re
from dataclasses import dataclass

from business import _TM_ENABLED_SQL
from db import get_db
import permissions as perms


class AccessDenied(Exception):
    """Base class. The message is safe to show to the person."""


class NotAMember(AccessDenied):
    """The user has no active access to this business (or it does not exist).
    Deliberately the same answer for 'no such business' and 'not yours', so a staff
    member cannot use it to discover other businesses."""


class MissingPermission(AccessDenied):
    """The user belongs to the business but is not allowed to do this."""


class UnknownPermission(ValueError):
    """A permission name that is not in the catalogue — a programming error, never silently allowed."""


MSG_NOT_A_MEMBER = "You do not have access to this business."
MSG_MISSING = "You do not have permission to do this. Please ask the business owner."

# last_access_at is only rewritten when it is older than this, so browsing does not write on every rerun.
LAST_ACCESS_THROTTLE_MINUTES = 5


@dataclass(frozen=True)
class AccessContext:
    user_id: int
    business_id: int
    owner_user_id: int          # the REAL owner — what the existing service functions expect
    role: str                   # 'owner' | 'manager' | 'cashier' | 'employee'
    member_id: object           # business_members.id for staff, None for the owner
    username: str
    full_name: str
    permissions: frozenset
    treatment_enabled: bool

    @property
    def is_owner(self):
        return self.role == perms.OWNER

    @property
    def is_staff(self):
        return not self.is_owner

    def can(self, permission):
        _check_name(permission)
        return permission in self.permissions

    def can_any(self, *permissions):
        return any(self.can(p) for p in permissions)

    def require(self, permission):
        if not self.can(permission):
            raise MissingPermission(MSG_MISSING)
        return self


def _check_name(permission):
    if not perms.is_valid_permission(permission):
        raise UnknownPermission(f"'{permission}' is not a known permission.")


_MAX_ID = 2147483647                       # PostgreSQL INTEGER ceiling: anything larger cannot be a real id
_DIGITS_ONLY = re.compile(r"[0-9]+")


def _as_int(value):
    """STRICT id check. Returns a positive int id, or None for anything that is not one.

    Accepted : real ints; whole-number floats (12.0); strings made only of digits ("12").
    Rejected : bool, None, non-whole floats (12.9 is NOT quietly turned into 12), nan/inf,
               signs / spaces / underscores / other text in a string, bytes, lists, Decimals,
               zero, negatives, and anything above PostgreSQL's INTEGER ceiling (which would
               otherwise surface as a database error instead of a plain 'no access').
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, float):
        if not math.isfinite(value) or value != math.floor(value):
            return None
        n = int(value)
    elif isinstance(value, str):
        if _DIGITS_ONLY.fullmatch(value) is None:
            return None
        n = int(value)
    else:
        return None
    return n if 1 <= n <= _MAX_ID else None


parse_id = _as_int                           # public name for other modules (staff.py)


def _display_name(row):
    name = f"{row.get('surname') or ''} {row.get('other_names') or ''}".strip()
    return name or row.get("username") or ""


# ── Resolution ────────────────────────────────────────────────────────────────

def _resolve(cursor, user_id, business_id, allow_pending_password_change=False):
    user_id, business_id = _as_int(user_id), _as_int(business_id)
    if user_id is None or business_id is None:
        return None

    # 1) Owner: the business must be owned by this user, and they must be an ordinary
    #    (non-staff) account.
    cursor.execute(
        "SELECT b.id, b.owner_user_id, u.username, u.surname, u.other_names, "
        + _TM_ENABLED_SQL +
        " FROM businesses b JOIN users u ON u.id = b.owner_user_id "
        "WHERE b.id=%s AND b.owner_user_id=%s AND u.account_type = 'user'",
        (business_id, user_id),
    )
    row = cursor.fetchone()
    if row is not None:
        tm = bool(row["treatment_management_enabled"])
        return AccessContext(
            user_id=user_id, business_id=business_id, owner_user_id=row["owner_user_id"],
            role=perms.OWNER, member_id=None, username=row["username"],
            full_name=_display_name(row), permissions=perms.owner_permissions(tm),
            treatment_enabled=tm,
        )

    # 2) Staff: an ACTIVE membership of exactly this business.
    cursor.execute(
        "SELECT bm.id AS member_id, bm.role, bm.full_name, u.username, u.must_change_password, "
        "b.owner_user_id, " + _TM_ENABLED_SQL +
        " FROM business_members bm "
        "JOIN users u ON u.id = bm.user_id "
        "JOIN businesses b ON b.id = bm.business_id "
        "WHERE bm.business_id=%s AND bm.user_id=%s AND bm.status = 'active' "
        "AND u.account_type = 'staff'",
        (business_id, user_id),
    )
    m = cursor.fetchone()
    if m is None:
        return None
    if m["must_change_password"] and not allow_pending_password_change:
        return None
    if not perms.is_valid_staff_role(m["role"]):
        return None
    cursor.execute(
        "SELECT permission FROM business_member_permissions WHERE member_id=%s AND business_id=%s",
        (m["member_id"], business_id),
    )
    granted = [r["permission"] for r in cursor.fetchall()]
    tm = bool(m["treatment_management_enabled"])
    return AccessContext(
        user_id=user_id, business_id=business_id, owner_user_id=m["owner_user_id"],
        role=m["role"], member_id=m["member_id"], username=m["username"],
        full_name=m["full_name"], permissions=perms.effective_permissions(granted, tm),
        treatment_enabled=tm,
    )


def resolve_access(user_id, business_id, cursor=None, allow_pending_password_change=False):
    """The user's access to this business, or None. Pass `cursor` to run inside the
    caller's transaction (so a later financial write and its permission check see the
    same database state)."""
    if cursor is not None:
        return _resolve(cursor, user_id, business_id, allow_pending_password_change)
    with get_db() as (conn, cur):
        return _resolve(cur, user_id, business_id, allow_pending_password_change)


def require_access(user_id, business_id, cursor=None):
    ctx = resolve_access(user_id, business_id, cursor=cursor)
    if ctx is None:
        raise NotAMember(MSG_NOT_A_MEMBER)
    return ctx


def require_permission(user_id, business_id, permission, cursor=None):
    """Return the AccessContext if the user may do `permission` in this business;
    otherwise raise NotAMember / MissingPermission."""
    _check_name(permission)
    return require_access(user_id, business_id, cursor=cursor).require(permission)


def has_permission(user_id, business_id, permission, cursor=None):
    _check_name(permission)
    ctx = resolve_access(user_id, business_id, cursor=cursor)
    return bool(ctx and permission in ctx.permissions)


def effective_owner_id(user_id, business_id, cursor=None):
    """The real owner's user id for a business this user may access — the value the
    existing service functions take as owner_user_id. Raises NotAMember otherwise."""
    return require_access(user_id, business_id, cursor=cursor).owner_user_id


# ── Which businesses can this person open? ────────────────────────────────────

def get_accessible_businesses(user_id):
    """Businesses this user owns, plus the one they work in if they are active staff.
    Each item: {id, business_name, business_type, role, treatment_management_enabled}."""
    user_id = _as_int(user_id)
    if user_id is None:
        return []
    with get_db() as (conn, cursor):
        cursor.execute(
            "SELECT b.id, b.business_name, b.business_type, " + _TM_ENABLED_SQL +
            " FROM businesses b JOIN users u ON u.id = b.owner_user_id "
            "WHERE b.owner_user_id=%s AND u.account_type = 'user' "
            "ORDER BY b.created_at DESC, b.id DESC",
            (user_id,),
        )
        owned = [dict(r, role=perms.OWNER) for r in cursor.fetchall()]
        cursor.execute(
            "SELECT b.id, b.business_name, b.business_type, bm.role, " + _TM_ENABLED_SQL +
            " FROM business_members bm "
            "JOIN users u ON u.id = bm.user_id "
            "JOIN businesses b ON b.id = bm.business_id "
            "WHERE bm.user_id=%s AND bm.status = 'active' AND u.account_type = 'staff' "
            "AND u.must_change_password = FALSE",
            (user_id,),
        )
        worked = [dict(r) for r in cursor.fetchall()]
    return owned + worked


# ── "Last accessed" for the Staff Management screen ───────────────────────────

def touch_last_access(user_id, business_id):
    """Record that this staff member just used the business. Throttled so ordinary
    browsing does not write on every rerun. Only ever touches an ACTIVE member's own
    row. Returns True if a row was updated."""
    user_id, business_id = _as_int(user_id), _as_int(business_id)
    if user_id is None or business_id is None:
        return False
    with get_db() as (conn, cursor):
        cursor.execute(
            "UPDATE business_members SET last_access_at = NOW() "
            "WHERE business_id=%s AND user_id=%s AND status = 'active' "
            "AND (last_access_at IS NULL OR last_access_at < NOW() - (%s || ' minutes')::interval)",
            (business_id, user_id, str(LAST_ACCESS_THROTTLE_MINUTES)),
        )
        return cursor.rowcount > 0
