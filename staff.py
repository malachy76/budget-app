# staff.py — Phase 5D, Batch 2: staff accounts, credentials, password changes,
# session revocation and deactivation.
#
# Who may do what
# * Every MANAGEMENT function here (create / list / edit / set role / set permissions /
#   deactivate / reactivate / reset password) requires the LEGITIMATE OWNER of the business.
#   That is re-checked from the database, inside the same transaction as the change, via
#   access.resolve_access(). A staff member — even a manager holding every permission
#   the owner can grant — is refused: manage_staff is owner-only and can never be granted.
#   So staff cannot promote themselves, change their own role or permissions, add other
#   staff, create an owner, or touch another business's staff.
# * Every member is looked up by (member id AND business id), so an owner can never
#   reach another business's staff by guessing an id.
# * staff_change_own_password() and get_staff_session_state() are the only functions a
#   staff member themself can call, and they only ever act on their own account.
#
# Credentials
# * A staff login is an ordinary `users` row (account_type = 'staff') so the existing
#   login, rate limiting, session tokens and cookies work unchanged. It has a unique
#   username and a bcrypt-hashed password. Plain-text passwords are never stored and are
#   never logged; a temporary password is returned to the caller ONCE, at creation or
#   reset, so the owner can hand it over.
# * The email on that row is an UNGUESSABLE INTERNAL PLACEHOLDER (staff-<random>@staff.invalid).
#   It exists only because users.email is NOT NULL UNIQUE. It is never returned by any
#   function in this module, and auth.py's email/SMS recovery flows ignore staff accounts.
# * A temporary password forces a change on the first login (users.must_change_password).
#   Until it is changed, access.resolve_access() returns no access.
# * Resetting a password, deactivating a member, or reactivating one all revoke every
#   existing session for that login, so a stolen or open session stops working at once.
#
# Return conventions follow the rest of the code base: expected problems (bad input, name
# taken ...) come back as (None/False, "message"); security refusals RAISE
# access.AccessDenied subclasses.

import re
import secrets
from datetime import datetime

import psycopg2

import access
import audit
import auth
import permissions as perms
from db import get_db

PLACEHOLDER_EMAIL_DOMAIN = "staff.invalid"
MAX_STAFF_PER_BUSINESS = 50
TEMP_PASSWORD_LENGTH = 12
MIN_NAME_LENGTH = 2
MAX_NAME_LENGTH = 80
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,29}")

_UPPER = "ABCDEFGHJKLMNPQRSTUVWXYZ"           # no I / O
_LOWER = "abcdefghijkmnpqrstuvwxyz"           # no l
_DIGITS = "23456789"                          # no 0 / 1
_SPECIAL = "@#$%&*?!"                         # all accepted by auth.validate_password
_ALL = _UPPER + _LOWER + _DIGITS + _SPECIAL

MSG_NOT_FOUND = "Staff member not found."


# ── small helpers ─────────────────────────────────────────────────────────────

def generate_temp_password(length=TEMP_PASSWORD_LENGTH):
    """A random, easy-to-read temporary password that satisfies the app's password rules."""
    length = max(length, 8)
    while True:
        chars = [secrets.choice(_UPPER), secrets.choice(_LOWER),
                 secrets.choice(_DIGITS), secrets.choice(_SPECIAL)]
        chars += [secrets.choice(_ALL) for _ in range(length - len(chars))]
        secrets.SystemRandom().shuffle(chars)
        candidate = "".join(chars)
        if auth.validate_password(candidate)[0]:
            return candidate


def make_placeholder_email():
    """Random, unguessable, undeliverable (.invalid is reserved by RFC 2606)."""
    return f"staff-{secrets.token_hex(12)}@{PLACEHOLDER_EMAIL_DOMAIN}"


def is_placeholder_email(email):
    return bool(email) and str(email).lower().endswith("@" + PLACEHOLDER_EMAIL_DOMAIN)


