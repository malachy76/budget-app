# staff_ui.py — Phase 5D, Batch 5: plain-language helpers for the Staff Management screen.
#
# Pure functions (no Streamlit, no database) so they can be tested directly. The screen
# (_pages/business_staff.py) calls staff.py for every real action; nothing here grants,
# checks or stores anything.
from datetime import datetime
from zoneinfo import ZoneInfo

import page_access
import permissions as perms

BUSINESS_TZ = ZoneInfo("Africa/Lagos")
ROLE_CHOICES = tuple(perms.STAFF_ROLES)                       # manager, cashier, employee — never 'owner'


def role_label(role):
    return perms.ROLE_LABELS.get(role, str(role).title())


def status_info(member):
    """(key, plain-language label) for a staff row from staff.list_staff / get_staff.
    key is 'inactive', 'pending' (still has to choose their own password) or 'active'."""
    if member.get("status") != "active":
        return "inactive", "Access switched off"
    if member.get("must_change_password"):
        return "pending", "Waiting to choose a password"
    return "active", "Active"


def last_access_text(when, now=None):
    """'Never signed in', 'Today, 3:05 PM', 'Yesterday, 9:12 AM' or '12 Nov 2026, 3:05 PM' (Lagos time)."""
    if when is None:
        return "Never signed in"
    now = (now or datetime.now(BUSINESS_TZ)).astimezone(BUSINESS_TZ)
    local = when.astimezone(BUSINESS_TZ) if when.tzinfo else when.replace(tzinfo=BUSINESS_TZ)
    clock = local.strftime("%I:%M %p").lstrip("0")
    days = (now.date() - local.date()).days
    if days == 0:
        return f"Today, {clock}"
    if days == 1:
        return f"Yesterday, {clock}"
    return f"{local.day} {local.strftime('%b %Y')}, {clock}"


def date_text(when):
    if when is None:
        return ""
    local = when.astimezone(BUSINESS_TZ) if when.tzinfo else when
    return f"{local.day} {local.strftime('%b %Y')}"


def visible_permission_keys(treatment_enabled):
    """The permission keys the editor shows: everything an owner may grant, and the treatment ones
    only while the business has Treatment Management switched on."""
    return {p.key for _, items in perms.grouped_catalogue(treatment_enabled=treatment_enabled) for p in items}


def merge_permissions(checked_visible, stored, treatment_enabled):
    """The full set to save. The owner only sees (and ticks) the VISIBLE permissions; anything stored
    that the editor did not show — treatment permissions while that feature is off — is kept, so
    saving never silently removes it."""
    visible = visible_permission_keys(treatment_enabled)
    kept = {k for k in (stored or ()) if k not in visible}
    return frozenset(kept | {k for k in (checked_visible or ()) if k in visible})


def pages_preview(permission_set, treatment_enabled):
    """The menu items a staff member with these permissions would see (what the owner is deciding)."""
    effective = perms.effective_permissions(permission_set, treatment_enabled)
    return page_access.allowed_pages(effective)


def advisory_lines(checked):
    """Gentle hints such as "'Receive customer debt payments' usually also needs: View customers".
    Advice only — nothing is added or blocked."""
    out = []
    for key, gaps in sorted(perms.missing_prerequisites(checked).items(), key=lambda kv: perms.ALL_PERMISSIONS.index(kv[0])):
        labels = [perms.CATALOGUE[g].label for g in gaps]
        out.append(f"\u201c{perms.CATALOGUE[key].label}\u201d usually also needs: {', '.join(labels)}.")
    return out


def describe_changes(diff):
    """A plain sentence for the result of set_staff_permissions: {'added': [...], 'removed': [...]}."""
    def names(keys):
        return ", ".join(perms.CATALOGUE[k].label for k in keys if k in perms.CATALOGUE)
    added, removed = diff.get("added") or [], diff.get("removed") or []
    if not added and not removed:
        return "Nothing changed."
    parts = []
    if added:
        parts.append(f"Added: {names(added)}.")
    if removed:
        parts.append(f"Removed: {names(removed)}.")
    return " ".join(parts)


def secret_headline(kind):
    return {
        "created": "Staff account created.",
        "reset": "Password reset.",
        "reactivated": "Access switched back on.",
    }.get(kind, "Done.")
