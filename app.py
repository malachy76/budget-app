# app.py — entry point: config, cookies, session restore, routing
# -*- coding: utf-8 -*-
import streamlit as st
import time

# ── MUST be the very first Streamlit call ─────────────────────────────────────
st.set_page_config(
    page_title="Budget Right",
    page_icon="\U0001f4b0",
    layout="wide",
    # Disable Streamlit's built-in multipage navigation entirely
    initial_sidebar_state="expanded",
)

# ── Hide Streamlit's auto-generated multipage nav (belt + suspenders) ─────────
st.markdown(""" <style> /* Hide any auto-generated multipage nav Streamlit adds above the sidebar */ [data-testid="stSidebarNav"] { display: none !important; } div[data-testid="stSidebarNavItems"] { display: none !important; } section[data-testid="stSidebar"] ul { display: none !important; } </style> """, unsafe_allow_html=True)

from cookies_compat import CookieManagerCompat

cookies = CookieManagerCompat(prefix="budget_right_")
if not cookies.ready():
    st.stop()

# ── Imports ───────────────────────────────────────────────────────────────────
from styles    import inject_styles
from models    import create_tables
from auth      import (
    validate_session_token, revoke_session_token,
    get_onboarding_status, mark_onboarding_complete,
    invalidate_onboarding_cache,  # OPTIMIZED: cache invalidation helper
)
from db        import get_db
from guard     import set_acting, clear_acting
from retention import run_retention_engine, get_unread_count, get_streak
from utils     import save_expense
from datetime  import datetime

inject_styles()

# Phase 5D: every run starts with NO "acting staff user". A staff session sets it below, so a
# previous run's identity can never leak into this one (e.g. owner after staff on one thread).
clear_acting()

# create_tables is decorated with @st.cache_resource — runs once per server
# process regardless of how many users or reruns. Zero cost on every call after
# the first because Streamlit returns the cached result immediately.
create_tables()

# ── Session state defaults ────────────────────────────────────────────────────
_DEFAULTS = {
    "user_id":                   None,
    "user_role":                 None,
    "session_token":             None,
    "demo_mode":                 False,   # Demo Mode flag — no DB, no real user
    "show_forgot_password":      False,
    "show_reset_form":           False,
    "reset_identifier":          "",   # the email or phone number being reset
    "reset_via":                 "email",
    "edit_exp_id":               None,
    "edit_bank_id":              None,
    "edit_income_id":            None,
    "selected_goal":             None,
    "show_goal_contribution":    False,
    "goal_preset":               "",
    "goal_preset_name":          "",
    "onboarding_step":           1,
    "quick_add_name":            "",
    "quick_add_amt":             0,
    "confirm_delete":            {},
    "income_search":             "",
    "income_filter_bank":        "All",
    "income_filter_date_from":   None,
    "income_filter_date_to":     None,
    "income_sort":               "Newest First",
    "exp_search":                "",
    "exp_filter_bank":           "All",
    "exp_filter_category":       "All",
    "exp_filter_date_from":      None,
    "exp_filter_date_to":        None,
    "exp_sort":                  "Newest First",
    # Retention cache — refreshed once per calendar day
    "_streak_cache":             None,
    "_unread_cache":             None,
    "_retention_date":           None,
    # Business Mode (Phase 1) — kept separate from every Personal Mode key above
    "app_mode":                  "personal",
    "active_business_id":        None,
}
for k, v in _DEFAULTS.items():
    if k not in st.session_state:
        st.session_state[k] = v

# ── Restore session from cookie ───────────────────────────────────────────────
# RULE: NEVER clear the cookie on a DB/pool error. Only clear it when we can
# positively confirm the token is invalid (DB is up, token not found).
if st.session_state.user_id is None:
    # Prefer session_state's token (set synchronously right after login —
    # see _pages/landing.py) over the cookie, since the cookie component
    # can lag a render cycle behind a just-written value.
    _tok = st.session_state.get("session_token") or cookies.get("session_token", "")
    if _tok:
        _uid, _role = validate_session_token(_tok, cookies)
        if _uid:
            # Token valid — restore session
            st.session_state.user_id       = _uid
            st.session_state.user_role     = _role
            st.session_state.session_token = _tok
        else:
            # Token returned None — could be DB error OR genuinely invalid token.
            # Only clear the cookie if a second attempt also fails AND
            # a lightweight health-check confirms the DB is reachable.
            # This way a Streamlit Cloud pool reset never logs users out.
            _uid2, _role2 = validate_session_token(_tok, cookies)
            if _uid2:
                st.session_state.user_id       = _uid2
                st.session_state.user_role     = _role2
                st.session_state.session_token = _tok
            else:
                # Both attempts failed. Check if DB is actually reachable.
                _db_reachable = False
                try:
                    with get_db() as (_hc, _hcur):
                        _hcur.execute("SELECT 1")
                        _db_reachable = True
                except Exception:
                    pass
                if _db_reachable:
                    # DB is up and token is genuinely missing/expired — safe to clear
                    cookies["session_token"] = ""
                    cookies.save()
                # DB unreachable → keep cookie intact; user will be restored on next load