def clean_name(value):
    return " ".join(str(value or "").split())


def normalize_username(value):
    return str(value or "").strip().lower()


def suggest_username(full_name, business_name=""):
    """A starting point for the owner, e.g. 'ngozi.okafor'. Not guaranteed free."""
    words = re.findall(r"[a-z0-9]+", clean_name(full_name).lower())
    base = ".".join(words[:2]) or "staff"
    return base[:30]


def _check_name(full_name):
    name = clean_name(full_name)
    if len(name) < MIN_NAME_LENGTH:
        return None, "Please enter the staff member's full name."
    if len(name) > MAX_NAME_LENGTH:
        return None, f"The name is too long (maximum {MAX_NAME_LENGTH} characters)."
    return name, None


def _check_phone(phone):
    """Optional. Returns (normalized_or_None, error_or_None)."""
    raw = str(phone or "").strip()
    if not raw:
        return None, None
    if not auth.is_valid_phone(raw):
        return None, "Please enter a valid Nigerian phone number (e.g. 08012345678), or leave it blank."
    return auth.normalize_phone(raw), None


def _check_username(username):
    u = normalize_username(username)
    if not USERNAME_RE.fullmatch(u):
        return None, ("The login username must be 3 to 30 characters: lowercase letters, numbers, "
                      "dots, dashes or underscores, starting with a letter or number.")
    return u, None


def _check_temp_password(temp_password):
    """None -> generate one. A supplied one must meet the app's normal password rules."""
    if temp_password is None or temp_password == "":
        return generate_temp_password(), None
    ok, reason = auth.validate_password(temp_password)
    if not ok:
        return None, reason
    return temp_password, None


def _require_owner(cursor, actor_user_id, business_id):
    """The legitimate owner of this business, re-checked from the database in the caller's
    transaction. Anyone else — a stranger, another owner, staff of any role — is refused."""
    ctx = access.resolve_access(actor_user_id, business_id, cursor=cursor)
    if ctx is None:
        raise access.NotAMember(access.MSG_NOT_A_MEMBER)
    if not ctx.is_owner:
        raise access.MissingPermission(access.MSG_MISSING)
    return ctx


def _member_row(cursor, business_id, member_id, lock=False):
    """A member of THIS business (never another's), or None. lock=True takes a row lock so
    concurrent changes to the same member are serialised."""
    mid = access.parse_id(member_id)
    if mid is None:
        return None
    cursor.execute(
        "SELECT bm.id, bm.business_id, bm.user_id, bm.role, bm.full_name, bm.phone, bm.status, "
        "bm.last_access_at, bm.created_at, bm.deactivated_at, u.username, u.must_change_password "
        "FROM business_members bm JOIN users u ON u.id = bm.user_id "
        "WHERE bm.id=%s AND bm.business_id=%s" + (" FOR UPDATE OF bm" if lock else ""),
        (mid, business_id),
    )
    return cursor.fetchone()


def _stored_permissions(cursor, member_id, business_id):
    cursor.execute(
        "SELECT permission FROM business_member_permissions WHERE member_id=%s AND business_id=%s",
        (member_id, business_id),
    )
    return {r["permission"] for r in cursor.fetchall()}


def _write_permissions(cursor, member_id, business_id, wanted, granted_by):
    """Make the member's permission rows equal `wanted`. Returns (added, removed) sorted lists."""
    current = _stored_permissions(cursor, member_id, business_id)
    added, removed = sorted(set(wanted) - current), sorted(current - set(wanted))
    if removed:
        cursor.execute(
            "DELETE FROM business_member_permissions WHERE member_id=%s AND business_id=%s "
            "AND permission = ANY(%s)", (member_id, business_id, removed))
    for p in added:
        cursor.execute(
            "INSERT INTO business_member_permissions (member_id, business_id, permission, granted_by) "
            "VALUES (%s,%s,%s,%s)", (member_id, business_id, p, granted_by))
    return added, removed


