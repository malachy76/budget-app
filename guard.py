# guard.py — Phase 5D, Batch 3: permission enforcement in the SERVICE layer.
#
# Every public function in sales / inventory / customers / baddebt / treatments /
# returns / daily_report / reconcile / business that reads or changes business data
# is wrapped with @guarded("<permission>"). The check therefore happens where the work
# is done — not in a page, a button or a menu — so hiding a button or editing the
# browser can never grant anything.
#
# WHO is acting
# * The owner acts exactly as before: when the acting user IS the business owner
#   there is no extra work and no behaviour change (the function's own
#   ownership check still runs, as it always has).
# * Anyone else must be an ACTIVE staff member of exactly that business, holding the
#   needed permission. This is re-read from the database on EVERY call (never cached),
#   so deactivation, a changed role or a switched-off Treatment Management applies at
#   once.
# * The actor is found in this order:
#     1. the AMBIENT acting user — set by app.py for every staff session (set_acting()).
#        While it is set, EVERY guarded call is checked against that person, even if the
#        page code passes the owner's id or forgets to say who is acting. The page can
#        not widen it.
#     2. otherwise created_by_user_id (if the function has one and it differs from the owner)
#     3. otherwise the owner.
# * While an ambient staff actor is set, the created_by_user_id a caller passes MUST be that
#   same person. An action done by staff can never be recorded under the owner's name.
#
# Redaction: some reads are allowed but must not reveal money fields to a staff member who
# lacks the matching "see" permission (what a product COSTS, profit, what customers OWE).
# Those fields come back as None for them. The owner is never redacted.
#
# Nested calls: a guarded function that calls another guarded function (reconcile_business
# reading the credit summary, say) is authorised once at the outer call; the inner call is
# not re-checked and not redacted. The outer permission is what the person was granted.
#
# Known, deliberate limits
# * The check and the work use separate short database connections, so a deactivation that
#   lands in the few milliseconds between them is not caught for that one call. The very
#   next call is refused.
# * Reads have no "who" argument. They are protected for staff by the ambient actor above.
#   A direct Python call that sets no ambient actor and names no other user is, by
#   definition, the owner's own code (exactly as before Phase 5D).
import contextvars
import functools
import inspect

_acting = contextvars.ContextVar("budget_acting_user", default=None)
_inside = contextvars.ContextVar("budget_inside_guarded_call", default=False)


# ── the ambient acting user ──────────────────────────────────────────────────

def set_acting(user_id):
    """Declare that everything in this run is being done by this (staff) user."""
    _acting.set(user_id)


def clear_acting():
    _acting.set(None)


def current_actor():
    return _acting.get()


# ── the check ────────────────────────────────────────────────────────────────

def authorize(permissions, business_id, owner_user_id, created_by_user_id=None, any_of=False, cursor=None):
    """Raise unless the acting user may do this. Returns the staff AccessContext, or None when
    the owner is acting (nothing to redact).

    permissions  tuple of permission names; empty = any active member of the business.
    any_of       True: one of them is enough. False: all are needed."""
    import access                                   # imported late: access imports business, business imports this
    owner_id = access.parse_id(owner_user_id)
    ambient = _acting.get()

    if ambient is None:
        actor = created_by_user_id if created_by_user_id is not None else owner_user_id
        actor_id = access.parse_id(actor)
        if actor_id is not None and actor_id == owner_id:
            return None                              # the owner, exactly as before
    else:
        actor = ambient

    ctx = access.resolve_access(actor, business_id, cursor=cursor)
    if ctx is None or owner_id is None or ctx.owner_user_id != owner_id:
        raise access.NotAMember(access.MSG_NOT_A_MEMBER)
    if ambient is not None and created_by_user_id is not None \
            and access.parse_id(created_by_user_id) != access.parse_id(ambient):
        # someone is trying to record this staff member's action under another person's name
        raise access.MissingPermission(access.MSG_MISSING)
    if ctx.is_owner:
        return None
    if permissions:
        names = tuple(permissions)
        for p in names:
            if not _known(p):
                raise access.UnknownPermission(f"'{p}' is not a known permission.")
        held = [p in ctx.permissions for p in names]
        if not (any(held) if any_of else all(held)):
            raise access.MissingPermission(access.MSG_MISSING)
    return ctx


def _known(p):
    import permissions
    return permissions.is_valid_permission(p)


def _redact(result, ctx, redact):
    """Set money fields to None for a staff member who lacks the matching permission."""
    hidden = []
    for perm, fields in redact:
        if perm not in ctx.permissions:
            hidden.extend(fields)
    if not hidden:
        return result
    rows = result if isinstance(result, list) else [result]
    for row in rows:
        if isinstance(row, dict):
            for f in hidden:
                if f in row:
                    row[f] = None
    return result


# ── the decorator ────────────────────────────────────────────────────────────

def guarded(*permissions, any_of=False, redact=()):
    """Protect a service function. The function must take business_id and owner_user_id
    (and may take created_by_user_id). See the module docstring."""
    def deco(fn):
        sig = inspect.signature(fn)
        for needed in ("business_id", "owner_user_id"):
            if needed not in sig.parameters:
                raise TypeError(f"@guarded needs {fn.__name__}() to take '{needed}'")
        meta = {"permissions": tuple(permissions), "any_of": any_of, "redact": tuple(redact)}

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if _inside.get():                        # nested call: the outer call was already authorised
                return fn(*args, **kwargs)
            try:
                bound = sig.bind(*args, **kwargs).arguments
            except TypeError:
                return fn(*args, **kwargs)           # wrong arguments: let Python raise its normal error
            ctx = authorize(permissions, bound.get("business_id"), bound.get("owner_user_id"),
                            bound.get("created_by_user_id"), any_of=any_of)
            token = _inside.set(True)
            try:
                result = fn(*args, **kwargs)
            finally:
                _inside.reset(token)
            if ctx is not None and redact:
                result = _redact(result, ctx, redact)
            return result

        wrapper.__guard__ = meta
        return wrapper
    return deco