# ── Not logged in → landing page ──────────────────────────────────────────────
if st.session_state.user_id is None and not st.session_state.get("demo_mode"):
    from _pages.landing import render_landing
    render_landing(cookies)
    st.stop()

# ══════════════════════════════════════════════════════════════════════════════
# DEMO MODE — session-based, zero DB reads/writes, zero real-user interaction
# ══════════════════════════════════════════════════════════════════════════════
if st.session_state.get("demo_mode"):
    # Load demo data once into session_state (plain dict, never touches DB)
    if "_demo" not in st.session_state:
        from demo_data import get_demo_data
        st.session_state["_demo"] = get_demo_data()
    _demo = st.session_state["_demo"]

    # ── Demo sidebar ─────────────────────────────────────────────────────────
    with st.sidebar:
        # Demo badge — always visible
        st.markdown(""" <div style="background:#f39c12;color:#fff;border-radius:10px; padding:8px 14px;margin-bottom:10px;text-align:center; font-weight:700;font-size:0.88rem;letter-spacing:0.03em;"> &#x1F3A8; DEMO MODE </div> """, unsafe_allow_html=True)
        st.markdown("### Hello, Demo User")
        st.markdown(
            '<div style="background:#1a3c5e;border-radius:10px;padding:10px 14px;'
            'margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;">'
            '<span style="color:#a8d8c8;font-size:0.8rem;font-weight:700;">&#x1F3C6; 7-day streak</span>'
            '<span style="color:#a8d8c8;font-size:0.8rem;">&#x1F514;</span>'
            '</div>',
            unsafe_allow_html=True
        )
        st.divider()

        _demo_pages = [
            "Dashboard", "Income", "Expenses",
            "Banks", "Transfers", "Savings Goals",
            "Tracker", "Summaries",
            "Notifications", "Import CSV", "Settings",
        ]
        _demo_sel_idx = st.radio(
            "Navigate",
            range(len(_demo_pages)),
            format_func=lambda i: _demo_pages[i],
            key="demo_nav_radio"
        )
        _demo_page = _demo_pages[_demo_sel_idx]

        st.divider()
        st.caption("Sample data only — no real accounts linked.")
        if st.button("✖ Exit Demo Mode", key="exit_demo_btn", use_container_width=True):
            # Clear ALL demo state cleanly
            for _k in ["demo_mode", "_demo", "demo_nav_radio"]:
                st.session_state.pop(_k, None)
            st.rerun()

    # ── Demo page routing ─────────────────────────────────────────────────────
    from _pages.demo_dashboard import render_demo_dashboard
    from _pages.demo_pages import (
        render_demo_income, render_demo_expenses, render_demo_banks,
        render_demo_goals, render_demo_transfers, render_demo_tracker,
        render_demo_summaries, render_demo_notifications,
        render_demo_settings, render_demo_import_csv,
    )

    if _demo_page == "Dashboard":
        render_demo_dashboard(_demo, _demo_pages)
    elif _demo_page == "Income":
        render_demo_income(_demo)
    elif _demo_page == "Expenses":
        render_demo_expenses(_demo)
    elif _demo_page == "Banks":
        render_demo_banks(_demo)
    elif _demo_page == "Transfers":
        render_demo_transfers(_demo)
    elif _demo_page == "Savings Goals":
        render_demo_goals(_demo)
    elif _demo_page == "Tracker":
        render_demo_tracker(_demo)
    elif _demo_page == "Summaries":
        render_demo_summaries(_demo)
    elif _demo_page == "Notifications":
        render_demo_notifications(_demo)
    elif _demo_page == "Import CSV":
        render_demo_import_csv()
    elif _demo_page == "Settings":
        render_demo_settings()

    st.stop()  # Never falls through to real-user code