def revoke_user_sessions(cursor, user_id, keep_token=None):
    """Delete this login's session tokens (all of them, or all except the raw `keep_token`).
    Returns how many were removed. Runs in the caller's transaction."""
    if keep_token:
        cursor.execute("DELETE FROM session_tokens WHERE user_id=%s AND token <> %s",
                       (user_id, auth._hash_token(keep_token)))
    else:
        cursor.execute("DELETE FROM session_tokens WHERE user_id=%s", (user_id,))
    return cursor.rowcount


def _set_password(cursor, user_id, password, must_change):
    cursor.execute(
        "UPDATE users SET password=%s, must_change_password=%s WHERE id=%s AND account_type='staff'",
        (psycopg2.Binary(auth.hash_password(password)), bool(must_change), user_id))
    return cursor.rowcount == 1


def _public(row):
    """The owner-facing view of a member. Deliberately has NO email and NO password data."""
    return {
        "member_id": row["id"], "user_id": row["user_id"], "username": row["username"],
        "full_name": row["full_name"], "phone": row["phone"], "role": row["role"],
        "status": row["status"], "is_active": row["status"] == "active",
        "must_change_password": bool(row["must_change_password"]),
        "last_access_at": row["last_access_at"], "created_at": row["created_at"],
        "deactivated_at": row["deactivated_at"],
    }


# ── owner: create ─────────────────────────────────────────────────────────────

def create_staff(actor_user_id, business_id, full_name, phone, role, username,
                 temp_password=None, permissions=None):
    """Create a staff login + membership + explicit permissions. OWNER ONLY.

    role         one of manager / cashier / employee ('owner' is refused)
    permissions  None -> copy the role's template; otherwise exactly these (validated)
    temp_password None -> a random one is generated

    Returns ({member_id, user_id, username, full_name, role, temp_password}, message) or
    (None, message). The temporary password is only ever returned here — show it once."""
    name, err = _check_name(full_name)
    if err:
        return None, err
    phone_n, err = _check_phone(phone)
    if err:
        return None, err
    if role not in perms.STAFF_ROLES:
        return None, "Please choose a role: Manager, Cashier or Employee."
    uname, err = _check_username(username)
    if err:
        return None, err
    password, err = _check_temp_password(temp_password)
    if err:
        return None, err
    try:
        wanted = perms.template_for_role(role) if permissions is None else perms.validate_grantable(permissions)
    except perms.CatalogueError as e:
        return None, str(e)

    try:
        with get_db() as (conn, cursor):
            _require_owner(cursor, actor_user_id, business_id)
            cursor.execute("SELECT COUNT(*) AS n FROM business_members WHERE business_id=%s", (business_id,))
            if cursor.fetchone()["n"] >= MAX_STAFF_PER_BUSINESS:
                return None, f"A business can have at most {MAX_STAFF_PER_BUSINESS} staff accounts."
            cursor.execute("SELECT 1 FROM users WHERE lower(username)=%s", (uname,))
            if cursor.fetchone():
                return None, "That login username is already taken. Please choose another."
            cursor.execute(
                "INSERT INTO users (surname, other_names, email, username, password, email_verified, "
                "role, account_type, must_change_password, created_at) "
                "VALUES (%s,%s,%s,%s,%s,1,'user','staff',TRUE,%s) RETURNING id",
                (name, "", make_placeholder_email(), uname, psycopg2.Binary(auth.hash_password(password)),
                 datetime.now().date()))
            user_id = cursor.fetchone()["id"]
            cursor.execute(
                "INSERT INTO business_members (business_id, user_id, role, full_name, phone, created_by) "
                "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                (business_id, user_id, role, name, phone_n, actor_user_id))
            member_id = cursor.fetchone()["id"]
            _write_permissions(cursor, member_id, business_id, wanted, actor_user_id)
            audit.record(cursor, business_id, actor_user_id, "staff.create", "staff", member_id,
                         f"Staff #{member_id}", {"role": role, "permissions": sorted(wanted)})
    except psycopg2.errors.UniqueViolation:
        return None, "That login username is already taken. Please choose another."
    return ({"member_id": member_id, "user_id": user_id, "username": uname, "full_name": name,
             "role": role, "temp_password": password},
            "Staff account created. Give them the temporary password — they must change it when they first sign in.")


# ── owner: read ───────────────────────────────────────────────────────────────

def list_staff(actor_user_id, business_id):
    """All staff of this business (active first). OWNER ONLY. No emails, no password data."""
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        cursor.execute(
            "SELECT bm.id, bm.business_id, bm.user_id, bm.role, bm.full_name, bm.phone, bm.status, "
            "bm.last_access_at, bm.created_at, bm.deactivated_at, u.username, u.must_change_password, "
            "(SELECT COUNT(*) FROM business_member_permissions p WHERE p.member_id = bm.id) AS permission_count "
            "FROM business_members bm JOIN users u ON u.id = bm.user_id "
            "WHERE bm.business_id=%s ORDER BY (bm.status = 'active') DESC, lower(bm.full_name), bm.id",
            (business_id,))
        return [dict(_public(r), permission_count=r["permission_count"]) for r in cursor.fetchall()]


def get_staff(actor_user_id, business_id, member_id):
    """One member with their stored and effective permissions, or None. OWNER ONLY."""
    with get_db() as (conn, cursor):
        ctx = _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id)
        if row is None:
            return None
        stored = _stored_permissions(cursor, row["id"], business_id)
        out = _public(row)
        out["permissions"] = sorted(p for p in stored if p in perms.GRANTABLE_PERMISSIONS)
        out["effective_permissions"] = sorted(perms.effective_permissions(stored, ctx.treatment_enabled))
        return out


