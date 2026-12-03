"""Retail Replenishment pages for the LongRange Planner dashboard (registered in streamlit_app.py).

setup() draws the top bar (data, brand / category / location filters, history window, ordering rule) and runs the
weekly plan; every page function then reads the result from C.
"""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import ui

from longrange.retail.engine import RetailOverrides, brand_table, metrics, run_retail, weekly_trend
from longrange.retail.io import load_retail_files, orders_workbook, retail_csv_zip, retail_template_bytes
from longrange.retail.models import week_month
from longrange.retail.sample import build_retail_sample

ACCENT, LIGHT, GREY, BRONZE = "#1F4E79", "#6F93B8", "#9AA5B1", "#7A6648"
RED, AMBER, GREEN = ui.RED, ui.AMBER, ui.GREEN
STATUS = {"green": "🟢", "amber": "🟠", "red": "🔴"}
SEV = {"High": "Critical", "Medium": "Warning", "Low": "Info"}
LOC_TYPES = ["Store", "Online", "DC"]
HISTORY = {4: "Last 4 weeks", 8: "Last 8 weeks", 13: "Last 13 weeks", 26: "Last 26 weeks", 52: "Last 52 weeks"}
C = SimpleNamespace()


def _layout(fig, height=320, **kw):
    return ui.fig_layout(fig, height, **kw)


def _pct(v, d=1):
    return "–" if v is None or v != v else f"{v * 100:.{d}f}%"


@st.cache_resource(show_spinner="Building the sample retailer…")
def _sample():
    return build_retail_sample()


@st.cache_resource(show_spinner=False, max_entries=4)
def _upload(files: tuple[tuple[str, bytes], ...]):
    return load_retail_files(dict(files))


@st.cache_resource(show_spinner="Planning…", max_entries=12)
def _run(src_key: str, ov_json: str, moq_rule: str, _data):
    ov = json.loads(ov_json)
    o = RetailOverrides(
        forecast=pd.DataFrame(ov["forecast"], columns=["scope", "key", "week", "pct", "reason"]),
        orders=pd.DataFrame(ov["orders"], columns=["line_id", "override_qty", "reason"]),
        brand_plan_pct=ov["plan"], brand_target_wos=ov["target"])
    data = replace(_data, settings=replace(_data.settings, moq_rule=moq_rule))   # never change the cached data
    return run_retail(data, o)


def _state():
    ss = st.session_state
    ss.setdefault("rr_fc_ov", [])        # [scope, key, week, pct, reason]
    ss.setdefault("rr_ord_ov", {})       # line_id -> [qty, reason]
    ss.setdefault("rr_plan", {})         # brand -> pct
    ss.setdefault("rr_target", {})       # brand -> target wos
    ss.setdefault("g_rr_src", "Sample retailer")
    ss.setdefault("g_rr_moq", "raise")
    ss.setdefault("g_rr_hist", 13)
    return ss


def _overrides_active(ss) -> bool:
    return bool(ss["rr_fc_ov"] or ss["rr_ord_ov"] or ss["rr_plan"] or ss["rr_target"])