# ── Real user — logged in ─────────────────────────────────────────────────────
user_id = st.session_state.user_id

# OPTIMIZED: cache user name/role in session_state — avoids SELECT on every rerun
_user_cache_key = f"_user_row_{user_id}"
if _user_cache_key not in st.session_state:
    with get_db() as (conn, cursor):
        cursor.execute("SELECT surname, other_names, role, account_type FROM users WHERE id=%s", (user_id,))
        st.session_state[_user_cache_key] = cursor.fetchone()
user = st.session_state[_user_cache_key]
st.session_state.user_role = user["role"]

# ── Phase 5D: staff logins live in a business-only staff area ─────────────────
# Handled BEFORE the retention engine, the sidebar, the Personal/Business switcher,
# onboarding and every Personal or Business page is built, so a staff account can never
# reach Personal Mode. The staff area re-reads the account from the database on every
# run, so deactivation / a password reset take effect immediately, even in an open tab.
if user.get("account_type") == "staff":
    set_acting(user_id)      # from here on, every guarded service call is checked against THIS staff member
    from _pages.staff_home import render_staff_area
    render_staff_area(user_id, cookies)
    st.stop()

# ── Retention engine + sidebar data — ONE DB round-trip, cached per day ───────
_today_str = datetime.now().date().isoformat()
if st.session_state._retention_date != _today_str:
    # Run the engine (idempotent within the day) and refresh cached values
    try:
        run_retention_engine(user_id)
    except Exception:
        pass
    st.session_state._streak_cache    = get_streak(user_id)
    st.session_state._unread_cache    = get_unread_count(user_id)
    st.session_state._retention_date  = _today_str

_streak_data  = st.session_state._streak_cache  or {"current": 0, "longest": 0}
_unread       = st.session_state._unread_cache  or 0
_streak_curr  = _streak_data["current"]
_streak_emoji = (
    "\U0001f451" if _streak_curr >= 30 else
    "\U0001f31f" if _streak_curr >= 14 else
    "\U0001f3c6" if _streak_curr >= 7  else
    "\U0001f525" if _streak_curr >= 3  else
    "\U0001f4ca"
)

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown(f"### Hello, {user['surname']} {user['other_names']}")

    # Streak + unread badge
    _unread_badge = (
        f' <span style="background:#e74c3c;color:#fff;border-radius:20px;'
        f'padding:1px 7px;font-size:0.72rem;font-weight:700;">{_unread}</span>'
        if _unread > 0 else ""
    )
    st.markdown(
        f'<div style="background:#1a3c5e;border-radius:10px;padding:10px 14px;'
        f'margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;">'
        f'<span style="color:#a8d8c8;font-size:0.8rem;font-weight:700;">'
        f'{_streak_emoji} {_streak_curr}-day streak</span>'
        f'<span style="color:#a8d8c8;font-size:0.8rem;">&#x1F514;{_unread_badge}</span>'
        f'</div>',
        unsafe_allow_html=True
    )
    st.divider()

    # ── Personal / Business mode switcher ───────────────────────────────────
    _mode_idx = st.radio(
        "Workspace",
        [0, 1],
        format_func=lambda i: "\U0001F464 Personal" if i == 0 else "\U0001F3EA Business",
        index=0 if st.session_state.app_mode == "personal" else 1,
        key="mode_radio",
        horizontal=True,
    )
    _new_mode = "personal" if _mode_idx == 0 else "business"
    if _new_mode != st.session_state.app_mode:
        st.session_state.app_mode = _new_mode
        st.rerun()
    st.divider()

    if st.session_state.app_mode == "personal":
        pages = [
            "Dashboard", "Income", "Expenses",
            "Banks", "Transfers", "Savings Goals",
            "Tracker", "Summaries",
            "Notifications", "Import CSV", "Settings",
        ]
        if st.session_state.user_role == "admin":
            pages = ["Admin Panel", "Analytics"] + pages

        # Apply pending navigation from Go-to buttons
        if st.session_state.get("_pending_nav") is not None:
            st.session_state["nav_radio"] = st.session_state.pop("_pending_nav")

        selected_idx = st.radio(
            "Navigate",
            range(len(pages)),
            format_func=lambda i: pages[i],
            key="nav_radio"
        )
        current_page = pages[selected_idx]
    else:
        # Business Mode — Phase 2 adds Products/Inventory alongside the
        # Phase 1 business-home screen. More will be added here in later
        # phases without touching the Personal branch above.
        business_pages = ["Business Home", "Products / Inventory", "Sales / Point of Sale", "Sales Returns", "Customers / Credit", "End-of-Day Summary", "Bad Debts"]

        # Phase 5B-1: Treatment Management only appears when this business
        # has it switched on. Fails closed: any error => hidden.
        try:
            from business import is_treatment_management_enabled
            _biz_id = st.session_state.get("active_business_id")
            _tm_on = bool(_biz_id) and is_treatment_management_enabled(_biz_id, user_id)
        except Exception:
            _tm_on = False
        if _tm_on:
            business_pages.append("Treatment Management")

        # Phase 5D Batch 5: Staff Management is the owner's own screen (staff never see this menu).
        business_pages.append("Staff Management")
        # Phase 5D Batch 6: the activity history is also the owner's alone.
        business_pages.append("Activity History")

        # Same "Go to X" pattern already used for Personal Mode's nav_radio.
        _pending = st.session_state.pop("_pending_biz_nav", None)
        if _pending is not None and _pending in business_pages:
            st.session_state["biz_nav_radio"] = _pending
        # A remembered selection that is no longer in the menu (feature
        # switched off, or a different business) falls back to Business Home.
        if st.session_state.get("biz_nav_radio") not in business_pages:
            st.session_state["biz_nav_radio"] = "Business Home"

        current_page = st.radio(
            "Business Navigate",
            business_pages,
            key="biz_nav_radio",
        )

    st.divider()
    st.markdown(
        "Report a bug / Suggest a feature: "
        "[Click here](https://docs.google.com/forms/d/e/1FAIpQLSccXTBLwx6GhwqpUCt6lrjQ4qzNzNgjs2APheQ-FOryC0wCJA/viewform?usp=dialog)"
    )
    st.divider()
    if st.button("Logout", key="logout_btn"):
        revoke_session_token(st.session_state.get("session_token"), cookies)
        for k in list(st.session_state.keys()):
            del st.session_state[k]
        # Same cookie-write timing issue as login — give the component a
        # moment to actually clear the browser cookie before rerunning.
        time.sleep(0.5)
        st.rerun()