# ── owner: change ─────────────────────────────────────────────────────────────

def update_staff_details(actor_user_id, business_id, member_id, full_name, phone):
    """Change a member's name and phone. OWNER ONLY."""
    name, err = _check_name(full_name)
    if err:
        return False, err
    phone_n, err = _check_phone(phone)
    if err:
        return False, err
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return False, MSG_NOT_FOUND
        cursor.execute("UPDATE business_members SET full_name=%s, phone=%s, updated_at=NOW() WHERE id=%s",
                       (name, phone_n, row["id"]))
        name_changed, number_changed = row["full_name"] != name, (row["phone"] or None) != phone_n
        if name_changed or number_changed:
            audit.record(cursor, business_id, actor_user_id, "staff.details_update", "staff", row["id"],
                         f"Staff #{row['id']}", {"name_changed": name_changed, "number_changed": number_changed})
    return True, "Details updated."


def set_staff_role(actor_user_id, business_id, member_id, role, keep_permissions=False):
    """Change a member's role. OWNER ONLY. 'owner' is never a valid role here.
    keep_permissions=False (default) re-applies the new role's template; True changes only the label.
    Returns ({role_before, role_after, added, removed}, message) or (None, message)."""
    if role not in perms.STAFF_ROLES:
        return None, "Please choose a role: Manager, Cashier or Employee."
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return None, MSG_NOT_FOUND
        added, removed = [], []
        if not keep_permissions:
            added, removed = _write_permissions(cursor, row["id"], business_id,
                                                perms.template_for_role(role), actor_user_id)
        cursor.execute("UPDATE business_members SET role=%s, updated_at=NOW() WHERE id=%s", (role, row["id"]))
        if row["role"] != role or added or removed:
            audit.record(cursor, business_id, actor_user_id, "staff.role_change", "staff", row["id"],
                         f"Staff #{row['id']}", {"role_before": row["role"], "role_after": role,
                                                 "permissions_reset": not keep_permissions,
                                                 "added": added, "removed": removed})
    return ({"role_before": row["role"], "role_after": role, "added": added, "removed": removed},
            "Role updated.")


