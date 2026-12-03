"""Long-range plan pages for the LongRange Planner dashboard (registered in streamlit_app.py).

setup() draws the top bar (data, forecast version, horizon, what-if, settings) and runs the plan once per rerun;
every page function then reads the result from C.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import ui

from longrange.engine import Scenario, run_plan
from longrange.forecast.accuracy import compare_versions_monthly
from longrange.io.importer import load_files
from longrange.io.template import template_bytes
from longrange.months import label
from longrange.reports import excel_report, pdf_report
from longrange.reports.ibp import ibp_workbook
from longrange.review import GROUPS as REVIEW_GROUPS
from longrange.review import agenda_markdown
from longrange.sample import build_sample

ACCENT, LIGHT, GREY, BRONZE = "#1F4E79", "#6F93B8", "#9AA5B1", "#7A6648"
RED, AMBER, GREEN = ui.RED, ui.AMBER, ui.GREEN
SEV_ICON = ui.SEV_ICON
POLICIES = {"single": "One level for all items", "abc_xyz": "By ABC / XYZ segment"}
C = SimpleNamespace()     # the current run: data, settings, plan result, ...


# ---------- data ----------
@st.cache_data(show_spinner=False)
def _load_upload(files: tuple[tuple[str, bytes], ...]):
    return load_files(dict(files))


@st.cache_data(show_spinner=False)
def _sample():
    return build_sample()


def _pct(v):
    return "–" if v is None or v != v else f"{v:.1f}%"


def _mon(m):
    return label(m) if isinstance(m, str) and m else "after horizon"


def _default(key, value):
    st.session_state.setdefault(key, value)


def _valid_list(key, options):
    ss = st.session_state
    if key in ss:
        ss[key] = [x for x in ss[key] if x in set(options)]


# ---------- top bar ----------
def setup() -> str:
    ss = st.session_state
    _default("g_lr_src", "Sample data")
    cols = None
    with st.container(key="topbar"):
        cols = st.columns([1.25, 1.1, 1.3, .9, 1.15, 1.05], vertical_alignment="bottom")
        with cols[0]:
            st.markdown('<div class="tb-brand">Long-range plan</div>',
                        unsafe_allow_html=True)
        with cols[1]:
            ui.topbar_label("Data")
            src_label = "Sample: Northfield" if ss["g_lr_src"] == "Sample data" else "Your upload"
            with st.popover(f"🗂️ {src_label}", width="stretch"):
                src = st.radio("Source", ["Sample data", "Upload Excel or CSV"], key="g_lr_src")
                if src == "Sample data":
                    st.caption("Northfield Skincare: a fictional cosmetics plant with 6 finished goods, 3 work centers, "
                               "2 current forecast versions and 2 archived ones for accuracy.")
                up = st.file_uploader("One .xlsx workbook, or CSV files named items.csv, forecast.csv …",
                                      type=["xlsx", "xlsm", "csv"], accept_multiple_files=True, key="lr_up",
                                      disabled=src == "Sample data")
                st.download_button("Download blank template", template_bytes(), "longrange_input_template.xlsx", width="stretch")
    issues = []
    if src == "Sample data":
        data = _sample()
        entity = "Northfield Skincare (sample, fictional)"
    else:
        if not up:
            st.info("Upload your data with **Data** in the top bar to start, or switch back to the sample data.")
            st.stop()
        data, issues = _load_upload(tuple((f.name, f.getvalue()) for f in up))
        entity = "Your data"
        errors = [i for i in issues if i.severity == "error"]
        if errors:
            st.error(f"{len(errors)} error(s) in the data. Open **Check the input data** under Settings & Data.")

    versions = data.forecast_versions()
    if data.settings.plan_start and not data.forecast.empty:   # hide archived versions with no future months
        future = data.forecast.loc[data.forecast["month"] >= data.settings.plan_start, "version"].unique()
        versions = [v for v in versions if v in future] or versions
    if not versions:
        st.error("No forecast versions found.")
        st.stop()
    s0 = data.settings
    default_v = s0.current_forecast if s0.current_forecast in versions else versions[-1]
    wcs = data.work_centers
    alt = data.routings.groupby("item_id")["work_center"].nunique() if not data.routings.empty else pd.Series(dtype=int)
    multi = alt[alt > 1].index.tolist()
    makes = data.items.loc[(data.items["replenishment"] == "make") & (data.items["item_type"] == "FG"), "item_id"].tolist()
    ev = data.events
    proposed = ev[ev["status"].astype(str).str.lower() == "proposed"] if not ev.empty else ev
    approved = ev[ev["status"].astype(str).str.lower() != "proposed"] if not ev.empty else ev

    # defaults (widgets below are created without a value, so presets and kept state apply without warnings)
    if ss.get("g_lr_ver") not in versions:
        ss["g_lr_ver"] = default_v
    hz_opts = list(range(6, 25))
    if ss.get("g_lr_hz") not in hz_opts:
        ss["g_lr_hz"] = min(max(int(s0.horizon_months), 6), 24)
    _default("g_lr_frozen", min(int(s0.frozen_months), 6))
    _default("g_lr_sl", min(max(float(s0.default_service_level), .8), .995))
    _default("g_lr_pol", s0.service_level_policy if s0.service_level_policy in POLICIES else "single")
    _default("g_lr_dem", 0)
    _default("g_lr_out", [])
    _default("g_lr_prop", False)
    _default("g_lr_excl", [])
    _valid_list("g_lr_out", makes)
    _valid_list("g_lr_excl", approved["event_id"].tolist() if len(approved) else [])
    for wc in wcs.itertuples():
        _default(f"g_lr_sh_{wc.work_center}", float(wc.shifts))

    def _n_whatif():
        n = int(ss["g_lr_dem"] != 0) + len(ss["g_lr_out"]) + int(ss["g_lr_prop"]) + len(ss["g_lr_excl"])
        n += sum(ss.get(f"g_lr_sh_{wc.work_center}") != float(wc.shifts) for wc in wcs.itertuples())
        for item in multi:
            o = data.routings[data.routings["item_id"] == item].sort_values("priority")["work_center"].tolist()
            n += ss.get(f"g_lr_rt_{item}", o[0]) != o[0]
        return n

    with cols[2]:
        ui.topbar_label("Forecast version")
        version = st.selectbox("Forecast version", versions, key="g_lr_ver", label_visibility="collapsed")
    with cols[3]:
        ui.topbar_label("Horizon")
        horizon = st.selectbox("Horizon", hz_opts, key="g_lr_hz", label_visibility="collapsed", format_func=lambda m: f"{m} months")
    with cols[4]:
        ui.topbar_label("Scenario")
        n = _n_whatif()
        with st.popover(f"🔀 What-if: {n} change{'s' if n != 1 else ''}" if n else "🔀 Base plan", width="stretch"):
            demand = st.slider("Demand change, all items", -30, 50, step=5, format="%d%%", key="g_lr_dem")
            shifts = {}
            if not wcs.empty:
                st.markdown("**Shifts per work center**")
                for wc in wcs.itertuples():
                    v = st.number_input(f"{wc.work_center} {wc.name}", 1.0, 3.0, step=1.0, key=f"g_lr_sh_{wc.work_center}")
                    if v != wc.shifts:
                        shifts[wc.work_center] = v
            routing = {}
            if multi:
                st.markdown("**Move items to another line**")
                for item in multi:
                    opts = data.routings[data.routings["item_id"] == item].sort_values("priority")["work_center"].tolist()
                    v = ui.choice(st.selectbox, item, opts, key=f"g_lr_rt_{item}", default=opts[0])
                    if v != opts[0]:
                        routing[item] = v
            outsource = st.multiselect("Outsource: buy these from a contract manufacturer instead", makes, key="g_lr_out")
            include_proposed, excluded = False, []
            if not ev.empty:
                st.markdown("**Demand events**")
                if len(proposed):
                    include_proposed = st.checkbox(f"Include proposed events ({len(proposed)})", key="g_lr_prop",
                                                   help="Promotions and launches Marketing or Sales have asked for, not yet approved at S&OP.")
                    st.caption(", ".join(f"{e.event_id} {e.event_type} {e.item_id}" for e in proposed.itertuples()))
                if len(approved):
                    excluded = st.multiselect("Leave out approved events", approved["event_id"].tolist(), key="g_lr_excl")
    with cols[5]:
        ui.topbar_label("Settings")
        with st.popover("⚙️ Plan settings", width="stretch"):
            frozen = st.slider("Frozen zone (months)", 0, 6, key="g_lr_frozen")
            service = st.slider("Service level for calculated safety stock", 0.80, 0.995, step=0.005, format="%.3f", key="g_lr_sl")
            policy = st.radio("Service level policy", list(POLICIES), format_func=POLICIES.get, key="g_lr_pol",
                              help="By segment uses the matrix on Set service levels. A service level or safety stock "
                                   "given on the item always wins.")

    settings = replace(s0, horizon_months=horizon, frozen_months=frozen, slushy_months=max(frozen, s0.slushy_months),
                       default_service_level=service, current_forecast=version, service_level_policy=policy)
    changed = bool(demand or shifts or routing or outsource or include_proposed or excluded)
    scen = Scenario(name="What-if" if changed else "Base plan", demand_factor=1 + demand / 100,
                    shifts=shifts, routing=routing, outsource=outsource,
                    include_proposed_events=include_proposed, excluded_events=excluded)
    try:
        r = run_plan(data, version=version, scenario=scen, settings=settings)
    except Exception as e:  # show data problems instead of a stack trace
        st.error(f"The plan could not run: {e}")
        st.stop()
    months = r.months
    C.__dict__.update(data=data, issues=issues, src=src, settings=settings, version=version, policy=policy, frozen=frozen,
                      changed=changed, r=r, S=r.summary(), months=months, mlabels=[label(m) for m in months], ORD=r.orders)
    return (f"{entity} · forecast <b>{r.version}</b>" + (f" vs {r.previous_version}" if r.previous_version else "")
            + f" · {label(months[0])} to {label(months[-1])} · {r.scenario.name}")


# ---------- shared charts ----------
def otif_chart(om, height=300):
    x = [label(m) for m in om["month"]]
    fig = go.Figure()
    fig.add_trace(go.Bar(x=x, y=om["otif_confirmed_pct"], name="OTIF vs confirmed date", marker_color=ACCENT,
                         hovertemplate="%{x}: %{y:.1f}% vs confirmed<extra></extra>"))
    fig.add_trace(go.Bar(x=x, y=om["otif_requested_pct"], name="OTIF vs requested date", marker_color=LIGHT,
                         hovertemplate="%{x}: %{y:.1f}% vs requested<extra></extra>"))
    fig.add_trace(go.Scatter(x=x, y=om["fill_rate_pct"], name="Fill rate (units)", mode="lines+markers",
                             line=dict(color="#2D6A73", width=2), hovertemplate="%{x}: fill rate %{y:.1f}%<extra></extra>"))
    fig.add_hline(y=C.settings.otif_target_pct, line_dash="dash", line_color=RED, annotation_text="OTIF target")
    return ui.fig_layout(fig, height, barmode="group", yaxis_range=[40, 105], yaxis_ticksuffix="%")


# ---------- alerts: where each one is fixed ----------
_ITEM = lambda a: {"lr_fc_item": a.ref}          # noqa: E731
_MPS = lambda a: {"lr_mps_item": a.ref}          # noqa: E731
ALERT_TARGET = {   # category: (group, page, state)
    "Forecast bias": ("lr_demand", "lr_acc", None), "Baseline gap": ("lr_demand", "lr_acc", None),
    "Forecast change": ("lr_demand", "lr_fc", _ITEM), "Event": ("lr_demand", "lr_fc", None),
    "Stock-out": ("lr_demand", "lr_fc", _ITEM),
    "Capacity": ("lr_supply", "lr_cap", lambda a: {"lr_cap_wc": a.ref, "lr_cap_month": a.month}),
    "Late release": ("lr_supply", "lr_mps", _MPS), "Release now": ("lr_supply", "lr_mps", None),
    "Order change": ("lr_supply", "lr_mps", _MPS),
    "Shortage": ("lr_inventory", "lr_mps", _MPS), "Safety stock": ("lr_inventory", "lr_mps", _MPS),
    "E&O risk": ("lr_inventory", "lr_mps", _MPS),
    "OTIF": ("lr_orders", "lr_otif", None), "Order at risk": ("lr_orders", "lr_promise", None),
    "Past due order": ("lr_orders", "lr_promise", None),
    "Attainment": ("lr_review", "lr_attain", None),
    "Data health": ("lr_data", "lr_health", lambda a: {"lr_dh_failed": True}), "Data": ("lr_data", "lr_check", None),
}


def alerts_by_group() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for a in C.r.alerts.itertuples():
        grp, page, fn = ALERT_TARGET.get(a.category, ("lr_supply", "lr_alerts", None))
        out.setdefault(grp, []).append({"text": a.message, "severity": a.severity, "page": page,
                                        "state": fn(a) if fn else {}})
    return out


# ---------- Home ----------
def page_home():
    S, s = C.S, C.settings
    ui.guide_panel("lr", "Pages are grouped by the question they answer, in the order of the monthly planning cycle. "
                   "The sample is Northfield Skincare, a fictional cosmetics plant.")
    st.markdown('<div class="sec">Plan at a glance</div>', unsafe_allow_html=True)
    crit, warn = S["alerts_critical"], S["alerts_warning"]
    pk = S["peak_load_pct"]
    pk_status = "Red" if pk > s.capacity_critical_pct else ("Amber" if pk > s.capacity_warning_pct else "Green")
    otif = S["otif_confirmed_pct"]
    t = s.otif_target_pct
    ui.glance([
        ("Critical alerts", str(crit), "Red" if crit else "Green", "Alerts that block the plan.", f"{warn} warnings"),
        ("Peak load", f"{pk:.0f}%", pk_status, "Highest work center load in the horizon.",
         f"{S['peak_load_wc']} {label(S['peak_load_month'])}" if S["peak_load_month"] else None),
        ("OTIF", _pct(otif), ui.status_by(otif, lambda v: v >= t, lambda v: v >= t - 10),
         f"Against confirmed dates, last {s.otif_months} months of shipped lines.", f"vs confirmed · target {t:.0f}%"),
        ("Inventory value", f"${S['inventory_value_start'] / 1000:,.0f}k", "Neutral", "All items at standard cost.",
         f"${S['inventory_value_end'] / 1000:,.0f}k by {label(C.months[-1])}"),
        ("E&O risk items", str(S["eo_risk_items"]), "Amber" if S["eo_risk_items"] else "Green",
         "Items above the excess coverage limit.", None),
        ("Data health", _pct(S["data_health_score"]),
         ui.status_by(S["data_health_score"], lambda v: v >= 90, lambda v: v >= 75), "Checks passed, weighted by severity.", None),
    ])
    st.markdown('<div class="sec" style="margin-top:.8rem">The five areas</div>', unsafe_allow_html=True)
    al = alerts_by_group()
    groups = ui.groups_of("lr", with_data=False)
    cards = [_card_demand, _card_supply, _card_inventory, _card_orders, _card_review]
    slots = [*zip(groups, cards, strict=True), (None, None)]
    for row in range(0, len(slots), 3):
        cols = st.columns(3)
        for col, (g, fn) in zip(cols, slots[row:row + 3], strict=False):
            with col:
                if g is None:
                    _card_top(al)
                else:
                    with st.container(key=f"card_{g.key}"):
                        fn(g)
                        ui.alert_list(al.get(g.key, []), g.key)
                        ui.open_link(g)
    ui.guide_reopen("lr")


def _card_demand(g):
    r, s = C.r, C.settings
    bs = r.bias_summary
    if bs.empty:
        ui.card_head(g, "Not set up", "–", "Lag-1 forecast bias (needs sales history and earlier versions)")
    else:
        w = bs.loc[bs["bias"].abs().idxmax()]
        lim = s.bias_alert_pct / 100
        status = "Green" if not bs["flag"].any() else ("Amber" if abs(w["bias"]) < 2 * lim else "Red")
        ui.card_head(g, status, f"{w['bias']:+.0%}", f"Worst lag-1 bias · {w['item_id']}",
                     f"{int(bs['flag'].sum())} of {len(bs)} items outside ±{s.bias_alert_pct:.0f}%")
    fg = r.items.loc[r.items["item_type"] == "FG", "item_id"]
    h = C.data.sales_history
    h = h[h["item_id"].isin(fg)].groupby("month")["qty"].sum().tail(9)
    f = r.planned_forecast[r.planned_forecast["item_id"].isin(fg)].groupby("month")["qty"].sum().head(9)
    fig = go.Figure()
    fig.add_trace(go.Bar(x=[label(m) for m in h.index], y=h.values, marker_color=ui.tint(g.color, .35)))
    fig.add_trace(go.Scatter(x=[label(m) for m in f.index], y=f.values, line=dict(color=g.color, width=2), mode="lines"))
    ui.card_chart(fig, "Finished goods: sales (bars) and plan demand (line), units")


def _card_supply(g):
    r, S, s = C.r, C.S, C.settings
    pk = S["peak_load_pct"]
    status = "Red" if pk > s.capacity_critical_pct else ("Amber" if pk > s.capacity_warning_pct else "Green")
    ui.card_head(g, status, f"{pk:.0f}%", f"Peak load · {S['peak_load_wc']} {label(S['peak_load_month'])}" if S["peak_load_month"] else "Peak load",
                 f"{S['overloaded_months']} work-center months over capacity · {S['planned_orders']} planned orders")
    if S["peak_load_wc"]:
        cap = r.capacity[r.capacity["work_center"] == S["peak_load_wc"]]
        col = [RED if v > s.capacity_critical_pct else (AMBER if v > s.capacity_warning_pct else g.color) for v in cap["load_pct"]]
        fig = go.Figure(go.Bar(x=[label(m) for m in cap["month"]], y=cap["load_pct"], marker_color=col))
        fig.add_hline(y=100, line_dash="dot", line_color=ui.INK2, line_width=1)
        ui.card_chart(fig, f"{S['peak_load_wc']} load % by month (amber over {s.capacity_warning_pct:.0f}%, red over {s.capacity_critical_pct:.0f}%)")


def _card_inventory(g):
    S = C.S
    status = "Red" if S["fg_shortage_items"] else ("Amber" if S["eo_risk_items"] else "Green")
    a, b = S["inventory_value_start"], S["inventory_value_end"]
    arrow = "▼" if b < a else "▲"
    ui.card_head(g, status, f"${a / 1000:,.0f}k", "Inventory value now",
                 f"{arrow} to ${b / 1000:,.0f}k by {label(C.months[-1])} · {S['eo_risk_items']} E&O risk items")
    val = C.r.inventory.groupby("month")["inventory_value"].sum()
    fig = go.Figure(go.Scatter(x=[label(m) for m in val.index], y=val.values / 1000, fill="tozeroy", mode="lines",
                               line=dict(color=g.color, width=2), fillcolor=ui.tint(g.color, .18)))
    ui.card_chart(fig, "Projected inventory value, $k")


def _card_orders(g):
    ORD, s = C.ORD, C.settings
    if ORD is None:
        ui.card_head(g, "Not set up", "–", "OTIF needs an order_lines table")
        return
    k, t = ORD.kpis, s.otif_target_pct
    v = k["otif_confirmed_pct"]
    ui.card_head(g, ui.status_by(v, lambda x: x >= t, lambda x: x >= t - 10), _pct(v), f"OTIF vs confirmed date (target {t:.0f}%)",
                 f"{_pct(k['otif_requested_pct'])} vs requested · {k['at_risk_lines']} open lines at risk")
    om = ORD.otif_month
    if len(om):
        fig = go.Figure(go.Scatter(x=[label(m) for m in om["month"]], y=om["otif_confirmed_pct"], mode="lines+markers",
                                   line=dict(color=g.color, width=2),
                                   marker=dict(color=[RED if x < t else g.color for x in om["otif_confirmed_pct"]], size=6)))
        fig.add_hline(y=t, line_dash="dot", line_color=ui.INK2, line_width=1)
        ui.card_chart(fig, "OTIF vs confirmed % by month, dotted target")


def _card_review(g):
    r, S, s = C.r, C.S, C.settings
    t = s.attainment_target_pct
    v = S["absolute_attainment_pct"]
    n = 0 if r.review is None else len(r.review)
    ui.card_head(g, ui.status_by(v, lambda x: x >= t, lambda x: x >= t - 5), _pct(v), "Absolute plan attainment, last 3 months",
                 f"target {t:.0f}% · {n} supply review agenda items")
    am = r.attainment_month.sort_values("month") if not r.attainment_month.empty else None
    if am is not None:
        fig = go.Figure(go.Scatter(x=[label(m) for m in am["month"]], y=am["absolute_attainment_pct"], mode="lines+markers",
                                   line=dict(color=g.color, width=2),
                                   marker=dict(color=[RED if x < t else g.color for x in am["absolute_attainment_pct"]], size=6)))
        fig.add_hline(y=t, line_dash="dot", line_color=ui.INK2, line_width=1)
        ui.card_chart(fig, "Absolute attainment % by month, dotted target")


def _card_top(al):
    with st.container(key="card_top"):
        st.markdown(f'<div class="card-title" style="color:{ui.NAVY}">Top alerts today</div>'
                    '<div class="card-q">The worst open alert in each area. Click one to open the page that fixes it.</div>',
                    unsafe_allow_html=True)
        any_ = False
        for g in ui.groups_of("lr"):
            items = al.get(g.key, [])
            if not items:
                continue
            any_ = True
            st.markdown(f'<div class="chip-row"><span class="chip" style="background:{g.color}">{g.title}</span></div>',
                            unsafe_allow_html=True)
            ui.alert_list(items, f"top_{g.key}", limit=1)
        if not any_:
            st.markdown('<div class="ok">✓ Nothing open</div>', unsafe_allow_html=True)
        ui.open_link_page("lr_alerts", "See all alerts")


# ---------- Alerts ----------
def page_alerts():
    r = C.r
    sev = st.multiselect("Severity", ["Critical", "Warning", "Info"], ["Critical", "Warning", "Info"])
    cats = sorted(r.alerts["category"].unique().tolist()) if not r.alerts.empty else []
    cat = st.multiselect("Area", cats, cats)
    al = r.alerts[r.alerts["severity"].isin(sev) & r.alerts["category"].isin(cat)].copy()
    al["month"] = al["month"].map(lambda m: label(m) if m else "")
    al.insert(0, "", al["severity"].map(SEV_ICON))
    st.dataframe(al, width="stretch", hide_index=True, height=520,
                 column_config={"message": st.column_config.TextColumn(width="large"),
                                "suggested_action": st.column_config.TextColumn(width="medium")})


# ---------- Forecast ----------
def page_forecast():
    r, data, months, mlabels = C.r, C.data, C.months, C.mlabels
    items_fg = r.items.loc[r.items["item_type"] == "FG", "item_id"].tolist()
    cA, cB = st.columns([1, 3])
    with cA:
        pick = ui.choice(st.selectbox, "Item", ["All finished goods", *items_fg], key="lr_fc_item")
        show_stat = st.checkbox("Statistical baseline", True)
        show_prev = st.checkbox("Previous version", True)
    with cB:
        hist = data.sales_history
        fc = data.forecast
        if pick != "All finished goods":
            hist, fc = hist[hist["item_id"] == pick], fc[fc["item_id"] == pick]
            stat = r.stat_forecast[r.stat_forecast["item_id"] == pick] if not r.stat_forecast.empty else pd.DataFrame()
        else:
            hist, fc = hist[hist["item_id"].isin(items_fg)], fc[fc["item_id"].isin(items_fg)]
            stat = r.stat_forecast[r.stat_forecast["item_id"].isin(items_fg)] if not r.stat_forecast.empty else pd.DataFrame()
        fig = go.Figure()
        h = hist.groupby("month")["qty"].sum()
        if len(h):
            fig.add_trace(go.Bar(x=[label(m) for m in h.index], y=h.values, name="Actual sales", marker_color=GREY))
            so = r.stockouts[r.stockouts["item_id"].isin(hist["item_id"].unique())] if not r.stockouts.empty else r.stockouts
            if not so.empty:
                lost = so.groupby("month")["lost_qty"].sum().reindex(h.index, fill_value=0)
                fig.add_trace(go.Bar(x=[label(m) for m in lost.index], y=lost.values, name="Lost to stock-out (estimated)",
                                     marker=dict(color="rgba(0,0,0,0)", line=dict(color=RED, width=1.5), pattern_shape="/",
                                                 pattern_fgcolor=RED),
                                     hovertemplate="%{x}: about %{y:,.0f} lost<extra></extra>"))
                fig.update_layout(barmode="stack")
        cur = fc[fc["version"] == r.version].groupby("month")["qty"].sum()
        fig.add_trace(go.Scatter(x=[label(m) for m in cur.index], y=cur.values, name=r.version, line=dict(color=ACCENT, width=3)))
        if show_prev and r.previous_version:
            pv = fc[fc["version"] == r.previous_version].groupby("month")["qty"].sum()
            fig.add_trace(go.Scatter(x=[label(m) for m in pv.index], y=pv.values, name=r.previous_version,
                                     line=dict(color=BRONZE, dash="dash")))
        if show_stat and not stat.empty:
            sv = stat.groupby("month")["qty"].sum()
            fig.add_trace(go.Scatter(x=[label(m) for m in sv.index], y=sv.values, name="Statistical baseline",
                                     line=dict(color="#2D6A73", dash="dot")))
        keep_items = items_fg if pick == "All finished goods" else [pick]
        pf = r.planned_forecast[r.planned_forecast["item_id"].isin(keep_items)].groupby("month")["qty"].sum()
        cur_h = cur[cur.index.isin(pf.index)]
        if len(pf) and not np.allclose(pf.reindex(cur_h.index).fillna(0).values, cur_h.values):
            fig.add_trace(go.Scatter(x=[label(m) for m in pf.index], y=pf.values, name="Plan demand (what-if + events)",
                                     line=dict(color="#5E5A7A", width=2)))
        st.plotly_chart(ui.fig_layout(fig, 380, yaxis_title="units"), width="stretch")

    st.subheader("Demand events")
    if r.events.empty:
        st.info("No events loaded. Add an 'events' sheet to plan promotions, launches and delistings on top of the forecast.")
    else:
        st.caption("Events sit on top of the consensus forecast: forecast × (1 + lift %) + extra units. "
                   "Approved events are in the plan; proposed ones are shown here but only planned when you include them "
                   "under What-if in the top bar.")
        imp = r.event_impact[r.event_impact["item_id"].isin(keep_items)]
        if not imp.empty:
            fig = go.Figure()
            for i, (eid, g) in enumerate(imp.groupby("event_id", sort=False)):
                gm = g.groupby("month")["event_qty"].sum().reindex(months, fill_value=0)
                fig.add_trace(go.Bar(x=mlabels, y=gm.values, name=f"{eid}{'' if g['applied'].iloc[0] else ' (not in plan)'}",
                                     marker_color=ui.SERIES[i % len(ui.SERIES)], opacity=1 if g["applied"].iloc[0] else .45))
            st.plotly_chart(ui.fig_layout(fig, 260, barmode="relative", yaxis_title="units vs forecast"), width="stretch")
        st.dataframe(r.events, hide_index=True, width="stretch",
                     column_config={"applied": st.column_config.CheckboxColumn("in plan"),
                                    "units": st.column_config.NumberColumn(format="%+d"),
                                    "in_frozen_zone": st.column_config.CheckboxColumn("starts in frozen zone"),
                                    "first_month": st.column_config.TextColumn("from"), "last_month": st.column_config.TextColumn("to")})
    st.subheader("Forecast bridge")
    if r.forecast_bridge.empty:
        st.info("Load a second forecast version to compare.")
    else:
        st.caption(f"{r.version} vs {r.previous_version}, over the months both versions cover.")
        st.dataframe(r.forecast_bridge, hide_index=True, width="stretch",
                     column_config={"change_pct": st.column_config.NumberColumn("change %", format="%.1f%%"),
                                    "previous": st.column_config.NumberColumn(format="%d"),
                                    "current": st.column_config.NumberColumn(format="%d"),
                                    "change": st.column_config.NumberColumn(format="%+d")})
    if r.previous_version:
        cm = compare_versions_monthly(data.forecast, r.version, r.previous_version)
        with st.expander("Monthly totals by version"):
            st.dataframe(cm, hide_index=True, width="stretch")
    if not r.stat_forecast.empty:
        stat_ver = r.stat_forecast.copy()
        stat_ver["version"] = f"STAT-{months[0]}"
        st.download_button("Download the statistical baseline as a forecast version (CSV)", stat_ver.to_csv(index=False).encode(),
                           f"STAT-{months[0]}.csv")


# ---------- Accuracy and bias ----------
def page_accuracy():
    r, settings, months = C.r, C.settings, C.months
    st.subheader(f"Forecast bias, last {settings.bias_months} months (lag 1)")
    bs, bd = r.bias_summary, r.bias_detail
    if bs.empty:
        st.info("Needs actual sales for recent months and the forecast version that planned each month "
                "(e.g. FC-2026-10 for November). Load your earlier versions to see bias.")
    else:
        lim = settings.bias_alert_pct
        st.caption(f"Each month is judged against the version used to plan it: the one made the month before. "
                   f"Bias = Σ(forecast − actual) ÷ Σ actual. Positive = over-forecast (excess, E&O), negative = "
                   f"under-forecast (shortages). Flag outside ±{lim:.0f}%.")
        order = bs["item_id"].tolist()
        fig = go.Figure(go.Bar(x=order, y=bs["bias"] * 100,
                               marker_color=[RED if f else (LIGHT if b < 0 else ACCENT) for f, b in zip(bs["flag"], bs["bias"], strict=True)],
                               text=[f"{b:+.1%}" for b in bs["bias"]], textposition="outside",
                               hovertemplate="%{x}: %{y:+.1f}%<extra></extra>"))
        fig.add_hrect(y0=-lim, y1=lim, fillcolor="#E6F4EA", opacity=.5, line_width=0)
        fig.add_hline(y=0, line_color=GREY)
        ymax = max(lim * 1.6, float((bs["bias"].abs() * 100).max()) * 1.3)
        st.plotly_chart(ui.fig_layout(fig, 300, yaxis_ticksuffix="%", yaxis_range=[-ymax, ymax], showlegend=False), width="stretch")
        piv = bd.pivot_table(index="item_id", columns="month", values="error_pct", aggfunc="sum") * 100
        piv.columns = [label(m) for m in piv.columns]
        tbl = bs.set_index("item_id")[["bias", "wmape", "forecast", "actual", "flag"]].copy()
        tbl[["bias", "wmape"]] *= 100
        tbl = piv.join(tbl).loc[order].reset_index()
        cfg = {c: st.column_config.NumberColumn(c, format="%+.1f%%") for c in piv.columns}
        cfg.update({"bias": st.column_config.NumberColumn(f"{settings.bias_months}-month bias", format="%+.1f%%"),
                    "wmape": st.column_config.NumberColumn("WMAPE", format="%.1f%%"),
                    "forecast": st.column_config.NumberColumn(format="localized"),
                    "actual": st.column_config.NumberColumn(format="localized"),
                    "flag": st.column_config.CheckboxColumn(f"outside ±{lim:.0f}%")})
        st.dataframe(tbl, hide_index=True, width="stretch", column_config=cfg)
        st.caption("Month columns = that month's error % against its lag-1 version. One big month can be a one-off "
                   "or a stock-out; the same sign every month is bias to fix at the source.")
        so = bd[bd["stockout_days"] > 0]
        if len(so):
            st.warning("Stock-out months in this window: " + "; ".join(
                f"{x.item_id} {label(x.month)}: {x.stockout_days:.0f} days out, {x.recorded:,.0f} sold, "
                f"demand estimated at {x.actual:,.0f}" for x in so.itertuples())
                + ". Bias uses the estimated demand, so the stock-out does not look like an over-forecast.")
        with st.expander("Which version planned each month"):
            st.dataframe(bd.assign(month=bd["month"].map(label), error_pct=bd["error_pct"] * 100, actual=bd["actual"].round(),
                                   error=bd["error"].round()), hide_index=True,
                         width="stretch", column_config={"error_pct": st.column_config.NumberColumn("error %", format="%+.1f%%")})
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Statistical baseline")
        if r.stat_details:
            st.dataframe(pd.DataFrame([{"item": d.item_id, "method": d.method, "months of history": d.history_months,
                                        "holdout WMAPE": None if d.holdout_wmape is None else d.holdout_wmape * 100}
                                       for d in r.stat_details]), hide_index=True, width="stretch",
                         column_config={"holdout WMAPE": st.column_config.NumberColumn(format="%.1f%%")})
            st.caption("Each item uses the method with the lowest error on the last 6 months of history.")
        else:
            st.info("Add sales history to get a statistical baseline.")
    with c2:
        st.subheader("Forecast accuracy")
        if r.accuracy.empty:
            st.info("Accuracy needs forecast versions that overlap months with actual sales.")
        else:
            acc = r.accuracy.copy()
            acc["wmape"] *= 100
            acc["bias"] *= 100
            st.dataframe(acc, hide_index=True, width="stretch",
                         column_config={"wmape": st.column_config.NumberColumn("WMAPE", format="%.1f%%"),
                                        "bias": st.column_config.NumberColumn("bias", format="%+.1f%%")})
    if not r.baseline_gaps.empty:
        lim = settings.baseline_gap_alert_pct
        st.subheader(f"Consensus vs baseline ({r.version}, {len(months)} months)")
        gp = r.baseline_gaps.assign(gap=r.baseline_gaps["gap"] * 100, max_month_gap=r.baseline_gaps["max_month_gap"] * 100,
                                    max_month=r.baseline_gaps["max_month"].map(label))
        st.dataframe(gp[["item_id", "consensus", "baseline", "gap", "max_month", "max_month_gap", "flag"]],
                     hide_index=True, width="stretch",
                     column_config={"consensus": st.column_config.NumberColumn(format="localized"),
                                    "baseline": st.column_config.NumberColumn(format="localized"),
                                    "gap": st.column_config.NumberColumn("gap, horizon", format="%+.1f%%"),
                                    "max_month": st.column_config.TextColumn("largest month"),
                                    "max_month_gap": st.column_config.NumberColumn("gap that month", format="%+.0f%%"),
                                    "flag": st.column_config.CheckboxColumn(f"outside ±{lim:.0f}%")})
        st.caption(f"Gap = consensus ÷ baseline − 1. Beyond ±{lim:.0f}% over the horizon needs a known event to "
                   "explain it. Big single-month gaps at a sale or launch are normal for methods without seasonality.")


# ---------- MPS / MRP ----------
def page_mps():
    r, mlabels, frozen = C.r, C.mlabels, C.frozen
    names = dict(zip(r.items["item_id"], r.items["description"], strict=False))
    item = ui.choice(st.selectbox, "Item", r.items["item_id"].tolist(), key="lr_mps_item",
                     format_func=lambda i: f"{i} · {names.get(i, '')}")
    tp = r.time_phased[r.time_phased["item_id"] == item]
    fig = go.Figure()
    fig.add_trace(go.Bar(x=mlabels, y=tp["gross_requirement"], name="Gross requirement", marker_color=GREY))
    fig.add_trace(go.Bar(x=mlabels, y=tp["scheduled_receipts"], name="Existing orders", marker_color=LIGHT))
    fig.add_trace(go.Bar(x=mlabels, y=tp["planned_receipts"], name="New planned orders", marker_color=ACCENT))
    fig.add_trace(go.Scatter(x=mlabels, y=tp["projected_available"], name="Projected available", line=dict(color=ui.INK, width=3)))
    fig.add_trace(go.Scatter(x=mlabels, y=tp["safety_stock"], name="Safety stock", line=dict(color=RED, dash="dash")))
    if frozen:
        fig.add_vrect(x0=-0.5, x1=frozen - 0.5, fillcolor="#EAEFF2", opacity=.6, line_width=0, annotation_text="Frozen",
                      annotation_position="top left")
    st.plotly_chart(ui.fig_layout(fig, 400, barmode="group"), width="stretch")
    grid = tp.set_index("month")[["forecast", "sales_orders", "independent_demand", "dependent_demand", "gross_requirement",
                                  "scheduled_receipts", "planned_receipts", "planned_releases", "projected_available", "safety_stock"]].T
    grid.columns = mlabels
    st.dataframe(grid.round(0), width="stretch")
    ss_row = r.safety[r.safety["item_id"] == item].iloc[0]
    st.caption(f"Safety stock {ss_row['safety_stock']:,.0f}: {ss_row['method']}.")
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("New planned orders")
        po = r.planned_orders.drop(columns=["release_index", "due_index"])
        only = st.checkbox("Only this item", True)
        st.dataframe(po[po["item_id"] == item] if only else po, hide_index=True, width="stretch", height=300)
    with c2:
        st.subheader("Changes to existing orders")
        if r.action_messages.empty:
            st.success("No changes suggested.")
        else:
            st.dataframe(r.action_messages, hide_index=True, width="stretch", height=300)


# ---------- Capacity ----------
def page_capacity():
    r, months, mlabels = C.r, C.months, C.mlabels
    cap = r.capacity.pivot_table(index="work_center", columns="month", values="load_pct", sort=False)
    z = cap.to_numpy()
    fig = go.Figure(go.Heatmap(z=z, x=mlabels, y=cap.index, text=np.round(z).astype(int), texttemplate="%{text}%",
                               colorscale=[[0, "#F4F6F9"], [.6, "#E6F4EA"], [.75, "#FDF3E3"], [.85, "#F3B9B9"], [1, RED]],
                               zmin=0, zmax=max(130, float(np.nanmax(z)) if z.size else 130), showscale=False,
                               hovertemplate="%{y} %{x}: %{z:.0f}%<extra></extra>"))
    st.subheader("Load by work center and month")
    st.plotly_chart(ui.fig_layout(fig, 60 + 46 * len(cap), yaxis_autorange="reversed"), width="stretch")
    st.dataframe(r.utilization, hide_index=True, width="stretch",
                 column_config={"avg_load_pct": st.column_config.NumberColumn("average load", format="%.0f%%"),
                                "peak_load_pct": st.column_config.NumberColumn("peak load", format="%.0f%%")})
    wcs = r.capacity["work_center"].unique().tolist()
    peak_wc = r.utilization.iloc[int(r.utilization["peak_load_pct"].values.argmax())]["work_center"] if not r.utilization.empty else None
    wc = ui.choice(st.selectbox, "Work center", wcs, key="lr_cap_wc", default=peak_wc)
    g = r.capacity[r.capacity["work_center"] == wc]
    det = r.capacity_detail[r.capacity_detail["work_center"] == wc]
    fig = go.Figure()
    for itm, gi in det.groupby("item_id"):
        h = gi.groupby("month")["hours"].sum().reindex(months, fill_value=0)
        fig.add_trace(go.Bar(x=mlabels, y=h.values, name=itm))
    fig.add_trace(go.Scatter(x=mlabels, y=g["available_hours"], name="Available hours", line=dict(color=RED, width=2, dash="dash")))
    st.plotly_chart(ui.fig_layout(fig, 420, barmode="stack", yaxis_title="hours"), width="stretch")
    st.caption("Stacked bars show required hours by item; above the dashed line, the plan is not feasible. "
               "Try What-if in the top bar: shifts, moving items to another line, or outsourcing.")
    mm = ui.choice(st.select_slider, "Breakdown for month", months, key="lr_cap_month",
                   default=g.loc[g["load_pct"].idxmax(), "month"], format_func=label)
    st.dataframe(det[det["month"] == mm].sort_values("hours", ascending=False).round({"hours": 1}), hide_index=True, width="stretch",
                 column_config={"qty": st.column_config.NumberColumn(format="localized")})


# ---------- Inventory ----------
def page_inventory():
    r, mlabels = C.r, C.mlabels
    inv = r.inventory.copy()
    inv["weeks_of_coverage"] = inv["weeks_of_coverage"].replace([np.inf, -np.inf], np.nan)
    types = st.multiselect("Item types", sorted(r.items["item_type"].unique()), ["FG"])
    keep = r.items.loc[r.items["item_type"].isin(types), "item_id"]
    inv = inv[inv["item_id"].isin(keep)]
    woc = inv.pivot_table(index="item_id", columns="month", values="weeks_of_coverage", sort=False)
    z = woc.to_numpy()
    fig = go.Figure(go.Heatmap(z=z, x=mlabels, y=woc.index, text=np.where(np.isnan(z), "", np.round(z, 1).astype(str)),
                               texttemplate="%{text}", colorscale=[[0, "#F3B9B9"], [.15, "#FFFFFF"], [.6, "#FFFFFF"], [1, "#F2CF8F"]],
                               zmin=0, zmax=40, showscale=False, hovertemplate="%{y} %{x}: %{z:.1f} weeks<extra></extra>"))
    st.subheader("Weeks of coverage")
    st.plotly_chart(ui.fig_layout(fig, 70 + 32 * len(woc), yaxis_autorange="reversed"), width="stretch")
    st.caption("Red = low coverage, amber = high coverage (possible excess). Last 3 months are blank where demand beyond the horizon is unknown.")
    val = inv.groupby("month")["inventory_value"].sum()
    fig = go.Figure(go.Scatter(x=[label(m) for m in val.index], y=val.values, fill="tozeroy", line=dict(color=ACCENT),
                               fillcolor=ui.tint(ACCENT, .15)))
    st.subheader("Projected inventory value")
    st.plotly_chart(ui.fig_layout(fig, 280, yaxis_tickprefix="$"), width="stretch")
    st.subheader("Items needing attention")
    att = inv[inv["status"] != "Healthy"].sort_values(["item_id", "month"]).groupby("item_id").head(1)
    st.dataframe(att, hide_index=True, width="stretch")
    with st.expander("Safety stock by item"):
        st.dataframe(r.safety, hide_index=True, width="stretch")


def page_segments():
    r, settings = C.r, C.settings
    seg = r.segments
    if seg.empty:
        st.info("Segmentation needs finished goods with a forecast and unit cost.")
        return
    st.caption(f"ABC by forecast value, next 12 months (A = first {settings.abc_a_share:.0%}, B = next "
               f"{settings.abc_b_share - settings.abc_a_share:.0%}). XYZ by forecast error ÷ average demand "
               f"(X ≤ {settings.xyz_x_max_cv:.0%}, Y ≤ {settings.xyz_y_max_cv:.0%}, Z above). "
               f"Policy now: **{POLICIES[C.policy]}** (change it under Settings in the top bar).")
    cm1, cm2 = st.columns([2, 3])
    with cm1:
        grid = [[getattr(settings, f"sl_{a.lower()}{x.lower()}") for x in "XYZ"] for a in "ABC"]
        names = [[", ".join(seg.loc[seg["segment"] == a + x, "item_id"]) for x in "XYZ"] for a in "ABC"]
        text = [[f"{grid[i][j]:.0%}<br><span style='font-size:10px'>{names[i][j]}</span>" for j in range(3)] for i in range(3)]
        fig = go.Figure(go.Heatmap(z=grid, x=["X steady", "Y variable", "Z erratic"], y=["A high value", "B", "C low value"],
                                   text=text, texttemplate="%{text}", colorscale=[[0, "#F4F6F9"], [1, ui.tint("#2D6A73", .45)]],
                                   showscale=False, hovertemplate="%{y} / %{x}: %{z:.0%}<extra></extra>"))
        st.plotly_chart(ui.fig_layout(fig, 300, yaxis_autorange="reversed"), width="stretch")
        st.caption("Target service level per segment, with the items in each cell.")
    with cm2:
        show = seg[["item_id", "abc_calculated", "abc", "error_cv", "xyz", "segment", "matrix_service_level",
                    "plan_safety_stock", "matrix_safety_stock", "plan_method"]]
        st.dataframe(show, hide_index=True, width="stretch",
                     column_config={"abc_calculated": st.column_config.TextColumn("ABC calc"),
                                    "abc": st.column_config.TextColumn("ABC used"),
                                    "error_cv": st.column_config.NumberColumn("error CV", format="%.2f"),
                                    "matrix_service_level": st.column_config.NumberColumn("segment SL", format="percent"),
                                    "plan_safety_stock": st.column_config.NumberColumn("SS in plan", format="localized"),
                                    "matrix_safety_stock": st.column_config.NumberColumn("SS at segment SL", format="localized"),
                                    "plan_method": st.column_config.TextColumn("SS method")})
        st.caption("ABC used = the class on the item if given, otherwise the calculated one. "
                   "Compare 'SS in plan' with 'SS at segment SL' to find items with too much or too little buffer.")
    with st.expander("Value ranking (Pareto)"):
        fig = go.Figure()
        fig.add_trace(go.Bar(x=seg["item_id"], y=seg["annual_value"], name="Forecast value, 12 months",
                             marker_color=[{"A": ACCENT, "B": LIGHT, "C": GREY}[a] for a in seg["abc_calculated"]]))
        fig.add_trace(go.Scatter(x=seg["item_id"], y=seg["cum_share_pct"], name="Cumulative share", yaxis="y2",
                                 line=dict(color=BRONZE)))
        st.plotly_chart(ui.fig_layout(fig, 300, yaxis_tickprefix="$",
                                      yaxis2=dict(overlaying="y", side="right", range=[0, 105], ticksuffix="%", showgrid=False)),
                        width="stretch")


# ---------- Orders ----------
def _no_orders():
    st.info("Add an order_lines table (open and shipped customer order lines) to see OTIF, backlog and order promising.")


def page_promise():
    ORD, settings = C.ORD, C.settings
    if ORD is None:
        return _no_orders()
    k = ORD.kpis
    c = st.columns(4)
    c[0].metric("Open backlog", f"${k['backlog_value'] / 1000:,.0f}k", f"{k['open_lines']} lines", delta_color="off", **ui.NOARROW)
    c[1].metric("Past-due lines", k["past_due_lines"], f"${k['past_due_value'] / 1000:,.0f}k", delta_color="off", **ui.NOARROW)
    c[2].metric("Lines at risk", k["at_risk_lines"], f"${k['at_risk_value'] / 1000:,.0f}k", delta_color="off", **ui.NOARROW)
    c[3].metric("OTIF vs confirmed", _pct(k["otif_confirmed_pct"]), f"target {settings.otif_target_pct:.0f}%", delta_color="off", **ui.NOARROW)
    st.subheader("Order promising")
    basis = ("only firm and released supply inside the frozen zone, all supply after it"
             if str(settings.atp_basis).lower() != "plan" else "all supply in the plan")
    st.caption(f"Order data as of {ORD.as_of:%d %b %Y}. Open lines are taken in order of their confirmed date and allocated "
               f"against finished-goods stock and supply ({basis}). *Promise month* uses that basis; *if firmed* assumes "
               "every planned order is firmed.")
    status_icon = {"Can be promised": "🟢", "Past due, stock available": "🟠", "Needs a planned order firmed": "🟠", "Late": "🔴"}
    opn = ORD.open_lines.copy()
    opn.insert(0, "", opn["promise_status"].map(status_icon))
    opn["promise_month"] = opn["promise_month"].map(_mon)
    opn["promise_month_if_firmed"] = opn["promise_month_if_firmed"].map(_mon)
    st.dataframe(opn, hide_index=True, width="stretch",
                 column_config={"value": st.column_config.NumberColumn("value", format="$%,.0f"),
                                "open_qty": st.column_config.NumberColumn("open qty", format="localized"),
                                "order_date": st.column_config.DateColumn("ordered"),
                                "requested_date": st.column_config.DateColumn("requested"),
                                "confirmed_date": st.column_config.DateColumn("confirmed"),
                                "action": st.column_config.TextColumn(width="large")})


def page_otif():
    ORD, settings = C.ORD, C.settings
    if ORD is None:
        return _no_orders()
    k = ORD.kpis
    st.caption(f"Order data as of {ORD.as_of:%d %b %Y}. OTIF over the last {settings.otif_months} months of shipped lines; "
               f"a line is on time when shipped by its date (+{settings.otif_tolerance_days} days) and in full when the whole quantity shipped.")
    c = st.columns(4)
    c[0].metric("OTIF vs confirmed", _pct(k["otif_confirmed_pct"]), f"target {settings.otif_target_pct:.0f}%", delta_color="off", **ui.NOARROW)
    c[1].metric("OTIF vs requested", _pct(k["otif_requested_pct"]), help="Customer view: against the date the customer asked for.")
    c[2].metric("Fill rate (units)", _pct(k["fill_rate_pct"]))
    c[3].metric("Lines confirmed later than requested", _pct(k["confirmed_later_pct"]),
                help="Order-promising pressure: how often the confirmed date is later than the customer asked for.")
    st.subheader("Delivery performance by month")
    if len(ORD.otif_month):
        st.plotly_chart(otif_chart(ORD.otif_month), width="stretch")
        st.caption("OTIF vs confirmed measures whether we keep our promises; vs requested whether we meet what the "
                   "customer asked for. The gap between them is the cost of quoting later dates.")
    g1, g2 = st.columns(2)
    pct_cfg = {c: st.column_config.NumberColumn(c.replace("_pct", " %").replace("_", " "), format="%.1f%%")
               for c in ["otif_requested_pct", "otif_confirmed_pct", "on_time_pct", "in_full_pct", "fill_rate_pct"]}
    money = {"backlog_value": st.column_config.NumberColumn("backlog", format="$%,.0f")}
    with g1:
        st.subheader("By customer")
        st.dataframe(ORD.by_customer, hide_index=True, width="stretch", column_config={**pct_cfg, **money})
    with g2:
        st.subheader("By item")
        st.dataframe(ORD.by_item, hide_index=True, width="stretch", column_config={**pct_cfg, **money})
    with st.expander("Late and short shipped lines"):
        ls = ORD.lines[(ORD.lines["status"] == "shipped") & (ORD.lines["otif_confirmed"] == False)]  # noqa: E712
        st.dataframe(ls.drop(columns=["price"], errors="ignore"), hide_index=True, width="stretch")


# ---------- S&OP review ----------
def page_review():
    r = C.r
    rv = r.review
    st.caption("An agenda for the cross-functional supply review, built from the plan, the order book and the data "
               "checks: one section per function, each item with the decision needed.")
    if rv is None or not len(rv):
        st.info("No agenda items.")
        return
    groups = [g for g in REVIEW_GROUPS if g in set(rv["group"])]
    pick = st.multiselect("Functions", groups, groups)
    for g in pick:
        x = rv[rv["group"] == g]
        with st.expander(f"{g} ({len(x)} items)", expanded=g in ("Customer service", "Manufacturing")):
            for it in x.itertuples():
                st.markdown(f"**{it.topic}**: {it.detail}  \n<span style='color:{ui.INK2}'>Decision: {it.decision_needed}</span>",
                            unsafe_allow_html=True)
    md = agenda_markdown(rv[rv["group"].isin(pick or groups)], f"Supply review, forecast {r.version}")
    st.download_button("Agenda as text (Markdown)", md.encode(), "supply_review_agenda.md",
                       help="Paste into an e-mail or Teams post before the meeting.")


def page_attainment():
    r, settings = C.r, C.settings
    if r.attainment_month.empty:
        st.info("Add production_actuals (planned vs actual by item and month) to see attainment.")
        return
    am = r.attainment_month.sort_values("month")
    fig = go.Figure()
    fig.add_trace(go.Bar(x=[label(m) for m in am["month"]], y=am["net_attainment_pct"], name="Net attainment", marker_color=LIGHT))
    fig.add_trace(go.Bar(x=[label(m) for m in am["month"]], y=am["absolute_attainment_pct"], name="Absolute attainment", marker_color=ACCENT))
    fig.add_hline(y=settings.attainment_target_pct, line_dash="dash", line_color=RED, annotation_text="Target")
    st.plotly_chart(ui.fig_layout(fig, 340, barmode="group", yaxis_range=[60, 110], yaxis_ticksuffix="%"), width="stretch")
    st.caption("Net = Σ actual ÷ Σ plan. Absolute = Σ min(actual, plan) ÷ Σ plan: over-producing one item does not hide another's shortfall.")
    st.dataframe(r.attainment_item, hide_index=True, width="stretch",
                 column_config={"net_attainment_pct": st.column_config.NumberColumn("net", format="%.1f%%"),
                                "absolute_attainment_pct": st.column_config.NumberColumn("absolute", format="%.1f%%")})


# ---------- Settings & Data ----------
def page_health():
    r = C.r
    dh, hk = r.data_health, r.health_kpis or {}
    st.caption("Checks on the master and transaction data the plan depends on. Score = checks passed, weighted by "
               "severity (High 3, Medium 2, Low 1). Each failed check has a fix in SAP / IBP and an owner.")
    c = st.columns(4)
    c[0].metric("Planning data health", _pct(hk.get("score")))
    c[1].metric("Checks passed", f"{hk.get('passed', 0)} of {hk.get('checks', 0)}")
    c[2].metric("High-severity checks failing", hk.get("failed_high", 0))
    c[3].metric("Records to fix", hk.get("records", 0))
    if dh is not None and len(dh):
        area = dh.groupby("area").agg(checks=("check_id", "size"), passed=("status", lambda x: (x == "Pass").sum())).reset_index()
        fig = go.Figure()
        fig.add_trace(go.Bar(y=area["area"], x=area["passed"], orientation="h", name="Pass", marker_color=GREEN,
                             hovertemplate="%{y}: %{x} passed<extra></extra>"))
        fig.add_trace(go.Bar(y=area["area"], x=area["checks"] - area["passed"], orientation="h", name="Fix", marker_color=AMBER,
                             hovertemplate="%{y}: %{x} to fix<extra></extra>"))
        st.plotly_chart(ui.fig_layout(fig, 60 + 40 * len(area), barmode="stack", xaxis_title="checks"), width="stretch")
        only = st.toggle("Failed checks only", key="lr_dh_failed")
        view = dh[dh["status"] == "Fix"] if only else dh
        view = view.assign(**{"": view["status"].map({"Pass": "✅", "Fix": "🔧"})})
        st.dataframe(view[[""] + [c for c in dh.columns]], hide_index=True, width="stretch",
                     column_config={"why_it_matters": st.column_config.TextColumn(width="medium"),
                                    "fix": st.column_config.TextColumn(width="large")})


def page_check():
    r, data, issues = C.r, C.data, C.issues
    if issues:
        st.dataframe(pd.DataFrame([i.as_dict() for i in issues]), hide_index=True, width="stretch")
    else:
        st.success("No problems found in the input data.")
    if r.issues:
        st.write("Planning notes:")
        for msg in r.issues:
            st.write("• " + msg)
    if not r.stockouts.empty:
        st.subheader("Stock-out corrections")
        st.caption("Months with stockout_days in sales history. Planning, the statistical baseline and bias use the "
                   "estimated demand: recorded × days in month ÷ (days in month − stock-out days), capped at 3×.")
        so = r.stockouts.assign(month=r.stockouts["month"].map(label))
        st.dataframe(so, hide_index=True, width="stretch",
                     column_config={"recorded_qty": st.column_config.NumberColumn("recorded", format="localized"),
                                    "estimated_qty": st.column_config.NumberColumn("estimated demand", format="localized"),
                                    "lost_qty": st.column_config.NumberColumn("lost (est.)", format="localized"),
                                    "capped": st.column_config.CheckboxColumn("capped at 3×")})
    with st.expander("Loaded tables"):
        for name in ["items", "bom", "work_centers", "routings", "supply_orders", "sales_orders", "order_lines"]:
            st.caption(name)
            st.dataframe(data.table(name), hide_index=True, width="stretch")


def page_export():
    r, data = C.r, C.data
    st.write("Reports use the plan exactly as shown, including any what-if changes in the top bar.")
    stem = f"plan_{r.version}{'_whatif' if C.changed else ''}"
    c1, c2, c3, c4 = st.columns(4)
    c1.download_button("Excel workbook (all views)", excel_report(r), f"{stem}.xlsx", width="stretch", type="primary")
    c2.download_button("PDF: S&OP supply review", pdf_report(r), f"{stem}.pdf", width="stretch", type="primary")
    c3.download_button("IBP key figures / Power BI", ibp_workbook(r, r.orders, (r.data_health, r.health_kpis), r.review),
                       f"{stem}_ibp.xlsx", width="stretch",
                       help="The plan as IBP key figures (product, location, month, key figure) plus a planning view, "
                            "order lines, OTIF, data health and the review agenda, all as Excel Tables for Power BI.")
    c4.download_button("Input data as a workbook", template_bytes(data), "planning_data.xlsx", width="stretch")


PAGES = {
    "lr_home": page_home, "lr_fc": page_forecast, "lr_acc": page_accuracy, "lr_alerts": page_alerts, "lr_mps": page_mps,
    "lr_cap": page_capacity, "lr_inv": page_inventory, "lr_seg": page_segments, "lr_promise": page_promise,
    "lr_otif": page_otif, "lr_review": page_review, "lr_attain": page_attainment, "lr_health": page_health,
    "lr_check": page_check, "lr_export": page_export,
}