# ── Onboarding checklist (shown on all pages until complete) ──────────────────
if st.session_state.app_mode == "personal":
    _ob = get_onboarding_status(user_id)
    if not _ob["already_done"]:
        if _ob["all_done"]:
            mark_onboarding_complete(user_id)
        else:
            steps_done = sum([_ob["has_bank"], _ob["has_income"],
                              _ob["has_expense"], _ob["has_budget"]])
            st.markdown(""" <style> .ob-step { display:flex; align-items:center; gap:10px; background:#f0f7f4; border-radius:8px; padding:10px 14px; margin-bottom:6px; font-size:0.92rem; } .ob-done { border-left:4px solid #0e7c5b; color:#2c7a5a; } .ob-todo { border-left:4px solid #d0d0d0; color:#555; } .ob-icon { font-size:1.2rem; } </style>""", unsafe_allow_html=True)

            with st.expander(f"&#x1F680; Setup checklist — {steps_done}/4 done", expanded=(steps_done == 0)):
                st.progress(steps_done / 4, text=f"{steps_done * 25}% set up")

                done1 = _ob["has_bank"]
                st.markdown(
                    f'<div class="ob-step {"ob-done" if done1 else "ob-todo"}">'
                    f'<span class="ob-icon">{"&#x2705;" if done1 else "&#x1F3E6;"}</span>'
                    f'<span><strong>Step 1: Add your first bank account</strong>'
                    f'{"&nbsp;&mdash; done!" if done1 else ""}</span></div>',
                    unsafe_allow_html=True
                )
                if not done1:
                    with st.form("ob_bank_form"):
                        ob_bank_name   = st.text_input("Bank Name (e.g. GTB, Access, Opay)")
                        ob_acct_name   = st.text_input("Account Name")
                        ob_acct_num    = st.text_input("Account Number (last 4 digits)")
                        ob_opening_bal = st.number_input("Current Balance (NGN)", min_value=0, step=1000)
                        ob_bank_submit = st.form_submit_button("Add Bank and Continue")
                    if ob_bank_submit:
                        if ob_bank_name and ob_acct_name and ob_acct_num:
                            with get_db() as (conn, cursor):
                                cursor.execute(
                                    "INSERT INTO banks (user_id, bank_name, account_name, account_number, balance, min_balance_alert) "
                                    "VALUES (%s,%s,%s,%s,%s,0)",
                                    (user_id, ob_bank_name, ob_acct_name, ob_acct_num[-4:], int(ob_opening_bal))
                                )
                            st.success(f"Bank '{ob_bank_name}' added!")
                            invalidate_onboarding_cache(user_id)  # OPTIMIZED
                            st.rerun()
                        else:
                            st.warning("Please fill all bank fields.")

                done2 = _ob["has_income"]
                st.markdown(
                    f'<div class="ob-step {"ob-done" if done2 else "ob-todo"}">'
                    f'<span class="ob-icon">{"&#x2705;" if done2 else "&#x1F4B0;"}</span>'
                    f'<span><strong>Step 2: Record your first income</strong>'
                    f'{"&nbsp;&mdash; done!" if done2 else ""}</span></div>',
                    unsafe_allow_html=True
                )
                if done1 and not done2:
                    with get_db() as (conn, cursor):
                        cursor.execute("SELECT id, bank_name, account_number FROM banks WHERE user_id=%s", (user_id,))
                        ob_banks = cursor.fetchall()
                    ob_bank_map = {f"{b['bank_name']} (****{b['account_number']})": b["id"] for b in ob_banks}
                    with st.form("ob_income_form"):
                        ob_inc_source = st.text_input("Income Source (e.g. Salary, Freelance)")
                        ob_inc_amount = st.number_input("Amount (NGN)", min_value=1, step=1000)
                        ob_inc_bank   = st.selectbox("Which bank?", list(ob_bank_map.keys()))
                        ob_inc_submit = st.form_submit_button("Add Income and Continue")
                    if ob_inc_submit:
                        if ob_inc_source and ob_inc_amount > 0:
                            bk_id = ob_bank_map[ob_inc_bank]
                            with get_db() as (conn, cursor):
                                cursor.execute("UPDATE banks SET balance=balance+%s WHERE id=%s AND user_id=%s", (int(ob_inc_amount), bk_id, user_id))
                                cursor.execute(
                                    "INSERT INTO transactions (bank_id,type,amount,description,created_at) VALUES (%s,'credit',%s,%s,%s)",
                                    (bk_id, int(ob_inc_amount), f"Income: {ob_inc_source}", datetime.now().date())
                                )
                            st.success("Income recorded!")
                            invalidate_onboarding_cache(user_id)  # OPTIMIZED
                            st.rerun()
                        else:
                            st.warning("Please enter a source and amount.")
                elif not done1:
                    st.caption("Complete Step 1 first.")

                done3 = _ob["has_expense"]
                st.markdown(
                    f'<div class="ob-step {"ob-done" if done3 else "ob-todo"}">'
                    f'<span class="ob-icon">{"&#x2705;" if done3 else "&#x1F9FE;"}</span>'
                    f'<span><strong>Step 3: Log your first expense</strong>'
                    f'{"&nbsp;&mdash; done!" if done3 else ""}</span></div>',
                    unsafe_allow_html=True
                )
                if done1 and not done3:
                    with get_db() as (conn, cursor):
                        cursor.execute("SELECT id, bank_name, account_number FROM banks WHERE user_id=%s", (user_id,))
                        ob_banks2 = cursor.fetchall()
                    ob_bank_map2 = {f"{b['bank_name']} (****{b['account_number']})": b["id"] for b in ob_banks2}
                    with st.form("ob_expense_form"):
                        ob_exp_name   = st.text_input("Expense Name (e.g. Transport, Food)")
                        ob_exp_amount = st.number_input("Amount (NGN)", min_value=1, step=100, key="ob_exp_amt")
                        ob_exp_bank   = st.selectbox("Pay From Bank", list(ob_bank_map2.keys()))
                        ob_exp_submit = st.form_submit_button("Add Expense and Continue")
                    if ob_exp_submit:
                        if ob_exp_name and ob_exp_amount > 0:
                            bk_id = ob_bank_map2[ob_exp_bank]
                            ok, result = save_expense(user_id, bk_id, ob_exp_name, ob_exp_amount)
                            if ok:
                                st.success("Expense logged!")
                                invalidate_onboarding_cache(user_id)  # OPTIMIZED
                                st.rerun()
                            else:
                                st.error(result)
                        else:
                            st.warning("Please enter a name and amount.")
                elif not done1:
                    st.caption("Complete Step 1 first.")

                done4 = _ob["has_budget"]
                st.markdown(
                    f'<div class="ob-step {"ob-done" if done4 else "ob-todo"}">'
                    f'<span class="ob-icon">{"&#x2705;" if done4 else "&#x1F4CA;"}</span>'
                    f'<span><strong>Step 4: Set your monthly spending budget</strong>'
                    f'{"&nbsp;&mdash; done!" if done4 else ""}</span></div>',
                    unsafe_allow_html=True
                )
                if not done4:
                    with st.form("ob_budget_form"):
                        ob_budget        = st.number_input("Monthly Budget (NGN)", min_value=1000, step=5000, value=100000)
                        ob_budget_submit = st.form_submit_button("Set Budget and Finish")
                    if ob_budget_submit:
                        with get_db() as (conn, cursor):
                            cursor.execute("UPDATE users SET monthly_spending_limit=%s WHERE id=%s", (int(ob_budget), user_id))
                        st.success("Budget set! You're all set up.")
                        invalidate_onboarding_cache(user_id)  # OPTIMIZED
                        st.rerun()

                if st.button("Skip setup checklist", key="skip_onboarding"):
                    mark_onboarding_complete(user_id)  # mark_onboarding_complete already invalidates cache
                    st.rerun()

            st.divider()

