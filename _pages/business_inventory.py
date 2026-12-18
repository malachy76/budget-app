# _pages/business_inventory.py — Business Mode: Products / Inventory
# Phase 2: base functionality. Phase 3: expiry-date form bug fix + full
# label/description redesign + delete/archive + past-expiry-date support +
# explicit required-field validation (see inline comments below).
import streamlit as st
from ui_idempotency import get_key, clear_key
from datetime import date

from styles import render_page_header
from page_access import require_page, can, acting_user_id, technical_details, friendly_denials, INVENTORY
from costing import snapshot_cost
from inventory import (
    create_product, get_products, get_product, adjust_stock, delete_product, set_product_cost,
    get_movement_history, get_inventory_summary, stock_status, expiry_status,
    UNITS, ADD_REASONS, REMOVE_REASONS,
)

_STATUS_LABEL = {
    "IN_STOCK": "In Stock",
    "LOW_STOCK": "Low Stock",
    "OUT_OF_STOCK": "Out of Stock",
}
_EXPIRY_LABEL = {
    "EXPIRED": "Expired",
    "EXPIRING_SOON": "Expiring soon",
}


@friendly_denials
def render_business_inventory(user_id):
    render_page_header()
    st.markdown("### \U0001F4E6 Products / Inventory")

    ctx = require_page(user_id, INVENTORY)
    if ctx is None:
        return
    business_id, user_id = ctx.business_id, ctx.owner_user_id

    try:
        summary = get_inventory_summary(business_id, user_id)
    except Exception as _e:
        st.error("Could not load inventory. Try rebooting the app if this persists.")
        technical_details(_e)
        return

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Products", summary["total_products"])
    c2.metric("In Stock", summary["in_stock"])
    c3.metric("Low Stock", summary["low_stock"])
    c4.metric("Out of Stock", summary["out_of_stock"])
    if can("view_cost_prices") and summary["inventory_value"] is not None:
        st.caption(f"Estimated inventory cost: \u20A6{summary['inventory_value']:,.2f}")
        if summary["unknown_cost_products"]:
            st.warning(
                f"\u26A0\uFE0F {summary['unknown_cost_products']} product(s) in stock have no cost set. "
                f"They are left out of the inventory cost above, and profit on their sales will show as "
                f"incomplete. Open the product and use 'Set Cost'."
            )
    st.divider()

    # ── Detail view (adjust stock / history / delete) takes over the page ─────
    detail_id = st.session_state.get("_inv_detail_product_id")
    if detail_id:
        _render_product_detail(detail_id, business_id, user_id)
        return

    # ── Add product ─────────────────────────────────────────────────────────
    # NOTE: this section deliberately does NOT use st.form. Streamlit forms
    if can("add_products"):
        # only rerun the script once, on submit — they don't rerun when you
        # interact with a widget inside them. The expiry date picker needs to
        # be conditionally shown based on a checkbox, and a widget that's
        # created for the first time only in that one submit-triggered run
        # always returns its untouched default, never whatever the user
        # actually clicked (it never existed as a real interactive widget
        # before that instant) — that was the exact cause of expiry dates not
        # saving. Using plain widgets + a plain button instead of a form
        # sidesteps this for every field here, not just the date picker.
        with st.expander("\u2795 Add Product", expanded=True):
            st.caption("Fill in the details below. Every field explains what to enter.")

            st.markdown("##### Product Information")

            st.markdown("**Product Name**")
            st.caption("Enter the name of the medicine or item you are adding.")
            name = st.text_input(
                "Product Name", label_visibility="collapsed",
                placeholder="e.g. Paracetamol 500mg",
                key="add_product_name",
            )

            col_a, col_b = st.columns(2)
            with col_a:
                st.markdown("**Category**")
                st.caption("Choose or enter the category this product belongs to.")
                category = st.text_input(
                    "Category", label_visibility="collapsed",
                    placeholder="e.g. Medicine, Provision, Cosmetics",
                    key="add_product_category",
                )
            with col_b:
                st.markdown("**Unit**")
                st.caption("Enter what one quantity represents.")
                unit = st.selectbox(
                    "Unit", UNITS, label_visibility="collapsed",
                    key="add_product_unit",
                )

            st.markdown("##### Pricing")
            col_c, col_d = st.columns(2)
            with col_c:
                st.markdown("**Purchase Price**")
                st.caption(
                    "How much you paid for one unit. Leave blank if you don't know it yet "
                    "(profit on this product will show as incomplete). Enter 0 only if it genuinely costs you nothing."
                )
                if can("view_cost_prices"):
                    purchase_price = st.number_input(
                        "Purchase Price", label_visibility="collapsed",
                        min_value=0.0, value=None, step=0.01, format="%.2f",
                        placeholder="e.g. 500", key="add_product_purchase_price",
                    )
                else:
                    purchase_price = None          # staff without cost access leave it for the owner to set
                    st.caption("Not shown to you. The owner will set this product's cost.")
            with col_d:
                st.markdown("**Selling Price** \u00b7 required")
                st.caption("The price you sell one unit to your customer.")
                selling_price = st.number_input(
                    "Selling Price", label_visibility="collapsed",
                    min_value=0.0, value=None, step=0.01, format="%.2f",
                    placeholder="e.g. 700", key="add_product_selling_price",
                )

            st.markdown("##### Stock")
            col_e, col_f = st.columns(2)
            with col_e:
                st.markdown("**Opening Stock**")
                st.caption("The quantity of this product you currently have. Leave blank for 0.")
                opening_stock = st.number_input(
                    "Opening Stock", label_visibility="collapsed",
                    min_value=0.0, value=None, step=0.5, format="%.3f",
                    placeholder="e.g. 100", key="add_product_opening_stock",
                )
            with col_f:
                st.markdown("**Low Stock Alert**")
                st.caption("Warn me when stock falls to this quantity. Leave blank for 0.")
                low_stock_threshold = st.number_input(
                    "Low Stock Alert", label_visibility="collapsed",
                    min_value=0.0, value=None, step=0.5, format="%.3f",
                    placeholder="e.g. 10", key="add_product_low_stock",
                )

            st.markdown("##### Expiry")
            st.caption(
                "Select the expiry date printed on the product, if it has one. "
                "You can also record a date that has already passed, for a "
                "product you already know is expired."
            )
            has_expiry = st.checkbox(
                "This product has an expiry date",
                help="Tick this if the product expires. Leave it unticked if it "
                     "doesn't (e.g. provisions, cosmetics without a printed date).",
                key="add_product_has_expiry",
            )
            expiry_date = None
            if has_expiry:
                # No min_value here, deliberately: a pharmacy owner must be
                # able to log a product that's already expired, so the app can
                # correctly flag it. Restricting to today-or-later would make
                # that impossible.
                expiry_date = st.date_input(
                    "Expiry Date",
                    help="Pick the date from the calendar — past or future.",
                    key="add_product_expiry_date",
                )
                st.caption(f"\u2705 Selected: {expiry_date.strftime('%d %b %Y')}")

            st.markdown("##### Optional Information")
            st.markdown("**Product Code / SKU**")
            st.caption("Optional: enter a code you use to identify this product.")
            sku = st.text_input(
                "SKU", label_visibility="collapsed",
                placeholder="e.g. PARA-500-001",
                key="add_product_sku",
            )

            if st.button("Create Product", use_container_width=True, type="primary", key="create_product_btn"):
                # Purchase/selling price are treated as required here at the
                # page level and validated explicitly — NOT silently defaulted
                # to 0 — because an unentered price almost always means a
                # mistake, not an intentional free product. Opening stock and
                # the low-stock alert legitimately default to 0 when left
                # blank: a brand-new product with no stock recorded yet is a
                # normal, valid state (the products table's own DEFAULT 0
                # already treats this as acceptable).
                if not name or not name.strip():
                    st.error("Product name is required.")
                elif selling_price is None:
                    st.error("Please enter the Selling Price.")
                else:
                    product_id, msg = create_product(
                        business_id, user_id, acting_user_id(user_id), name, category, sku, unit,
                        purchase_price, selling_price, opening_stock or 0,
                        low_stock_threshold or 0, expiry_date,
                    )
                    if product_id:
                        st.success(f"'{name}' added.")
                        for _k in ("add_product_name", "add_product_category", "add_product_purchase_price",
                                   "add_product_selling_price", "add_product_opening_stock",
                                   "add_product_low_stock", "add_product_has_expiry",
                                   "add_product_expiry_date", "add_product_sku"):
                            st.session_state.pop(_k, None)
                        st.rerun()
                    else:
                        st.error(msg)

    st.divider()

    # ── Product list ────────────────────────────────────────────────────────
    try:
        products = get_products(business_id, user_id)
    except Exception as _e:
        st.error("Could not load products.")
        technical_details(_e)
        return

    if not products:
        st.info("No products yet. Add your first one above.")
        return

    for p in products:
        status = stock_status(p)
        exp_stat = expiry_status(p)

        with st.container(border=True):
            st.markdown(f"**{p['name']}**")
            st.caption(p["category"] or "No category")
            m1, m2 = st.columns(2)
            with m1:
                st.markdown(f"Stock: **{p['current_stock']:g} {p['unit']}**")
                if can("view_cost_prices"):
                    if snapshot_cost(p) is not None:
                        st.markdown(f"Cost: **\u20A6{p['purchase_price']:,.2f}**")
                    else:
                        st.markdown(":orange[Cost: **not set** \u26A0\uFE0F]")
                st.markdown(f"Selling: **\u20A6{p['selling_price']:,.2f}**")
            with m2:
                if status == "IN_STOCK":
                    st.markdown(f":green[**{_STATUS_LABEL[status]}**]")
                else:
                    st.markdown(f":red[**{_STATUS_LABEL[status]}**]")
                if exp_stat == "EXPIRED":
                    st.markdown(f":red[{_EXPIRY_LABEL[exp_stat]}]")
                elif exp_stat == "EXPIRING_SOON":
                    st.markdown(f":orange[{_EXPIRY_LABEL[exp_stat]}]")
                elif p["expiry_date"]:
                    st.caption(f"Expires {p['expiry_date'].strftime('%d %b %Y')}")
            b1, b2 = st.columns(2)
            with b1:
                if can("adjust_stock") and st.button("Adjust Stock", key=f"adj_{p['id']}", use_container_width=True):
                    st.session_state["_inv_detail_product_id"] = p["id"]
                    st.rerun()
            with b2:
                if st.button("View History", key=f"hist_{p['id']}", use_container_width=True):
                    st.session_state["_inv_detail_product_id"] = p["id"]
                    st.rerun()