# ---------- top bar ----------
def setup() -> str:
    ss = _state()
    issues = []
    with st.container(key="topbar"):
        cols = st.columns([1.25, 1.1, 1.5, 1.1, 1.2, 1.0, 1.05], vertical_alignment="bottom")
        with cols[0]:
            st.markdown('<div class="tb-brand">Retail plan</div>',
                        unsafe_allow_html=True)
        with cols[1]:
            ui.topbar_label("Data")
            with st.popover("🗂️ " + ("Sample: Lumière" if ss["g_rr_src"] == "Sample retailer" else "Your upload"), width="stretch"):
                src = st.radio("Retail data", ["Sample retailer", "Upload workbook or CSVs"], key="g_rr_src")
                if src == "Sample retailer":
                    st.caption("Lumière Beauty (fictional): 1 DC, 8 stores and online, 12 brands, 600 SKUs, 10 vendors, "
                               "52 weeks of history.")
                up = st.file_uploader("One workbook (a sheet per table), CSVs named by table, or a .zip of CSVs",
                                      type=["xlsx", "csv", "zip"], accept_multiple_files=True, key="rr_up",
                                      disabled=src == "Sample retailer")
                st.download_button("Blank template", retail_template_bytes(), "retail_replenishment_template.xlsx", width="stretch")
        if src == "Sample retailer":
            data, key, entity = _sample(), "sample", "Lumière Beauty (sample, fictional)"
        else:
            if not up:
                st.info("Upload your data with **Data** in the top bar, or switch back to the sample retailer.")
                st.stop()
            files = tuple((f.name, f.getvalue()) for f in up)
            data, issues = _upload(files)
            key, entity = "upload-" + str(hash(files)), "Your data"
        bmap = dict(zip(data.brands["brand_id"], data.brands["brand_name"], strict=True))
        cats = sorted(data.brands["category"].dropna().unique())
        for k_, opts in (("g_rr_fb", list(bmap)), ("g_rr_fc", cats), ("g_rr_ft", LOC_TYPES)):
            if k_ in ss:
                ss[k_] = [x for x in ss[k_] if x in set(opts)]
        with cols[2]:
            ui.topbar_label("Brand")
            f_brands = st.multiselect("Brand", list(bmap), format_func=lambda b: bmap[b], key="g_rr_fb",
                                      placeholder="All brands", label_visibility="collapsed")
        with cols[3]:
            ui.topbar_label("Category")
            f_cats = st.multiselect("Category", cats, key="g_rr_fc", placeholder="All categories", label_visibility="collapsed")
        with cols[4]:
            ui.topbar_label("Location type")
            f_types = st.multiselect("Location type", LOC_TYPES, key="g_rr_ft", placeholder="All locations",
                                     label_visibility="collapsed")
        with cols[5]:
            ui.topbar_label("History")
            n_hist = st.selectbox("History", list(HISTORY), format_func=HISTORY.get, key="g_rr_hist", label_visibility="collapsed")
        with cols[6]:
            ui.topbar_label("Ordering")
            with st.popover("⚙️ " + ("MOQ: raise" if ss["g_rr_moq"] == "raise" else "MOQ: hold"), width="stretch"):
                moq_rule = st.radio("Below vendor MOQ", ["raise", "hold"], key="g_rr_moq",
                                    format_func=lambda x: {"raise": "Raise the riskiest lines to MOQ",
                                                           "hold": "Hold to the next cycle"}[x])
    if [i for i in issues if i.severity == "error"]:
        st.error("The data has errors:")
        st.dataframe(pd.DataFrame([i.as_dict() for i in issues]), hide_index=True, width="stretch")
        st.stop()
    f_types = f_types or list(LOC_TYPES)
    ov_json = json.dumps({"forecast": ss["rr_fc_ov"], "orders": [[k, v[0], v[1]] for k, v in ss["rr_ord_ov"].items()],
                          "plan": ss["rr_plan"], "target": ss["rr_target"]}, sort_keys=True)
    r = _run(key, ov_json, moq_rule, data)
    hw = r.hist_weeks
    rng = (hw[-min(n_hist, len(hw))], hw[-1])
    cat_of = data.brands.set_index("brand_id")["category"]
    sel_brands = [b for b in bmap if (not f_brands or b in f_brands) and (not f_cats or cat_of.get(b) in f_cats)]
    C.__dict__.update(data=data, issues=issues, r=r, bmap=bmap, f_brands=f_brands, f_cats=f_cats, f_types=f_types, rng=rng,
                      sel_brands=sel_brands, names=dict(zip(r.skus["sku_id"], r.skus["sku_name"], strict=True)),
                      k=metrics(r, sel_brands, None, f_types, rng))
    return (f"{entity} · week of <b>{r.as_of}</b> · {len(sel_brands)} of {len(bmap)} brands · history {rng[0]} to {rng[1]} · "
            + ("planner overrides active" if _overrides_active(ss) else "no overrides"))


def bname(b):
    return C.bmap.get(b, b)


# ---------- exceptions: where each one is fixed ----------
def _vendor_of(sku):
    v = C.r.skus.loc[C.r.skus["sku_id"] == sku, "vendor_id"]
    return {"rr_vend": v.iloc[0]} if len(v) else {}


EXC_TARGET = {   # exception: (group, page, state)
    "Forecast miss": ("rr_sales", "rr_fc", lambda x: {"rr_fcb": x.brand_id}),
    "Hot launch": ("rr_sales", "rr_fc", lambda x: {"rr_fcb": x.brand_id, "rr_fcs": x.sku_id}),
    "Stockout risk": ("rr_replen", "rr_orders", lambda x: _vendor_of(x.sku_id)),
    "Late PO": ("rr_replen", "rr_po", lambda x: {"rr_pol": "Late"}),
    "Unconfirmed PO": ("rr_replen", "rr_po", lambda x: {"rr_pol": "Unconfirmed"}),
    "OTB overspend": ("rr_otb", "rr_otb", lambda x: {"rr_meas": "otb_remaining"}),
    "Out of stock now": ("rr_stock", "rr_exc", lambda x: {"rr_exk": ["Out of stock now"]}),
    "Excess": ("rr_stock", "rr_exc", lambda x: {"rr_exk": ["Excess"]}),
    "Aged stock": ("rr_stock", "rr_exc", lambda x: {"rr_exk": ["Aged stock"]}),
}


def exceptions_by_group() -> dict[str, list[dict]]:
    ex = C.r.exceptions
    ex = ex[ex["brand_id"].isin(C.sel_brands)]
    ex = ex.assign(_s=ex["severity"].map({"High": 0, "Medium": 1, "Low": 2}).fillna(3)).sort_values(["_s", "value"],
                                                                                                    ascending=[True, False])
    out: dict[str, list[dict]] = {}
    for x in ex.itertuples():
        grp, page, fn = EXC_TARGET.get(x.exception, ("rr_stock", "rr_exc", lambda x: {"rr_exk": [x.exception]}))
        who = C.names.get(x.sku_id, "") if x.sku_id else bname(x.brand_id)
        text = f"{x.exception}: {who}" + (f" · {x.detail.split(': ', 1)[-1]}" if x.detail else "")
        out.setdefault(grp, []).append({"text": text[:120] + ("…" if len(text) > 120 else ""), "severity": SEV.get(x.severity, "Info"),
                                        "page": page, "state": fn(x)})
    return out