# ── Page routing ──────────────────────────────────────────────────────────────
# Phase 5D Batch 5: a temporary password shown on Staff Management never outlives the visit.
if not (st.session_state.app_mode == "business" and current_page == "Staff Management"):
    for _k in ("_stf_secret", "_stf_confirm", "_stf_view"):
        st.session_state.pop(_k, None)

if st.session_state.app_mode == "business":
    if current_page == "Products / Inventory":
        from _pages.business_inventory import render_business_inventory
        render_business_inventory(user_id)
    elif current_page == "Sales / Point of Sale":
        from _pages.business_sales import render_business_sales
        render_business_sales(user_id)
    elif current_page == "Sales Returns":
        from _pages.business_returns import render_business_returns
        render_business_returns(user_id)
    elif current_page == "Customers / Credit":
        from _pages.business_customers import render_business_customers
        render_business_customers(user_id)
    elif current_page == "End-of-Day Summary":
        from _pages.business_daily_report import render_business_daily_report
        render_business_daily_report(user_id)
    elif current_page == "Bad Debts":
        from _pages.business_baddebt import render_business_baddebt
        render_business_baddebt(user_id)
    elif current_page == "Treatment Management":
        # The page re-checks the setting itself (render_business_treatments).
        from _pages.business_treatments import render_business_treatments
        render_business_treatments(user_id)
    elif current_page == "Staff Management":
        from _pages.business_staff import render_business_staff
        render_business_staff(user_id)
    elif current_page == "Activity History":
        from _pages.business_activity import render_business_activity
        render_business_activity(user_id)
    else:
        from _pages.business_home import render_business_home
        render_business_home(user_id)
    st.stop()

