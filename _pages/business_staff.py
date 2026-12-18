# _pages/business_staff.py — Phase 5D, Batch 5: Staff Management (OWNER ONLY).
#
# A simple screen for a small-business owner: who can sign in, what each person can do,
# and a way to switch anyone off at once.
#
# Security: this page adds no rules of its own. It is only offered to the owner, it refuses
# anyone else (page gate + an explicit owner check), and every action calls staff.py, which
# re-checks from the database — inside the same transaction as the change — that the person
# is the legitimate owner of THIS business. Staff can never reach it: manage_staff is owner-only
# and can never be granted, and a staff member's business never comes from the session.
#
# Passwords: a temporary password exists in memory only long enough to be shown to the owner,
# once, in a box that stays until they dismiss it or leave this page (app.py clears it when any
# other page is opened, and logging out clears the whole session). It is never written anywhere.
import streamlit as st

import access
import permissions as perms
import staff
import staff_ui as ui
from page_access import require_page, acting_user_id, technical_details, friendly_denials, STAFF_MGMT, MSG_NO_PERMISSION
from styles import render_page_header

_VIEW = "_stf_view"            # None (the list) | "add" | a member id
_SECRET = "_stf_secret"        # {"kind", "name", "username", "password"} — shown until dismissed
_FLASH = "_stf_flash"
_CONFIRM = "_stf_confirm"      # {"action": "off"|"on"|"reset", "member_id": id}

_STATUS_COLOUR = {"active": "green", "pending": "orange", "inactive": "red"}


def _go(view=None):
    if view is None:
        st.session_state.pop(_VIEW, None)
    else:
        st.session_state[_VIEW] = view
    st.session_state.pop(_CONFIRM, None)
    st.rerun()


def _flash(message):
    st.session_state[_FLASH] = message


def _clear_permission_boxes(member_id):
    prefix = f"stf_perm_{member_id}_"
    for k in [k for k in st.session_state.keys() if str(k).startswith(prefix)]:
        del st.session_state[k]


def _show_secret():
    """The one-time box with a temporary password. Stays until dismissed or the owner leaves this page."""
    sec = st.session_state.get(_SECRET)
    if not sec:
        return
    with st.container(border=True):
        st.success(ui.secret_headline(sec["kind"]))
        st.write(f"Give **{sec['name']}** these sign-in details. They will be asked to choose their own "
                 f"password the first time they sign in.")
        st.code(f"Username: {sec['username']}\nTemporary password: {sec['password']}", language=None)
        st.caption("This password is shown only now and is not saved anywhere. If it is lost, use "
                   "\u201cReset password\u201d to make a new one.")
        if st.button("I have noted it \u2014 hide this", key="stf_hide_secret", use_container_width=True):
            st.session_state.pop(_SECRET, None)
            st.rerun()


def _set_secret(kind, member_name, username, password):
    st.session_state[_SECRET] = {"kind": kind, "name": member_name, "username": username, "password": password}


# ── the list ─────────────────────────────────────────────────────────────────

def _render_list(business_id, owner_id):
    st.caption("Add the people who work with you, choose exactly what each of them can see and do, "
               "and switch their access off at any time.")
    if st.button("\u2795 Add a staff member", key="stf_add_btn", type="primary", use_container_width=True):
        _go("add")
    try:
        rows = staff.list_staff(acting_user_id(owner_id), business_id)
    except access.AccessDenied:
        raise                                                   # a refusal is handled (friendly message) by the page wrapper
    except Exception as _e:
        st.error("Could not load your staff.")
        technical_details(_e)
        return
    active = [r for r in rows if r["is_active"]]
    c1, c2 = st.columns(2)
    c1.metric("People with access", len(active))
    c2.metric("Switched off", len(rows) - len(active))
    if not rows:
        st.info("You have not added any staff yet. Tap \u201cAdd a staff member\u201d to give someone their own "
                "sign-in. You choose what they can do.")
        return
    for r in rows:
        key, label = ui.status_info(r)
        with st.container(border=True):
            st.markdown(f"**{r['full_name']}**  \u00b7  {ui.role_label(r['role'])}")
            st.markdown(f":{_STATUS_COLOUR[key]}[{label}]")
            st.caption(f"Sign-in name: {r['username']}")
            if r["phone"]:
                st.caption(f"\U0001F4DE {r['phone']}")
            st.caption(f"Last signed in: {ui.last_access_text(r['last_access_at'])}")
            if st.button("Manage", key=f"stf_manage_{r['member_id']}", use_container_width=True):
                _go(r["member_id"])


# ── add ──────────────────────────────────────────────────────────────────────