def set_staff_permissions(actor_user_id, business_id, member_id, permissions):
    """Replace a member's permissions with exactly this set. OWNER ONLY. Unknown and owner-only
    permissions are refused. Returns ({added, removed}, message) or (None, message)."""
    try:
        wanted = perms.validate_grantable(permissions)
    except perms.CatalogueError as e:
        return None, str(e)
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return None, MSG_NOT_FOUND
        added, removed = _write_permissions(cursor, row["id"], business_id, wanted, actor_user_id)
        cursor.execute("UPDATE business_members SET updated_at=NOW() WHERE id=%s", (row["id"],))
        if added or removed:
            audit.record(cursor, business_id, actor_user_id, "staff.permissions_change", "staff", row["id"],
                         f"Staff #{row['id']}", {"added": added, "removed": removed})
    return {"added": added, "removed": removed}, "Permissions updated."


def deactivate_staff(actor_user_id, business_id, member_id):
    """Switch a member off. OWNER ONLY. Takes effect at once: every existing session for this
    login is deleted in the same transaction. Safe to repeat. Returns (ok, message)."""
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return False, MSG_NOT_FOUND
        was_active = row["status"] == "active"
        if was_active:
            cursor.execute(
                "UPDATE business_members SET status='inactive', deactivated_at=NOW(), deactivated_by=%s, "
                "updated_at=NOW() WHERE id=%s", (actor_user_id, row["id"]))
        revoked = revoke_user_sessions(cursor, row["user_id"])          # also on a repeat call
        if was_active:                                                  # a repeat call changes nothing, so it records nothing
            audit.record(cursor, business_id, actor_user_id, "staff.deactivate", "staff", row["id"],
                         f"Staff #{row['id']}", {"sessions_revoked": revoked})
    return True, "Access switched off. They have been signed out everywhere."


def reactivate_staff(actor_user_id, business_id, member_id, temp_password=None):
    """Switch a member back on. OWNER ONLY. For safety the old password is NOT revived: a new
    temporary password is issued and must be changed at the next sign-in.
    Returns ({username, temp_password}, message) or (None, message)."""
    password, err = _check_temp_password(temp_password)
    if err:
        return None, err
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return None, MSG_NOT_FOUND
        if row["status"] == "active":
            return None, "This person already has access."
        cursor.execute(
            "UPDATE business_members SET status='active', deactivated_at=NULL, deactivated_by=NULL, "
            "updated_at=NOW() WHERE id=%s", (row["id"],))
        _set_password(cursor, row["user_id"], password, must_change=True)
        revoke_user_sessions(cursor, row["user_id"])
        audit.record(cursor, business_id, actor_user_id, "staff.reactivate", "staff", row["id"],
                     f"Staff #{row['id']}", {"forced_change": True})
    return ({"username": row["username"], "temp_password": password},
            "Access switched back on with a new temporary password. They must change it when they sign in.")


def reset_staff_password(actor_user_id, business_id, member_id, temp_password=None):
    """Issue a new temporary password. OWNER ONLY. The old password stops working, the person
    must choose their own at the next sign-in, and every existing session is revoked.
    Returns ({username, temp_password}, message) or (None, message)."""
    password, err = _check_temp_password(temp_password)
    if err:
        return None, err
    with get_db() as (conn, cursor):
        _require_owner(cursor, actor_user_id, business_id)
        row = _member_row(cursor, business_id, member_id, lock=True)
        if row is None:
            return None, MSG_NOT_FOUND
        _set_password(cursor, row["user_id"], password, must_change=True)
        revoked = revoke_user_sessions(cursor, row["user_id"])
        audit.record(cursor, business_id, actor_user_id, "staff.password_reset", "staff", row["id"],
                     f"Staff #{row['id']}", {"sessions_revoked": revoked, "forced_change": True})
    return ({"username": row["username"], "temp_password": password},
            "Password reset. Give them the new temporary password — they must change it at their next sign-in.")