if current_page == "Admin Panel":
    from _pages.admin import render_admin
    render_admin(user_id)

elif current_page == "Analytics":
    from _pages.admin import render_analytics
    render_analytics(user_id)

elif current_page == "Dashboard":
    from _pages.dashboard import render_dashboard
    render_dashboard(user_id, pages)

elif current_page == "Income":
    from _pages.income import render_income
    render_income(user_id)

elif current_page == "Expenses":
    from _pages.expenses import render_expenses
    render_expenses(user_id, pages)

elif current_page == "Banks":
    from _pages.banks import render_banks
    render_banks(user_id)

elif current_page == "Transfers":
    from _pages.transfers import render_transfers
    render_transfers(user_id)

elif current_page == "Savings Goals":
    from _pages.goals import render_goals
    render_goals(user_id, pages)

elif current_page == "Tracker":
    from _pages.tracker import render_tracker
    render_tracker(user_id)

elif current_page == "Summaries":
    from _pages.summaries import render_summaries
    render_summaries(user_id)

elif current_page == "Notifications":
    from _pages.notifications import render_notifications
    render_notifications(user_id)

elif current_page == "Import CSV":
    from _pages.import_csv import render_import_csv
    render_import_csv(user_id, pages)

elif current_page == "Settings":
    from _pages.settings import render_settings
    render_settings(user_id)
