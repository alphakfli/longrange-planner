"""Retail Replenishment pages for the LongRange Planner dashboard (called from streamlit_app.py)."""

from __future__ import annotations

import json
from dataclasses import replace

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from longrange.retail.engine import RetailOverrides, brand_table, metrics, run_retail, weekly_trend
from longrange.retail.io import load_retail_files, orders_workbook, retail_csv_zip, retail_template_bytes
from longrange.retail.models import week_month
from longrange.retail.sample import build_retail_sample

ACCENT, RED, AMBER, GREEN, GREY, LIGHT = "#0D5D6E", "#B4372A", "#C98A2B", "#2B7A4B", "#9AA8A3", "#5DB4C6"
STATUS = {"green": "🟢", "amber": "🟠", "red": "🔴"}


def _layout(fig, height=320, **kw):
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=30, b=10), plot_bgcolor="white",
                      legend=dict(orientation="h", y=1.1, x=0), font=dict(size=12), **kw)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="#E6ECE9")
    return fig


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
    return ss


def render():
    ss = _state()
    with st.sidebar:
        st.header("Data")
        src = st.radio("Retail data", ["Sample retailer", "Upload workbook or CSVs"], label_visibility="collapsed", key="rr_src")
        issues = []
        if src == "Sample retailer":
            data, key = _sample(), "sample"
            st.caption("Lumière Beauty (fictional): 1 DC, 8 stores and online, 12 brands, 600 SKUs, 10 vendors, 52 weeks of history.")
        else:
            up = st.file_uploader("One workbook (a sheet per table), CSVs named by table, or a .zip of CSVs",
                                  type=["xlsx", "csv", "zip"], accept_multiple_files=True, key="rr_up")
            st.download_button("Blank template", retail_template_bytes(), "retail_replenishment_template.xlsx", width="stretch")
            if not up:
                st.info("Upload your data, or switch to the sample retailer.")
                st.stop()
            files = tuple((f.name, f.getvalue()) for f in up)
            data, issues = _upload(files)
            key = "upload-" + str(hash(files))
            if [i for i in issues if i.severity == "error"]:
                st.error("The data has errors. See the Data tab.")
        st.header("Filter")
        bmap = dict(zip(data.brands["brand_id"], data.brands["brand_name"], strict=True))
        f_brands = st.multiselect("Brand", list(bmap), format_func=lambda b: f"{bmap[b]} ({b})", key="rr_fb")
        cats = sorted(data.brands["category"].dropna().unique())
        f_cats = st.multiselect("Category", cats, key="rr_fc")
        f_types = st.multiselect("Location type", ["Store", "Online", "DC"], default=["Store", "Online", "DC"], key="rr_ft")
        st.header("Ordering")
        moq_rule = st.radio("Below vendor MOQ", ["raise", "hold"], key="rr_moq",
                            format_func=lambda x: {"raise": "Raise the riskiest lines to MOQ", "hold": "Hold to the next cycle"}[x])
    if [i for i in issues if i.severity == "error"]:
        st.dataframe(pd.DataFrame([i.as_dict() for i in issues]), hide_index=True, width="stretch")
        st.stop()

    ov_json = json.dumps({"forecast": ss["rr_fc_ov"], "orders": [[k, v[0], v[1]] for k, v in ss["rr_ord_ov"].items()],
                          "plan": ss["rr_plan"], "target": ss["rr_target"]}, sort_keys=True)
    r = _run(key, ov_json, moq_rule, data)
    hw = r.hist_weeks
    with st.sidebar:
        rng = st.select_slider("History range", options=hw, value=(hw[-13], hw[-1]), key="rr_range")
    sel_brands = [b for b in bmap if (not f_brands or b in f_brands)
                  and (not f_cats or data.brands.set_index("brand_id").at[b, "category"] in f_cats)]
    names = dict(zip(r.skus["sku_id"], r.skus["sku_name"], strict=True))

    def bname(b):
        return bmap.get(b, b)

    st.title("Retail Replenishment")
    k = metrics(r, sel_brands, None, f_types, rng)
    st.caption(f"Week of {r.as_of} · {len(sel_brands)} brand(s) · history {rng[0]} to {rng[1]} · "
               f"{'planner overrides active' if (ss['rr_fc_ov'] or ss['rr_ord_ov'] or ss['rr_plan'] or ss['rr_target']) else 'no overrides'}")
    tabs = st.tabs(["Brand dashboard", "Forecast", "Replenishment", "OTB", "Open orders", "Exceptions", "Data"])

    # ---------- Brand dashboard ----------
    with tabs[0]:
        c = st.columns(7)
        c[0].metric("Net sales vs plan", f"${k['net_sales'] / 1e6:,.2f}M", _pct(k["sales_vs_plan"]))
        c[1].metric("Weeks of supply", f"{k['wos']:.1f}" if k["wos"] == k["wos"] else "–", help="On hand ÷ average forecast of the next 4 weeks")
        c[2].metric("In-stock rate", _pct(k["in_stock"]))
        c[3].metric("Sell-through", _pct(k["sell_through"]), help="Units sold ÷ (on hand at start + received)")
        c[4].metric("Forecast accuracy", _pct(k["accuracy"]), f"bias {_pct(k['bias'])}", delta_color="off")
        c[5].metric("Turns", f"{k['turns']:.1f}" if k["turns"] == k["turns"] else "–", help="Annualised cost of goods sold ÷ average inventory at cost")
        c[6].metric("Vendor fill rate", _pct(k.get("vendor_fill_rate")))
        bt = brand_table(r, f_cats or None, f_types, rng)
        bt = bt[bt["brand_id"].isin(sel_brands)].copy()
        bt.insert(0, "", bt["status"].map(STATUS))
        bt.insert(2, "brand", bt["brand_id"].map(bname))
        pc = {x: st.column_config.NumberColumn(x.replace("_", " "), format="percent") for x in
              ["sales_vs_plan", "in_stock", "in_stock_goal", "sell_through", "accuracy", "bias", "vendor_fill_rate"]}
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
            st.plotly_chart(_layout(fig, 300, title="Weekly units: actual and forecast"), width="stretch")
        with g2:
            fig = go.Figure()
            h = tr[tr["in_stock"].notna()]
            fig.add_trace(go.Scatter(x=h["week"], y=h["in_stock"] * 100, name="In-stock %", line=dict(color=ACCENT, width=2)))
            goal = float(r.params.loc[r.skus["brand_id"].isin(sel_brands), "in_stock_goal"].median() * 100) if sel_brands else 95
            fig.add_hline(y=goal, line_dash="dash", line_color=RED, annotation_text="goal")
            st.plotly_chart(_layout(fig, 300, title="Weekly in-stock rate", yaxis_ticksuffix="%"), width="stretch")

    # ---------- Forecast ----------
    with tabs[1]:
        b = st.selectbox("Brand", sel_brands, format_func=lambda x: f"{bname(x)} ({x})", key="rr_fcb")
        sk_list = r.skus.loc[r.skus["brand_id"] == b, "sku_id"].tolist()
        sku = st.selectbox("SKU", ["All SKUs"] + sk_list, format_func=lambda x: x if x == "All SKUs" else f"{x} · {names[x]}", key="rr_fcs")
        tr = weekly_trend(r, [b] if sku == "All SKUs" else None, None, f_types) if sku == "All SKUs" else None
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
            fig.add_trace(go.Scatter(x=f["week"], y=f["forecast_before_overrides"], name="Before overrides", line=dict(color=AMBER, dash="dash")))
        pr = data.promotions
        for _, p in pr[(pr["brand_id"] == b) | pr["sku_id"].isin(sk_list)].iterrows():
            fig.add_vrect(x0=p["start_week"], x1=p["end_week"], fillcolor="#F9EEDA", opacity=.6, line_width=0,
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
                if st.form_submit_button("Add override"):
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
        st.subheader("Accuracy and bias by brand and month")
        acc = r.accuracy[r.accuracy["brand_id"].isin(sel_brands)].copy()
        acc["brand"] = acc["brand_id"].map(bname)
        piv = acc.pivot(index="brand", columns="month", values="accuracy")
        z = piv.to_numpy() * 100
        fig = go.Figure(go.Heatmap(z=z, x=list(piv.columns), y=list(piv.index), zmin=50, zmax=100,
                                   colorscale=[[0, "#B4372A"], [.4, "#F9EEDA"], [1, "#E5F4E4"]],
                                   text=np.round(z).astype("float"), texttemplate="%{text:.0f}%", hovertemplate="%{y} %{x}: %{z:.0f}%<extra></extra>"))
        st.plotly_chart(_layout(fig, 60 + 26 * len(piv)), width="stretch")
        st.caption("Accuracy = 1 − Σ|actual − forecast| ÷ Σ actual (SKU-month level, one-week-ahead forecast). "
                   "Red below 70%: two months in a row raises a Forecast miss exception.")
        bias = acc.pivot(index="brand", columns="month", values="bias")
        with st.expander("Bias table (positive = over-forecasting)"):
            st.dataframe((bias * 100).round(1), width="stretch")

    # ---------- Replenishment ----------
    with tabs[2]:
        o = r.orders[r.orders["brand_id"].isin(sel_brands)].copy()
        vs = r.vendor_summary[r.vendor_summary["vendor_id"].isin(o["vendor_id"].unique())]
        c = st.columns(4)
        c[0].metric("Suggested lines", len(o))
        c[1].metric("Order value", f"${o['cost'].sum():,.0f}")
        c[2].metric("Lines over OTB", int((o["otb_flag"] != "").sum()))
        c[3].metric("Store transfers", int(r.transfers["brand_id"].isin(sel_brands).sum()))
        st.dataframe(vs, hide_index=True, width="stretch",
                     column_config={"value": st.column_config.NumberColumn(format="$%,.0f"),
                                    "moq_value": st.column_config.NumberColumn("MOQ", format="$%,.0f")})
        vend = st.selectbox("Vendor", ["All"] + sorted(o["vendor_id"].unique()), key="rr_vend")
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
        b3.download_button("Export orders (Excel)", orders_workbook(r), f"suggested_orders_{r.as_of}.xlsx", type="primary")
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
    with tabs[3]:
        st.caption("OTB = planned sales + planned end-of-month inventory − beginning-of-month inventory − on order due this month, at cost. "
                   "Planned EOM = next month's planned sales × target WOS ÷ weeks in month. Edit a brand's plan or target WOS to recalculate.")
        pl = pd.DataFrame({"brand_id": sel_brands, "brand": [bname(x) for x in sel_brands],
                           "sales_plan_change_pct": [float(ss["rr_plan"].get(x, 0)) for x in sel_brands],
                           "target_wos": [float(ss["rr_target"].get(x, r.params.loc[r.skus["brand_id"] == x, "target_wos"].median())) for x in sel_brands]})
        ped = st.data_editor(pl, hide_index=True, width="stretch", key="rr_plan_ed", disabled=["brand_id", "brand"],
                             column_config={"sales_plan_change_pct": st.column_config.NumberColumn("sales plan change %", step=1.0),
                                            "target_wos": st.column_config.NumberColumn("target WOS", min_value=0.0, step=0.5)})
        if st.button("Recalculate OTB"):
            base_t = {x: float(r.params.loc[r.skus["brand_id"] == x, "target_wos"].median()) for x in sel_brands}
            ss["rr_plan"] = {x.brand_id: x.sales_plan_change_pct for x in ped.itertuples() if x.sales_plan_change_pct}
            ss["rr_target"] = {x.brand_id: x.target_wos for x in ped.itertuples() if abs(x.target_wos - base_t[x.brand_id]) > 1e-9}
            st.rerun()
        bucket = st.radio("Bucket", ["All", "Replenishment", "Limited life", "Core launches"], horizontal=True, key="rr_bk")
        ot = r.otb[r.otb["brand_id"].isin(sel_brands)]
        if bucket != "All":
            ot = ot[ot["bucket"] == bucket]
        g = ot.groupby(["brand_id", "month"])[["planned_sales", "bom", "planned_eom", "on_order", "otb", "otb_used", "otb_remaining"]].sum().reset_index()
        g["brand"] = g["brand_id"].map(bname)
        measure = st.selectbox("Show", ["otb", "otb_remaining", "otb_used", "planned_sales", "bom", "planned_eom", "on_order"], key="rr_meas",
                               format_func=lambda x: x.replace("_", " ").replace("otb", "OTB").replace("bom", "BOM").replace("eom", "EOM"))
        piv = g.pivot(index="brand", columns="month", values=measure)
        sty = piv.style.format("${:,.0f}").map(lambda v: "color:#B4372A;font-weight:600" if v < 0 else "")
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

    # ---------- Open orders ----------
    with tabs[4]:
        sc = r.vendor_scorecard.copy()
        fig = go.Figure()
        fig.add_trace(go.Bar(x=sc["vendor_id"], y=sc["fill_rate"] * 100, name="Fill rate (on time)",
                             marker_color=[RED if f < t else ACCENT for f, t in zip(sc["fill_rate"], sc["target_fill_rate"], strict=True)]))
        fig.add_trace(go.Scatter(x=sc["vendor_id"], y=sc["target_fill_rate"] * 100, mode="markers", name="Target",
                                 marker=dict(symbol="line-ew", size=26, line=dict(width=3, color=GREY))))
        st.plotly_chart(_layout(fig, 280, yaxis_ticksuffix="%", yaxis_range=[0, 105], title="Vendor fill rate, last 13 weeks"), width="stretch")
        st.dataframe(sc, hide_index=True, width="stretch",
                     column_config={"fill_rate": st.column_config.NumberColumn("fill rate", format="percent"),
                                    "on_time_pct": st.column_config.NumberColumn("on time", format="percent"),
                                    "target_fill_rate": st.column_config.NumberColumn("target", format="percent"),
                                    "avg_days_late": st.column_config.NumberColumn("avg days late", format="%.0f"),
                                    "open_value": st.column_config.NumberColumn("open value", format="$%,.0f")})
        p = r.po_lines
        p = p[p["open"] & p["brand_id"].isin(sel_brands)].copy()
        only = st.radio("Lines", ["All open", "Late", "Unconfirmed"], horizontal=True, key="rr_pol")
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
    with tabs[5]:
        ex = r.exceptions[r.exceptions["brand_id"].isin(sel_brands)].copy()
        counts = ex["exception"].value_counts()
        cc = st.columns(min(len(counts), 5) or 1)
        for j, (name, n_) in enumerate(counts.items()):
            cc[j % len(cc)].metric(name, int(n_))
        pick = st.multiselect("Exception", list(counts.index), key="rr_exk")
        if pick:
            ex = ex[ex["exception"].isin(pick)]
        ex.insert(3, "brand", ex["brand_id"].map(bname))
        st.dataframe(ex, hide_index=True, width="stretch",
                     column_config={"value": st.column_config.NumberColumn("value at risk", format="$%,.0f"),
                                    "detail": st.column_config.TextColumn(width="large")})
        st.download_button("Download the work list (CSV)", ex.to_csv(index=False).encode(), f"exceptions_{r.as_of}.csv")
        st.caption("Store rows are grouped by SKU. Value = cost of a week's demand at risk, excess stock, or the open PO value.")

    # ---------- Data ----------
    with tabs[6]:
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
