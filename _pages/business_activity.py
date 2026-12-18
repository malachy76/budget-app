# _pages/business_activity.py — Phase 5D, Batch 6: Activity History (OWNER ONLY).
#
# A plain list of important things done in the business and WHO did them — sales, payments,
# returns and refunds, stock changes, product deletions, customer debt actions, treatments, and
# staff-management changes. The records are written by the database in the same transaction as
# each action (see audit.py); this page only reads them. There is nothing here to edit, delete,
# export or download, and the records cannot be changed by anyone (a database trigger refuses).
#
# Security: only the legitimate owner can open it. view_audit_log is an owner-only permission that
# can never be granted to staff, the page gate and an explicit owner check refuse everyone else, and
# audit.get_activity() is itself guarded in the service layer. A staff member's business never comes
# from the session.
from datetime import datetime, time, timedelta

import streamlit as st

import access
import audit
import permissions as perms
from page_access import require_page, acting_user_id, technical_details, friendly_denials, ACTIVITY, MSG_NO_PERMISSION
from styles import render_page_header

_PAGE_SIZE = 25
_LIMIT = "_act_limit"
_SIG = "_act_sig"
_WHEN = ("Last 7 days", "Last 30 days", "Today", "All time")


def _since(label):
    """The start of the chosen period as a timezone-aware datetime (Lagos days), or None for all time."""
    now = datetime.now(audit.BUSINESS_TZ)
    start_today = datetime.combine(now.date(), time.min, tzinfo=audit.BUSINESS_TZ)
    return {"Today": start_today, "Last 7 days": start_today - timedelta(days=6),
            "Last 30 days": start_today - timedelta(days=29)}.get(label)


def _person_label(p, viewer):
    role = perms.ROLE_LABELS.get(p["role"], "")
    name = "You" if p["user_id"] == viewer else (p["name"] or "Someone")
    return f"{name} ({role})" if role else name


@friendly_denials
def render_business_activity(user_id):
    render_page_header()
    st.markdown("### \U0001F558 Activity History")
    ctx = require_page(user_id, ACTIVITY)
    if ctx is None:
        return
    if not ctx.is_owner:                                  # belt and braces: only the owner, whatever the registry says
        st.warning(MSG_NO_PERMISSION)
        return
    business_id, owner_id = ctx.business_id, ctx.owner_user_id
    viewer = acting_user_id(owner_id)

    st.caption("A record of the important things done in your business and who did them. Records are saved "
               "automatically as things happen, and nobody \u2014 including you \u2014 can change or delete them. "
               "History starts from when this feature was switched on.")

    try:
        people = audit.get_activity_people(business_id, owner_id)
    except access.AccessDenied:
        raise
    except Exception as _e:
        st.error("Could not load the activity history.")
        technical_details(_e)
        return

    labels = {_person_label(p, viewer): p["user_id"] for p in people}
    who = st.selectbox("Who", ["Everyone"] + list(labels), key="act_person")
    what = st.selectbox("What", ["Everything"] + list(audit.GROUPS), key="act_group")
    when = st.selectbox("When", list(_WHEN), key="act_when")

    sig = (who, what, when)
    if st.session_state.get(_SIG) != sig:                  # a filter changed: start again from the newest records
        st.session_state[_SIG] = sig
        st.session_state[_LIMIT] = _PAGE_SIZE
    limit = st.session_state.get(_LIMIT, _PAGE_SIZE)

    try:
        result = audit.get_activity(
            business_id, owner_id,
            actor_user_id=labels.get(who) if who != "Everyone" else None,
            group=what if what != "Everything" else None,
            since=_since(when), limit=limit)
    except access.AccessDenied:
        raise
    except Exception as _e:
        st.error("Could not load the activity history.")
        technical_details(_e)
        return

    rows, total = result["rows"], result["total"]
    if not rows:
        st.info("Nothing has been recorded for these choices yet.")
        return
    st.caption(f"Showing {len(rows)} of {total}")
    for row in rows:
        headline, lines = audit.describe(row, viewer_user_id=viewer)
        _name, role = audit.who(row, viewer)
        with st.container(border=True):
            st.markdown(f"**{headline}**")
            for line in lines:
                st.write(line)
            st.caption(f"{audit.local_time(row['created_at'])}" + (f" \u00b7 {role}" if role else ""))
    if total > len(rows):
        if st.button("Show more", key="act_more", use_container_width=True):
            st.session_state[_LIMIT] = limit + _PAGE_SIZE
            st.rerun()