def _render_product_detail(product_id, business_id, user_id):
    try:
        product = get_product(product_id, business_id, user_id)
    except Exception as _e:
        st.error("Could not load this product.")
        technical_details(_e)
        return
    if product is None:
        # Deleted, or never belonged to this business/user — don't trust
        # the stale id sitting in session_state.
        st.session_state["_inv_detail_product_id"] = None
        st.rerun()
        return

    if st.button("\u2190 Back to Products", key="inv_back_btn"):
        st.session_state["_inv_detail_product_id"] = None
        st.rerun()

    st.markdown(f"## {product['name']}")
    st.caption(product["category"] or "No category")
    st.markdown(f"Current stock: **{product['current_stock']:g} {product['unit']}**")

    if can("view_cost_prices"):
        if snapshot_cost(product) is not None:
            st.markdown(f"Cost per unit (average): **\u20A6{product['purchase_price']:,.2f}**")
        else:
            st.markdown(":orange[Cost per unit: **not set** \u2014 profit on this product's sales will show as incomplete.]")

    _flash = st.session_state.pop("_inv_flash", None)
    if _flash:
        st.success(_flash)

    _names = [n for n, ok in (("Adjust Stock", can("adjust_stock")), ("History", True),
                              ("Delete Product", can("delete_products")), ("Set Cost", can("set_product_cost"))) if ok]
    _tabs = dict(zip(_names, st.tabs(_names)))
    t1, t2, t3, t4 = (_tabs.get(n) for n in ("Adjust Stock", "History", "Delete Product", "Set Cost"))

    if t1 is not None:
        with t1:
            direction = st.radio("Action", ["Add stock", "Remove stock"], key="adj_direction", horizontal=True)
            reasons = ADD_REASONS if direction == "Add stock" else REMOVE_REASONS
            reason = st.selectbox("Reason", list(reasons.keys()), key="adj_reason")
            qty = st.number_input("Quantity", min_value=0.0, step=0.5, format="%.3f", key="adj_qty")

            is_purchase = (direction == "Add stock" and reason == "New delivery / Purchase")
            unit_cost = None
            if is_purchase:
                st.caption(
                    "This updates the product's average cost per unit, used for profit "
                    "reporting. Enter what you actually paid per unit for this delivery."
                )
                unit_cost = st.number_input(
                    "Unit Cost (\u20A6) \u2014 what you paid per unit",
                    min_value=0.0, value=None, step=0.01, format="%.2f",
                    placeholder="e.g. 500", key="adj_unit_cost",
                )

            if st.button("Confirm Adjustment", key="adj_confirm_btn", type="primary"):
                if is_purchase and unit_cost is None:
                    st.error("Enter the unit cost for this delivery (enter 0 if it was free).")
                else:
                    ok, msg = adjust_stock(
                        product_id, business_id, user_id, acting_user_id(user_id),
                        "add" if direction == "Add stock" else "remove",
                        qty, reason, unit_cost,
                        idempotency_key=get_key(f"adjust_{product_id}"),
                    )
                    if ok:
                        # Phase 5B-3: fresh reference AND cleared quantity, so a second
                        # tap can't silently apply the same adjustment again.
                        clear_key(f"adjust_{product_id}")
                        st.session_state["_inv_flash"] = msg
                        st.session_state.pop("adj_unit_cost", None)
                        st.session_state.pop("adj_qty", None)
                        st.rerun()
                    else:
                        st.error(msg)

    if t2 is not None:
        with t2:
            try:
                history = get_movement_history(product_id, business_id, user_id)
            except Exception as _e:
                st.error("Could not load history.")
                technical_details(_e)
                return
            if not history:
                st.caption("No movements recorded yet.")
            for m in history:
                with st.container(border=True):
                    st.markdown(
                        f"**{m['movement_type'].replace('_', ' ').title()}**"
                        f" \u2014 {m['created_at'].strftime('%d %b %Y %H:%M')}"
                    )
                    sign = "+" if m["quantity"] >= 0 else ""
                    st.caption(f"{sign}{m['quantity']:g} ({m['quantity_before']:g} \u2192 {m['quantity_after']:g})")
                    if m["note"]:
                        st.caption(f"Note: {m['note']}")
                    if m["recorded_by_username"]:
                        st.caption(f"Recorded by: {m['recorded_by_username']}")

    if t3 is not None:
        with t3:
            st.warning(
                f"Are you sure you want to remove **{product['name']}**? "
                f"This may affect how the product appears in your inventory records."
            )
            confirm = st.checkbox(
                "Yes, I'm sure I want to delete this product.",
                key="del_confirm_checkbox",
            )
            if st.button(
                "Delete Product", key="del_confirm_btn", type="primary",
                disabled=not confirm,
            ):
                action, msg = delete_product(product_id, business_id, user_id)
                if action:
                    st.success(msg)
                    st.session_state["_inv_detail_product_id"] = None
                    st.session_state.pop("del_confirm_checkbox", None)
                    st.rerun()
                else:
                    st.error(msg)

    if t4 is not None:
        with t4:
            st.caption(
                "Tell Budget Right what one unit of this product costs you now. This is used for FUTURE sales "
                "only \u2014 sales already recorded keep the cost they were made with. Enter 0 only if it "
                "genuinely costs you nothing."
            )
            new_cost = st.number_input(
                "Cost per unit (\u20A6)", min_value=0.0, value=None, step=0.01, format="%.2f",
                placeholder="e.g. 500", key="set_cost_value",
            )
            if st.button("Save cost", key="set_cost_btn", type="primary"):
                if new_cost is None:
                    st.error("Enter the cost per unit.")
                else:
                    ok, msg = set_product_cost(product_id, business_id, user_id, acting_user_id(user_id), new_cost,
                                               idempotency_key=get_key(f"setcost_{product_id}"))
                    if ok:
                        clear_key(f"setcost_{product_id}")
                        st.session_state.pop("set_cost_value", None)
                        st.session_state["_inv_flash"] = msg
                        st.rerun()
                    else:
                        st.error(msg)