# ---------- Home ----------
def page_home():
    r, k = C.r, C.k
    ui.guide_panel("rr", "Pages are grouped by the question they answer, in the order of the weekly buying cycle. "
                   "The sample is Lumière Beauty, a fictional beauty retailer.")
    goal = float(r.params.loc[r.skus["brand_id"].isin(C.sel_brands), "in_stock_goal"].median()) if C.sel_brands else .95
    n_high = int(((r.exceptions["severity"] == "High") & r.exceptions["brand_id"].isin(C.sel_brands)).sum())
    st.markdown('<div class="sec">This week at a glance</div>', unsafe_allow_html=True)
    ui.glance([
        ("Net sales", f"${k['net_sales'] / 1e6:,.2f}M", ui.status_by(k["sales_vs_plan"], lambda v: v >= -.02, lambda v: v >= -.05),
         "Selected history window.", f"{_pct(k['sales_vs_plan'])} vs plan"),
        ("In-stock rate", _pct(k["in_stock"]), ui.status_by(k["in_stock"], lambda v: v >= goal, lambda v: v >= goal - .03),
         "Share of store-SKU-weeks with stock.", f"goal {goal:.0%}"),
        ("Weeks of supply", f"{k['wos']:.1f}" if k["wos"] == k["wos"] else "–", "Neutral",
         "On hand ÷ average forecast of the next 4 weeks.", None),
        ("Forecast accuracy", _pct(k["accuracy"]), ui.status_by(k["accuracy"], lambda v: v >= .85, lambda v: v >= .7),
         "1 − Σ|actual − forecast| ÷ Σ actual.", f"bias {_pct(k['bias'])}"),
        ("Vendor fill rate", _pct(k.get("vendor_fill_rate")),
         ui.status_by(k.get("vendor_fill_rate"), lambda v: v >= .95, lambda v: v >= .9), "Last 13 weeks, on time.", None),
        ("High exceptions", str(n_high), "Red" if n_high else "Green", "Exceptions marked High.", None),
    ])
    st.markdown('<div class="sec" style="margin-top:.8rem">The four areas</div>', unsafe_allow_html=True)
    al = exceptions_by_group()
    groups = ui.groups_of("rr", with_data=False)
    cards = [_card_sales, _card_replen, _card_otb, _card_stock]
    slots = [*zip(groups, cards, strict=True), (None, None)]
    for row in range(0, len(slots), 3):
        cols = st.columns(3)
        for col, (g, fn) in zip(cols, slots[row:row + 3], strict=False):
            with col:
                if g is None:
                    _card_top(al)
                else:
                    with st.container(key=f"card_{g.key}"):
                        fn(g, al.get(g.key, []))
                        ui.alert_list(al.get(g.key, []), g.key)
                        ui.open_link(g)
    ui.guide_reopen("rr")


def _worst(alerts) -> str:
    sevs = {a["severity"] for a in alerts}
    return "Red" if "Critical" in sevs else ("Amber" if "Warning" in sevs else "Green")


def _card_sales(g, alerts):
    k = C.k
    s = ui.status_by(k["sales_vs_plan"], lambda v: v >= -.02, lambda v: v >= -.05)
    status = "Red" if "Red" in (s, _worst(alerts)) else ("Amber" if "Amber" in (s, _worst(alerts)) else s)
    ui.card_head(g, status, _pct(k["sales_vs_plan"]), "Net sales vs plan, selected weeks",
                 f"forecast accuracy {_pct(k['accuracy'])} · bias {_pct(k['bias'])}", kpi_status=s)
    tr = weekly_trend(C.r, C.sel_brands, None, C.f_types)
    h = tr[tr["actual"].notna()].tail(13)
    f = tr[tr["actual"].isna()].head(8)
    fig = go.Figure()
    fig.add_trace(go.Bar(x=h["week"], y=h["actual"], marker_color=ui.tint(g.color, .35)))
    fig.add_trace(go.Scatter(x=pd.concat([h["week"], f["week"]]), y=pd.concat([h["forecast"], f["forecast"]]), mode="lines",
                             line=dict(color=g.color, width=2)))
    ui.card_chart(fig, "Weekly units sold (bars) and forecast (line)")


def _card_replen(g, alerts):
    r = C.r
    o = r.orders[r.orders["brand_id"].isin(C.sel_brands)]
    sc = r.vendor_scorecard
    below = sc[sc["fill_rate"] < sc["target_fill_rate"]]
    status = "Red" if (sc["fill_rate"] < sc["target_fill_rate"] - .1).any() else ("Amber" if len(below) else "Green")
    late = int(sc["late_lines"].sum())
    ui.card_head(g, status, f"${o['cost'].sum() / 1000:,.0f}k", f"Suggested orders this week · {len(o)} lines",
                 f"{len(below)} vendor(s) below fill-rate target · {late} late PO lines")
    fig = go.Figure(go.Bar(x=sc["vendor_id"], y=sc["fill_rate"] * 100,
                           marker_color=[RED if f < t - .1 else (AMBER if f < t else g.color)
                                         for f, t in zip(sc["fill_rate"], sc["target_fill_rate"], strict=True)]))
    fig.add_hline(y=float(sc["target_fill_rate"].median() * 100), line_dash="dot", line_color=ui.INK2, line_width=1)
    fig.update_yaxes(range=[50, 102])
    ui.card_chart(fig, "Vendor fill rate %, last 13 weeks, dotted target")


