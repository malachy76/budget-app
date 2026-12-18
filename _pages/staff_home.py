# _pages/staff_home.py — Phase 5D: the ONLY area a staff login can reach.
#
# app.py hands every staff session to render_staff_area() and then stops, BEFORE the
# Personal Mode sidebar, mode switcher, onboarding, retention engine or any Personal /
# Business page is built. So staff can never reach Personal Mode, the Admin Panel or
# Analytics, staff management, or another business.
#
# Batch 4: once a staff member is active (not deactivated, past the temporary-password
# screen) they get a menu built from their ACTUAL stored permissions — never from their
# role name — and the business pages they may open. Each run:
#   1. their state is re-read from the DATABASE (nothing about it is cached in the session),
#      so deactivation, a password reset, a role/permission change, or Treatment Management
#      being switched off takes effect on their very next click, even in an open tab;
#   2. the menu is rebuilt from those permissions;
#   3. the selected menu item is validated against the freshly built menu — a value placed in
#      session_state that is not in it is ignored;
#   4. the page then runs its OWN gate (page_access.require_page) and the service layer's
#      guard, so the menu is a convenience, never the security boundary.
import time

import streamlit as st

import access
import page_access as pa
import permissions as perms
from auth import revoke_session_token
from staff import get_staff_session_state, staff_change_own_password

ACCOUNT = "My Account"
_NAV_KEY = "staff_nav_radio"


def _sign_out(cookies):
    revoke_session_token(st.session_state.get("session_token"), cookies)
    for k in list(st.session_state.keys()):
        del st.session_state[k]
    time.sleep(0.5)      # same cookie-write timing allowance the normal Logout button uses
    st.rerun()


def _sign_out_button(cookies, key="staff_signout_btn"):
    if st.button("Sign out", key=key):
        _sign_out(cookies)


def _change_password_form(user_id, heading, intro=None):
    st.subheader(heading)
    if intro:
        st.write(intro)
    cur = st.text_input("Current (temporary) password" if intro else "Current password",
                        type="password", key="staff_pw_current")
    new = st.text_input("New password", type="password", key="staff_pw_new",
                        help="At least 8 characters, with an uppercase letter, a lowercase letter, "
                             "a number and a symbol.")
    again = st.text_input("Type the new password again", type="password", key="staff_pw_again")
    if st.button("Save my new password", key="staff_pw_save", type="primary"):
        if new != again:
            st.error("The two new passwords do not match.")
        else:
            ok, msg = staff_change_own_password(user_id, cur, new, keep_token=st.session_state.get("session_token"))
            if ok:
                for k in ("staff_pw_current", "staff_pw_new", "staff_pw_again"):
                    st.session_state.pop(k, None)
                st.session_state["_staff_pw_changed"] = True
                st.rerun()
            else:
                st.error(msg)


def _render_account(user_id, state):
    st.title("Budget Right \u2014 Staff")
    if st.session_state.pop("_staff_pw_changed", False):
        st.success("Your password has been changed.")
    st.subheader(f"Welcome, {state['full_name']}")
    st.write(f"**Business:** {state['business_name']}")
    st.write(f"**Your role:** {perms.ROLE_LABELS.get(state['role'], state['role'].title())}")

    st.markdown("#### What you can do")
    granted = state["permissions"]
    shown = False
    for group, items in perms.grouped_catalogue(treatment_enabled=state["treatment_enabled"]):
        mine = [p for p in items if p.key in granted]
        if mine:
            shown = True
            st.markdown(f"**{group}**")
            for p in mine:
                st.write(f"\u2022 {p.label}")
    if not shown:
        st.write("The owner has not given you any access yet. Please ask them.")

    st.divider()
    with st.expander("Change my password"):
        _change_password_form(user_id, "Change password")


def _page_function(page):
    """The render function for a business page (imported lazily, like app.py does for owners)."""
    if page == pa.HOME:
        from _pages.business_home import render_business_home as fn
    elif page == pa.INVENTORY:
        from _pages.business_inventory import render_business_inventory as fn
    elif page == pa.SALES:
        from _pages.business_sales import render_business_sales as fn
    elif page == pa.RETURNS:
        from _pages.business_returns import render_business_returns as fn
    elif page == pa.CUSTOMERS:
        from _pages.business_customers import render_business_customers as fn
    elif page == pa.REPORT:
        from _pages.business_daily_report import render_business_daily_report as fn
    elif page == pa.BAD_DEBTS:
        from _pages.business_baddebt import render_business_baddebt as fn
    elif page == pa.TREATMENTS:
        from _pages.business_treatments import render_business_treatments as fn
    else:
        return None
    return fn


def render_staff_area(user_id, cookies):
    state = get_staff_session_state(user_id)

    # Not a staff login at all (should not happen: app.py only calls this for staff).
    if state is None:
        st.title("Budget Right \u2014 Staff")
        st.error("This area is for staff accounts only.")
        _sign_out_button(cookies)
        st.stop()

    # Access switched off (or membership gone): nothing is shown except how to leave.
    if state["state"] in ("deactivated", "no_access"):
        st.title("Budget Right \u2014 Staff")
        st.error("Your access to this business has been switched off. "
                 "Please contact the business owner if you think this is a mistake.")
        _sign_out_button(cookies)
        st.stop()

    # Temporary password: must be replaced before anything else.
    if state["state"] == "must_change_password":
        st.title("Budget Right \u2014 Staff")
        st.info(f"Welcome, {state['full_name']}. Before you start, please choose your own password.")
        _change_password_form(
            user_id, "Choose your password",
            intro="The owner gave you a temporary password. Enter it below, then choose a new one "
                  "that only you know.")
        st.divider()
        _sign_out_button(cookies)
        st.stop()

    # Active staff member.
    access.touch_last_access(user_id, state["business_id"])
    pages = pa.allowed_pages(state["permissions"])            # from their stored permissions, this run
    options = pages + [ACCOUNT]
    if st.session_state.get(_NAV_KEY) not in options:         # a stale / tampered value is ignored
        st.session_state[_NAV_KEY] = pages[0] if pages else ACCOUNT

    with st.sidebar:
        st.markdown(f"**{state['full_name']}**")
        st.caption(f"{perms.ROLE_LABELS.get(state['role'], state['role'].title())} \u00b7 {state['business_name']}")
        choice = st.radio("Staff Navigate", options, key=_NAV_KEY)
        st.divider()
        _sign_out_button(cookies)

    if choice == ACCOUNT:
        _render_account(user_id, state)
        st.stop()

    fn = _page_function(choice) if choice in pages else None
    if fn is None:                                            # defence in depth: never render an unlisted page
        st.warning(pa.MSG_NO_PERMISSION)
        st.stop()
    try:
        fn(user_id)
    except access.AccessDenied as e:                          # e.g. access removed between two clicks
        st.warning(pa.MSG_NO_PERMISSION if isinstance(e, access.MissingPermission) else pa.MSG_NOT_ACTIVE)
    st.stop()