# ── the staff member themself ─────────────────────────────────────────────────

def staff_change_own_password(user_id, current_password, new_password, keep_token=None):
    """A staff member changes THEIR OWN password (also clears the forced-change flag).
    Rate limited. All other sessions are revoked; pass the raw `keep_token` of the session
    they are using to keep that one signed in. Returns (ok, message)."""
    uid = access.parse_id(user_id)
    if uid is None:
        return False, "Could not change the password."
    if not auth._check_rate_limit(f"staff_pw_change:{uid}", "staff_pw_change", max_attempts=5, window_minutes=15):
        return False, "Too many attempts. Please wait 15 minutes and try again."
    current_password, new_password = current_password or "", new_password or ""
    with get_db() as (conn, cursor):
        cursor.execute(
            "SELECT u.id, u.username, u.password, bm.id AS member_id, bm.business_id "
            "FROM users u JOIN business_members bm ON bm.user_id = u.id "
            "WHERE u.id=%s AND u.account_type='staff' AND bm.status='active' FOR UPDATE OF u", (uid,))
        row = cursor.fetchone()
        if row is None:
            return False, "This account cannot change its password here."
        if not auth.check_password(current_password, row["password"]):
            return False, "Your current password is not correct."
        ok, reason = auth.validate_password(new_password)
        if not ok:
            return False, reason
        if new_password == current_password:
            return False, "Please choose a password that is different from your current one."
        if new_password.lower() == (row["username"] or "").lower():
            return False, "Your password cannot be the same as your username."
        _set_password(cursor, uid, new_password, must_change=False)
        revoked = revoke_user_sessions(cursor, uid, keep_token=keep_token)
        audit.record(cursor, row["business_id"], uid, "staff.password_change", "staff", row["member_id"],
                     f"Staff #{row['member_id']}", {"other_sessions_revoked": revoked})
    return True, "Password changed."


def get_staff_session_state(user_id):
    """What a logged-in user is, from the database, every time (no caching) — used to gate a
    staff session on every page load. Returns None for an ordinary (non-staff) account, else:
      {"state": "active" | "must_change_password" | "deactivated" | "no_access",
       user_id, username, full_name, role, business_id, business_name, treatment_enabled,
       permissions}
    'deactivated' / 'no_access' mean the session must be ended. Permissions are only filled in
    for 'active'. Never contains an email."""
    uid = access.parse_id(user_id)
    if uid is None:
        return None
    with get_db() as (conn, cursor):
        cursor.execute("SELECT id, username, account_type, must_change_password FROM users WHERE id=%s", (uid,))
        u = cursor.fetchone()
        if u is None or u["account_type"] != "staff":
            return None
        cursor.execute(
            "SELECT bm.id AS member_id, bm.business_id, bm.role, bm.full_name, bm.status, b.business_name "
            "FROM business_members bm JOIN businesses b ON b.id = bm.business_id WHERE bm.user_id=%s", (uid,))
        m = cursor.fetchone()
        base = {"user_id": uid, "username": u["username"], "full_name": None, "role": None,
                "business_id": None, "business_name": None, "treatment_enabled": False,
                "permissions": frozenset()}
        if m is None:
            return dict(base, state="no_access")
        base.update(full_name=m["full_name"], role=m["role"], business_id=m["business_id"],
                    business_name=m["business_name"])
        if m["status"] != "active":
            return dict(base, state="deactivated")
        ctx = access.resolve_access(uid, m["business_id"], cursor=cursor, allow_pending_password_change=True)
        if ctx is None:
            return dict(base, state="no_access")
        base.update(treatment_enabled=ctx.treatment_enabled)
        if u["must_change_password"]:
            return dict(base, state="must_change_password")
        return dict(base, state="active", permissions=ctx.permissions)