def _card_otb(g, alerts):
    r = C.r
    ot = r.otb[r.otb["brand_id"].isin(C.sel_brands)]
    if ot.empty:
        ui.card_head(g, "Not set up", "–", "Open to buy needs a sales plan")
        return
    m0 = ot["month"].min()
    cur = ot[ot["month"] == m0].groupby("brand_id")["otb_remaining"].sum()
    over = int((cur < 0).sum())
    status = "Red" if over else ("Amber" if alerts else "Green")
    ui.card_head(g, status, f"${cur.sum() / 1000:,.0f}k", f"Open to buy left in {m0}",
                 f"{over} brand(s) over OTB this month · {len(alerts)} overspend alert(s) in the horizon")
    fig = go.Figure(go.Bar(x=[bname(b) for b in cur.index], y=cur.values / 1000,
                           marker_color=[RED if v < 0 else g.color for v in cur.values]))
    fig.update_xaxes(showticklabels=False)
    ui.card_chart(fig, f"OTB left by brand in {m0}, $k (red = over)")


def _card_stock(g, alerts):
    r, k = C.r, C.k
    ex = r.exceptions[r.exceptions["brand_id"].isin(C.sel_brands)]
    oos = int((ex["exception"] == "Out of stock now").sum())
    ui.card_head(g, _worst(alerts), f"{k['excess_units']:,.0f}", "Units above max weeks of supply",
                 f"{k['aged_units']:,.0f} aged units · {oos} SKUs out of stock now")
    counts = ex.groupby("exception").agg(n=("exception", "size"), sev=("severity", "first")).sort_values("n")
    fig = go.Figure(go.Bar(y=counts.index, x=counts["n"], orientation="h",
                           marker_color=[ui.STATUS[ui.SEV_STATUS[SEV.get(s, "Info")]][0] for s in counts["sev"]]))
    ui.card_chart(fig, "Exceptions by type (status colours)", height=190, all_y_labels=True)


def _card_top(al):
    with st.container(key="card_top"):
        st.markdown(f'<div class="card-title" style="color:{ui.NAVY}">Top exceptions this week</div>'
                    '<div class="card-q">The worst open exception in each area. Click one to open the page that fixes it.</div>',
                    unsafe_allow_html=True)
        any_ = False
        for g in ui.groups_of("rr"):
            items = al.get(g.key, [])
            if items:
                any_ = True
                st.markdown(f'<div class="chip-row"><span class="chip" style="background:{g.color}">{g.title}</span></div>',
                            unsafe_allow_html=True)
                ui.alert_list(items, f"top_{g.key}", limit=1)
        if not any_:
            st.markdown('<div class="ok">✓ Nothing open</div>', unsafe_allow_html=True)
        ui.open_link_page("rr_exc", "See all exceptions")


# ---------- Brand performance ----------
def page_dash():
    r, k, sel_brands, f_types, rng = C.r, C.k, C.sel_brands, C.f_types, C.rng
    c = st.columns(7)
    c[0].metric("Net sales vs plan", f"${k['net_sales'] / 1e6:,.2f}M", _pct(k["sales_vs_plan"]))
    c[1].metric("Weeks of supply", f"{k['wos']:.1f}" if k["wos"] == k["wos"] else "–", help="On hand ÷ average forecast of the next 4 weeks")
    c[2].metric("In-stock rate", _pct(k["in_stock"]))
    c[3].metric("Sell-through", _pct(k["sell_through"]), help="Units sold ÷ (on hand at start + received)")
    c[4].metric("Forecast accuracy", _pct(k["accuracy"]), f"bias {_pct(k['bias'])}", delta_color="off")
    c[5].metric("Turns", f"{k['turns']:.1f}" if k["turns"] == k["turns"] else "–", help="Annualised cost of goods sold ÷ average inventory at cost")
    c[6].metric("Vendor fill rate", _pct(k.get("vendor_fill_rate")))
    bt = brand_table(r, C.f_cats or None, f_types, rng)
    bt = bt[bt["brand_id"].isin(sel_brands)].copy()
    bt.insert(0, "", bt["status"].map(STATUS))
    bt.insert(2, "brand", bt["brand_id"].map(bname))
    pc = {x: st.column_config.NumberColumn(x.replace("_", " "), format="percent") for x in
          ["sales_vs_plan", "in_stock", "in_stock_goal", "sell_through", "accuracy", "bias", "vendor_fill_rate"]}
    st.subheader("Brands")
    st.dataframe(bt.drop(columns=["status"]), hide_index=True, width="stretch",
                 column_config={**pc, "net_sales": st.column_config.NumberColumn("net sales", format="$%,.0f"),
                                "wos": st.column_config.NumberColumn("WOS", format="%.1f"),
                                "turns": st.column_config.NumberColumn(format="%.1f")})
    st.caption("Status: 🔴 WOS below min or in-stock below goal · 🟠 WOS above max · 🟢 in range.")
    tr = weekly_trend(r, sel_brands, None, f_types)
    g1, g2 = st.columns(2)
    with g1:
        fig = go.Figure()
        h = tr[tr["actual"].notna()]
        fig.add_trace(go.Bar(x=h["week"], y=h["actual"], name="Units sold", marker_color=GREY))
        fig.add_trace(go.Scatter(x=tr["week"], y=tr["forecast"], name="Forecast", line=dict(color=ACCENT, width=2)))
        fig.add_vline(x=r.as_of, line_dash="dot", line_color=GREY)
        st.subheader("Weekly units: actual and forecast")
        st.plotly_chart(_layout(fig, 300), width="stretch")
    with g2:
        fig = go.Figure()
        h = tr[tr["in_stock"].notna()]
        fig.add_trace(go.Scatter(x=h["week"], y=h["in_stock"] * 100, name="In-stock %", line=dict(color=ACCENT, width=2)))
        goal = float(r.params.loc[r.skus["brand_id"].isin(sel_brands), "in_stock_goal"].median() * 100) if sel_brands else 95
        fig.add_hline(y=goal, line_dash="dash", line_color=RED, annotation_text="goal")
        st.subheader("Weekly in-stock rate")
        st.plotly_chart(_layout(fig, 300, yaxis_ticksuffix="%"), width="stretch")