def _render_add(business_id, owner_id, ctx):
    if st.button("\u2190 Back to all staff", key="stf_add_back"):
        _go(None)
    st.markdown("#### Add a staff member")
    name = st.text_input("Full name", key="stf_add_name", placeholder="e.g. Ngozi Okafor")
    phone = st.text_input("Phone number (optional)", key="stf_add_phone", placeholder="e.g. 08012345678")
    role = st.selectbox("Role", ui.ROLE_CHOICES, format_func=ui.role_label, key="stf_add_role")
    st.caption(perms.ROLE_DESCRIPTIONS[role])
    suggestion = staff.suggest_username(name) if name.strip() else ""
    username = st.text_input(
        "Sign-in name", key="stf_add_username", placeholder=suggestion or "e.g. ngozi.okafor",
        help="Letters, numbers, dots, dashes or underscores. They use this, with their password, to sign in. "
             "Leave it blank to use the suggestion.")
    mode = st.radio("Temporary password",
                    ["Create one for me (recommended)", "I will type one myself"], key="stf_add_pwmode")
    typed = None
    if mode.startswith("I will"):
        typed = st.text_input("Temporary password", type="password", key="stf_add_pw",
                              help="At least 8 characters, with an uppercase letter, a lowercase letter, a number "
                                   "and a symbol. They must replace it when they first sign in.")
    starting = sorted((perms.CATALOGUE[k].label for k in perms.ROLE_TEMPLATES[role]
                       if ctx.treatment_enabled or k not in perms.TREATMENT_PERMISSIONS))
    with st.expander(f"What a {ui.role_label(role)} can do to start with"):
        if starting:
            for label in starting:
                st.write(f"\u2022 {label}")
        else:
            st.write("Nothing yet. You choose, right after adding them.")
    st.caption("You can fine-tune what they can do straight after adding them.")

    if st.button("Add staff member", key="stf_add_submit", type="primary", use_container_width=True):
        result, msg = staff.create_staff(
            acting_user_id(owner_id), business_id, name, phone, role,
            username.strip() or suggestion, temp_password=typed or None)
        if result is None:
            st.error(msg)
        else:
            _set_secret("created", result["full_name"], result["username"], result["temp_password"])
            _flash("Staff account created. Check what they can do below.")
            for k in ("stf_add_name", "stf_add_phone", "stf_add_role", "stf_add_username", "stf_add_pwmode", "stf_add_pw"):
                st.session_state.pop(k, None)
            _go(result["member_id"])


# ── one person ───────────────────────────────────────────────────────────────

def _render_detail(member_id, business_id, owner_id, ctx):
    actor = acting_user_id(owner_id)
    if st.button("\u2190 Back to all staff", key="stf_detail_back"):
        _go(None)
    m = staff.get_staff(actor, business_id, member_id)
    if m is None:
        st.warning("That staff member could not be found.")
        return
    key, label = ui.status_info(m)
    st.markdown(f"#### {m['full_name']}")
    st.markdown(f"{ui.role_label(m['role'])}  \u00b7  :{_STATUS_COLOUR[key]}[{label}]")
    st.caption(f"Sign-in name: {m['username']}  \u00b7  Last signed in: {ui.last_access_text(m['last_access_at'])}")

    # ── details
    st.markdown("##### Their details")
    new_name = st.text_input("Full name", value=m["full_name"], key=f"stf_name_{member_id}")
    new_phone = st.text_input("Phone number (optional)", value=m["phone"] or "", key=f"stf_phone_{member_id}")
    if st.button("Save details", key=f"stf_save_details_{member_id}", use_container_width=True):
        ok, msg = staff.update_staff_details(actor, business_id, member_id, new_name, new_phone)
        if ok:
            _flash(msg)
            st.rerun()
        else:
            st.error(msg)

    # ── role
    st.markdown("##### Their role")
    roles = list(ui.ROLE_CHOICES)
    chosen = st.selectbox("Role", roles, index=roles.index(m["role"]) if m["role"] in roles else 0,
                          format_func=ui.role_label, key=f"stf_role_{member_id}")
    st.caption(perms.ROLE_DESCRIPTIONS[chosen])
    if chosen != m["role"]:
        reset = st.checkbox("Also set what they can do to the usual list for this role",
                            value=True, key=f"stf_role_reset_{member_id}",
                            help="Untick to change only the role name and keep everything you have ticked below.")
        if st.button("Change role", key=f"stf_role_btn_{member_id}", use_container_width=True):
            diff, msg = staff.set_staff_role(actor, business_id, member_id, chosen, keep_permissions=not reset)
            if diff is None:
                st.error(msg)
            else:
                _clear_permission_boxes(member_id)
                _flash(f"Role changed to {ui.role_label(chosen)}. " + (ui.describe_changes(diff) if reset else ""))
                st.rerun()

    # ── what they can do
    st.markdown("##### What they can do")
    st.caption("Tick only what this person needs. Seeing a page and acting on it are separate choices.")
    stored = set(m["permissions"])
    checked = set()
    for group, items in perms.grouped_catalogue(treatment_enabled=ctx.treatment_enabled):
        st.markdown(f"**{group}**")
        for p in items:
            if st.checkbox(p.label, value=p.key in stored, key=f"stf_perm_{member_id}_{p.key}", help=p.description):
                checked.add(p.key)
    for line in ui.advisory_lines(checked):
        st.warning(line)
    menu = ui.pages_preview(checked, ctx.treatment_enabled)
    st.info("They will see these menu items: " + (", ".join(menu) if menu else "none \u2014 only their own account page."))
    if st.button("Save what they can do", key=f"stf_perm_save_{member_id}", type="primary", use_container_width=True):
        wanted = ui.merge_permissions(checked, stored, ctx.treatment_enabled)
        diff, msg = staff.set_staff_permissions(actor, business_id, member_id, wanted)
        if diff is None:
            st.error(msg)
        else:
            _clear_permission_boxes(member_id)
            _flash("Saved. " + ui.describe_changes(diff))
            st.rerun()

    # ── access and password
    st.markdown("##### Their access")
    _render_access(m, business_id, actor, key)