# ---------- Forecast ----------
def page_forecast():
    r, data, sel_brands, f_types, names = C.r, C.data, C.sel_brands, C.f_types, C.names
    ss = st.session_state
    if not sel_brands:
        st.info("No brand matches the filters in the top bar.")
        return
    c1, c2 = st.columns(2)
    with c1:
        b = ui.choice(st.selectbox, "Brand", sel_brands, key="rr_fcb", format_func=lambda x: f"{bname(x)} ({x})")
    sk_list = r.skus.loc[r.skus["brand_id"] == b, "sku_id"].tolist()
    with c2:
        sku = ui.choice(st.selectbox, "SKU", ["All SKUs"] + sk_list, key="rr_fcs",
                        format_func=lambda x: x if x == "All SKUs" else f"{x} · {names[x]}")
    tr = weekly_trend(r, [b], None, f_types) if sku == "All SKUs" else None
    if sku != "All SKUs":
        i = r.sku_index(sku)
        types = dict(zip(r.locations["location_id"], r.locations["type"], strict=True))
        lm = np.array([types.get(x) in set(f_types) for x in r.sell_ids]) if f_types else np.ones(len(r.sell_ids), bool)
        lm = lm if lm.any() else np.ones(len(r.sell_ids), bool)
        tr = pd.concat([pd.DataFrame({"week": r.hist_weeks, "actual": r.S[i][lm].sum(0), "forecast": np.nan_to_num(r.BT[i][lm]).sum(0)}),
                        pd.DataFrame({"week": r.fc_weeks, "actual": np.nan, "forecast": r.F[i][lm].sum(0),
                                      "forecast_before_overrides": r.F_base[i][lm].sum(0)})], ignore_index=True)
    fig = go.Figure()
    h = tr[tr["actual"].notna()]
    fig.add_trace(go.Bar(x=h["week"], y=h["actual"], name="Actual", marker_color=GREY))
    fig.add_trace(go.Scatter(x=h["week"], y=h["forecast"], name="Forecast at the time (1 week ahead)", line=dict(color=LIGHT, dash="dot")))
    f = tr[tr["actual"].isna()]
    fig.add_trace(go.Scatter(x=f["week"], y=f["forecast"], name="Forecast", line=dict(color=ACCENT, width=2)))
    if "forecast_before_overrides" in f and not np.allclose(f["forecast"], f["forecast_before_overrides"]):
        fig.add_trace(go.Scatter(x=f["week"], y=f["forecast_before_overrides"], name="Before overrides", line=dict(color=BRONZE, dash="dash")))
    pr = data.promotions
    for _, p in pr[(pr["brand_id"] == b) | pr["sku_id"].isin(sk_list)].iterrows():
        fig.add_vrect(x0=p["start_week"], x1=p["end_week"], fillcolor="#F3F1EF", opacity=.8, line_width=0,
                      annotation_text=f"{p['promo_id']} +{p['expected_lift_pct']:.0f}%")
    st.plotly_chart(_layout(fig, 340), width="stretch")
    st.caption("Forecast = baseline (average of the last 8 weeks, excluding promo and stock-out weeks) × seasonal index "
               "(last year's category curve) × (1 + promo lift). Launches follow their analog SKU until they have 6 weeks of sales.")
    with st.expander("Override a week's forecast"):
        with st.form("rr_fc_form", clear_on_submit=True):
            f1, f2, f3 = st.columns(3)
            scope = f1.radio("Scope", ["brand", "sku"], horizontal=True)
            wk = f2.selectbox("Week", r.fc_weeks)
            pct = f3.number_input("Change %", -100.0, 300.0, 0.0, 5.0)
            why = st.text_input("Reason (required)")
            if st.form_submit_button("Add override", type="primary"):
                target = b if scope == "brand" else (sku if sku != "All SKUs" else None)
                if not why.strip():
                    st.error("Give a reason: every override keeps its reason.")
                elif target is None:
                    st.error("Pick one SKU above for a SKU override.")
                else:
                    ss["rr_fc_ov"].append([scope, target, wk, pct, why.strip()])
                    st.rerun()
        if ss["rr_fc_ov"]:
            fo = pd.DataFrame(ss["rr_fc_ov"], columns=["scope", "key", "week", "pct", "reason"])
            st.dataframe(fo, hide_index=True, width="stretch")
            if st.button("Clear forecast overrides"):
                ss["rr_fc_ov"] = []
                st.rerun()
    st.subheader("Accuracy by brand and month")
    acc = r.accuracy[r.accuracy["brand_id"].isin(sel_brands)].copy()
    acc["brand"] = acc["brand_id"].map(bname)
    piv = acc.pivot(index="brand", columns="month", values="accuracy")
    z = piv.to_numpy() * 100
    fig = go.Figure(go.Heatmap(z=z, x=list(piv.columns), y=list(piv.index), zmin=50, zmax=100,
                               colorscale=[[0, RED], [.4, "#FDF3E3"], [1, "#E6F4EA"]],
                               text=np.round(z).astype("float"), texttemplate="%{text:.0f}%", hovertemplate="%{y} %{x}: %{z:.0f}%<extra></extra>"))
    st.plotly_chart(_layout(fig, 60 + 26 * len(piv)), width="stretch")
    st.caption("Accuracy = 1 − Σ|actual − forecast| ÷ Σ actual (SKU-month level, one-week-ahead forecast). "
               "Red below 70%: two months in a row raises a Forecast miss exception.")
    bias = acc.pivot(index="brand", columns="month", values="bias")
    with st.expander("Bias table (positive = over-forecasting)"):
        st.dataframe((bias * 100).round(1), width="stretch")


# ---------- Suggested orders ----------
def page_orders():
    r, sel_brands, names = C.r, C.sel_brands, C.names
    ss = st.session_state
    o = r.orders[r.orders["brand_id"].isin(sel_brands)].copy()
    vs = r.vendor_summary[r.vendor_summary["vendor_id"].isin(o["vendor_id"].unique())]
    c = st.columns(4)
    c[0].metric("Suggested lines", len(o))
    c[1].metric("Order value", f"${o['cost'].sum():,.0f}")
    c[2].metric("Lines over OTB", int((o["otb_flag"] != "").sum()))
    c[3].metric("Store transfers", int(r.transfers["brand_id"].isin(sel_brands).sum()))
    st.subheader("By vendor")
    st.dataframe(vs, hide_index=True, width="stretch",
                 column_config={"value": st.column_config.NumberColumn(format="$%,.0f"),
                                "moq_value": st.column_config.NumberColumn("MOQ", format="$%,.0f")})
    st.subheader("Order lines")
    vend = ui.choice(st.selectbox, "Vendor", ["All"] + sorted(o["vendor_id"].unique()), key="rr_vend")
    if vend != "All":
        o = o[o["vendor_id"] == vend]
    o = o.sort_values(["vendor_id", "proj_wos_after"])
    show = o[["line_id", "vendor_id", "sku_id", "reason", "fc_week", "network_wos", "raw_qty", "case_pack", "suggested_qty",
              "moq_status", "otb_flag", "proj_wos_after", "unit_cost", "cost", "override_qty", "override_reason"]].copy()
    show.insert(3, "sku_name", show["sku_id"].map(names))
    ed = st.data_editor(show, hide_index=True, width="stretch", key="rr_ord_ed",
                        disabled=[col for col in show.columns if col not in ("override_qty", "override_reason")],
                        column_config={"raw_qty": st.column_config.NumberColumn("raw qty", format="%.1f"),
                                       "fc_week": st.column_config.NumberColumn("fc / week", format="%.1f"),
                                       "network_wos": st.column_config.NumberColumn("WOS now", format="%.1f"),
                                       "proj_wos_after": st.column_config.NumberColumn("WOS after receipt", format="%.1f"),
                                       "cost": st.column_config.NumberColumn(format="$%,.0f"),
                                       "unit_cost": st.column_config.NumberColumn("unit cost", format="$%.2f"),
                                       "override_qty": st.column_config.NumberColumn("override qty", min_value=0, step=1),
                                       "override_reason": st.column_config.TextColumn("override reason")})
    b1, b2, b3 = st.columns([1, 1, 2])
    if b1.button("Apply overrides", type="primary"):
        new, missing = dict(ss["rr_ord_ov"]), []
        for x in ed.itertuples():
            if pd.notna(x.override_qty):
                if not str(x.override_reason or "").strip():
                    missing.append(x.line_id)
                    continue
                new[x.line_id] = [float(x.override_qty), str(x.override_reason).strip()]
            elif x.line_id in new:
                new.pop(x.line_id)
        if missing:
            st.error(f"Give a reason for {len(missing)} override(s): {', '.join(missing[:5])}.")
        else:
            ss["rr_ord_ov"] = new
            st.rerun()
    if b2.button("Clear order overrides"):
        ss["rr_ord_ov"] = {}
        st.rerun()
    b3.download_button("Export orders (Excel)", orders_workbook(r), f"suggested_orders_{r.as_of}.xlsx")
    st.caption("Order-up-to = forecast over lead time + review cycle + safety stock, capped at max WOS. Suggested = order-up-to − "
               "inventory position (DC on hand + in transit + open POs − this week's store transfers), rounded up to the case pack. "
               "The original suggestion is kept beside every override.")
    with st.expander("Store transfers from the DC"):
        t = r.transfers[r.transfers["brand_id"].isin(sel_brands)].copy()
        t.insert(1, "sku_name", t["sku_id"].map(names))
        st.dataframe(t, hide_index=True, width="stretch", column_config={"wos": st.column_config.NumberColumn(format="%.1f"),
                                                                        "fc_week": st.column_config.NumberColumn(format="%.1f")})
        st.caption("dc_short = what the DC cannot send this week because it does not have the stock.")