def _render_access(m, business_id, actor, status_key):
    member_id = m["member_id"]
    confirm = st.session_state.get(_CONFIRM)
    if confirm and confirm.get("member_id") != member_id:
        confirm = None
    if confirm:
        action = confirm["action"]
        explain = {
            "off": f"{m['full_name']} will be signed out everywhere straight away and will not be able to sign in "
                   f"until you switch their access back on.",
            "on": f"{m['full_name']} will be able to sign in again. For safety their old password is NOT brought "
                  f"back: you will get a new temporary password to give them.",
            "reset": f"{m['full_name']}'s old password will stop working, they will be signed out everywhere, and "
                     f"you will get a new temporary password to give them.",
        }[action]
        title = {"off": "Switch off access?", "on": "Switch access back on?", "reset": "Reset password?"}[action]
        with st.container(border=True):
            st.warning(f"**{title}** {explain}")
            yes, no = st.columns(2)
            if yes.button("Yes, go ahead", key=f"stf_yes_{action}_{member_id}", type="primary", use_container_width=True):
                st.session_state.pop(_CONFIRM, None)
                if action == "off":
                    ok, msg = staff.deactivate_staff(actor, business_id, member_id)
                    if ok:
                        _flash(msg)
                        st.rerun()
                    st.error(msg)
                else:
                    fn = staff.reactivate_staff if action == "on" else staff.reset_staff_password
                    res, msg = fn(actor, business_id, member_id)
                    if res is None:
                        st.error(msg)
                    else:
                        _set_secret("reactivated" if action == "on" else "reset", m["full_name"], res["username"], res["temp_password"])
                        st.rerun()
            if no.button("Cancel", key=f"stf_no_{action}_{member_id}", use_container_width=True):
                st.session_state.pop(_CONFIRM, None)
                st.rerun()
        return
    if status_key == "inactive":
        st.markdown(":red[Their access is switched off.]")
        if st.button("Switch access back on\u2026", key=f"stf_on_{member_id}", use_container_width=True):
            st.session_state[_CONFIRM] = {"action": "on", "member_id": member_id}
            st.rerun()
    else:
        if status_key == "pending":
            st.caption("They have not chosen their own password yet.")
        if st.button("Switch off access\u2026", key=f"stf_off_{member_id}", use_container_width=True):
            st.session_state[_CONFIRM] = {"action": "off", "member_id": member_id}
            st.rerun()
    if st.button("Reset password\u2026", key=f"stf_reset_{member_id}", use_container_width=True):
        st.session_state[_CONFIRM] = {"action": "reset", "member_id": member_id}
        st.rerun()


# ── entry point ──────────────────────────────────────────────────────────────

@friendly_denials
def render_business_staff(user_id):
    render_page_header()
    st.markdown("### \U0001F465 Staff Management")
    ctx = require_page(user_id, STAFF_MGMT)
    if ctx is None:
        return
    if not ctx.is_owner:                                  # belt and braces: only the owner, whatever the registry says
        st.warning(MSG_NO_PERMISSION)
        return
    business_id, user_id = ctx.business_id, ctx.owner_user_id

    flash = st.session_state.pop(_FLASH, None)
    if flash:
        st.success(flash)
    _show_secret()

    view = st.session_state.get(_VIEW)
    if view == "add":
        _render_add(business_id, user_id, ctx)
    elif isinstance(view, int):
        _render_detail(view, business_id, user_id, ctx)
    else:
        _render_list(business_id, user_id)