# ---------- OTB ----------
def page_otb():
    r, sel_brands = C.r, C.sel_brands
    ss = st.session_state
    st.caption("OTB = planned sales + planned end-of-month inventory − beginning-of-month inventory − on order due this month, at cost. "
               "Planned EOM = next month's planned sales × target WOS ÷ weeks in month. Edit a brand's plan or target WOS to recalculate.")
    pl = pd.DataFrame({"brand_id": sel_brands, "brand": [bname(x) for x in sel_brands],
                       "sales_plan_change_pct": [float(ss["rr_plan"].get(x, 0)) for x in sel_brands],
                       "target_wos": [float(ss["rr_target"].get(x, r.params.loc[r.skus["brand_id"] == x, "target_wos"].median())) for x in sel_brands]})
    st.subheader("Plan by brand")
    ped = st.data_editor(pl, hide_index=True, width="stretch", key="rr_plan_ed", disabled=["brand_id", "brand"],
                         column_config={"sales_plan_change_pct": st.column_config.NumberColumn("sales plan change %", step=1.0),
                                        "target_wos": st.column_config.NumberColumn("target WOS", min_value=0.0, step=0.5)})
    if st.button("Recalculate OTB", type="primary"):
        base_t = {x: float(r.params.loc[r.skus["brand_id"] == x, "target_wos"].median()) for x in sel_brands}
        ss["rr_plan"] = {x.brand_id: x.sales_plan_change_pct for x in ped.itertuples() if x.sales_plan_change_pct}
        ss["rr_target"] = {x.brand_id: x.target_wos for x in ped.itertuples() if abs(x.target_wos - base_t[x.brand_id]) > 1e-9}
        st.rerun()
    st.subheader("Open to buy by brand and month")
    c1, c2 = st.columns(2)
    bucket = c1.radio("Bucket", ["All", "Replenishment", "Limited life", "Core launches"], horizontal=True, key="rr_bk")
    ot = r.otb[r.otb["brand_id"].isin(sel_brands)]
    if bucket != "All":
        ot = ot[ot["bucket"] == bucket]
    g = ot.groupby(["brand_id", "month"])[["planned_sales", "bom", "planned_eom", "on_order", "otb", "otb_used", "otb_remaining"]].sum().reset_index()
    g["brand"] = g["brand_id"].map(bname)
    with c2:
        measure = ui.choice(st.selectbox, "Show", ["otb", "otb_remaining", "otb_used", "planned_sales", "bom", "planned_eom", "on_order"],
                            key="rr_meas",
                            format_func=lambda x: x.replace("_", " ").replace("otb", "OTB").replace("bom", "BOM").replace("eom", "EOM"))
    piv = g.pivot(index="brand", columns="month", values=measure)
    sty = piv.style.format("${:,.0f}").map(lambda v: f"color:{RED};font-weight:600" if v < 0 else "")
    st.dataframe(sty, width="stretch")
    with st.expander("All OTB lines (brand × bucket × month)"):
        st.dataframe(ot.assign(brand=ot["brand_id"].map(bname)), hide_index=True, width="stretch")
    st.subheader("Variance to plan, last month")
    v = r.otb_variance[r.otb_variance["brand_id"].isin(sel_brands)].copy()
    if len(v):
        v.insert(1, "brand", v["brand_id"].map(bname))
        money = {col: st.column_config.NumberColumn(col.replace("_", " "), format="$%,.0f") for col in v.columns if col not in ("brand_id", "brand", "month")}
        st.dataframe(v, hide_index=True, width="stretch", column_config=money)
        st.caption("OTB effect = planned EOM − actual EOM: positive means stock ended below plan, so there is more to spend.")


# ---------- Open orders and vendors ----------
def page_po():
    r, sel_brands, names = C.r, C.sel_brands, C.names
    sc = r.vendor_scorecard.copy()
    fig = go.Figure()
    fig.add_trace(go.Bar(x=sc["vendor_id"], y=sc["fill_rate"] * 100, name="Fill rate (on time)",
                         marker_color=[RED if f < t else ACCENT for f, t in zip(sc["fill_rate"], sc["target_fill_rate"], strict=True)]))
    fig.add_trace(go.Scatter(x=sc["vendor_id"], y=sc["target_fill_rate"] * 100, mode="markers", name="Target",
                             marker=dict(symbol="line-ew", size=26, line=dict(width=3, color=ui.INK2))))
    st.subheader("Vendor fill rate, last 13 weeks")
    st.plotly_chart(_layout(fig, 280, yaxis_ticksuffix="%", yaxis_range=[0, 105]), width="stretch")
    st.dataframe(sc, hide_index=True, width="stretch",
                 column_config={"fill_rate": st.column_config.NumberColumn("fill rate", format="percent"),
                                "on_time_pct": st.column_config.NumberColumn("on time", format="percent"),
                                "target_fill_rate": st.column_config.NumberColumn("target", format="percent"),
                                "avg_days_late": st.column_config.NumberColumn("avg days late", format="%.0f"),
                                "open_value": st.column_config.NumberColumn("open value", format="$%,.0f")})
    st.subheader("Open purchase order lines")
    p = r.po_lines
    p = p[p["open"] & p["brand_id"].isin(sel_brands)].copy()
    only = ui.choice(st.radio, "Lines", ["All open", "Late", "Unconfirmed"], horizontal=True, key="rr_pol")
    if only == "Late":
        p = p[p["status"] == "late"]
    elif only == "Unconfirmed":
        p = p[p["unconfirmed"]]
    p.insert(3, "sku_name", p["sku_id"].map(names))
    st.dataframe(p[["po_id", "vendor_id", "sku_id", "sku_name", "location_id", "qty_ordered", "qty_received", "remaining",
                    "order_date", "promised_date", "days_late", "confirmed", "status", "value_open"]].sort_values("days_late", ascending=False),
                 hide_index=True, width="stretch",
                 column_config={"order_date": st.column_config.DateColumn(), "promised_date": st.column_config.DateColumn(),
                                "value_open": st.column_config.NumberColumn("open value", format="$%,.0f")})


# ---------- Exceptions ----------
def page_exceptions():
    r, sel_brands = C.r, C.sel_brands
    ex = r.exceptions[r.exceptions["brand_id"].isin(sel_brands)].copy()
    counts = ex["exception"].value_counts()
    cc = st.columns(min(len(counts), 5) or 1)
    for j, (name, n_) in enumerate(counts.items()):
        cc[j % len(cc)].metric(name, int(n_))
    ss = st.session_state
    if "rr_exk" in ss:
        ss["rr_exk"] = [x for x in ss["rr_exk"] if x in set(counts.index)]
    pick = st.multiselect("Exception", list(counts.index), key="rr_exk", placeholder="All exceptions")
    if pick:
        ex = ex[ex["exception"].isin(pick)]
    ex.insert(0, "", ex["severity"].map(lambda s: ui.SEV_ICON[SEV.get(s, "Info")]))
    ex.insert(4, "brand", ex["brand_id"].map(bname))
    st.dataframe(ex, hide_index=True, width="stretch",
                 column_config={"value": st.column_config.NumberColumn("value at risk", format="$%,.0f"),
                                "detail": st.column_config.TextColumn(width="large")})
    st.download_button("Download the work list (CSV)", ex.to_csv(index=False).encode(), f"exceptions_{r.as_of}.csv")
    st.caption("Store rows are grouped by SKU. Value = cost of a week's demand at risk, excess stock, or the open PO value.")


# ---------- Data ----------
def page_data():
    r, data, issues = C.r, C.data, C.issues
    rows = [[n, len(data.table(n))] for n in ["brands", "skus", "locations", "vendors", "sales_weekly", "inventory_weekly",
                                               "open_pos", "receipts", "promotions", "parameters"]]
    st.dataframe(pd.DataFrame(rows, columns=["table", "rows"]), hide_index=True)
    if issues:
        st.dataframe(pd.DataFrame([i.as_dict() for i in issues]), hide_index=True, width="stretch")
    else:
        st.success("No data issues found.")
    d1, d2 = st.columns(2)
    d1.download_button("Blank template (Excel)", retail_template_bytes(), "retail_replenishment_template.xlsx", width="stretch")
    d2.download_button("This data as CSVs (zip)", retail_csv_zip(data), "retail_data.zip", width="stretch")
    with st.expander("Stock parameters by SKU (resolved)"):
        st.dataframe(r.params, hide_index=True, width="stretch")
    st.caption(f"OTB months: {', '.join(sorted({week_month(w) for w in r.fc_weeks})[:r.settings.otb_months])}.")


PAGES = {
    "rr_home": page_home, "rr_dash": page_dash, "rr_fc": page_forecast, "rr_orders": page_orders, "rr_po": page_po,
    "rr_otb": page_otb, "rr_exc": page_exceptions, "rr_data": page_data,
}
