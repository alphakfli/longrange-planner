"""Retail Replenishment engine: weekly forecast, safety stock, store and DC orders, OTB, metrics and exceptions.

All quantities are held as numpy arrays indexed [sku, location, week] so 600 SKUs x 10 locations x 78 weeks
plan in well under a second. Roll-ups always sum units or dollars first, then divide.

Two echelons: stores and online are replenished from the DC (lead time = transfer days, weekly review);
the DC is replenished from vendors on the sum of store demand (vendor lead time and review cycle).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from longrange.planning.safety_stock import safety_stock, z_value
from longrange.retail.models import (
    DEFAULT_PARAMS,
    RetailData,
    RetailSettings,
    add_weeks,
    week_label,
    week_month,
    week_of_year,
    week_range,
    week_start,
)

BUCKETS = ["Replenishment", "Limited life", "Core launches"]
HIST_PROMO_LIFT = 0.30   # lift assumed for past promo weeks when backtesting


@dataclass
class RetailOverrides:
    """Planner changes, kept beside the original numbers."""
    forecast: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["scope", "key", "week", "pct", "reason"]))
    orders: pd.DataFrame = field(default_factory=lambda: pd.DataFrame(columns=["line_id", "override_qty", "reason"]))
    brand_plan_pct: dict = field(default_factory=dict)     # brand_id -> % change to planned sales for OTB
    brand_target_wos: dict = field(default_factory=dict)   # brand_id -> target WOS for OTB


@dataclass
class RetailResult:
    settings: RetailSettings
    as_of: str
    hist_weeks: list[str]
    fc_weeks: list[str]
    skus: pd.DataFrame
    locations: pd.DataFrame
    sell_ids: list[str]
    dc_id: str | None
    # arrays
    S: np.ndarray
    SO: np.ndarray
    NS: np.ndarray
    OH: np.ndarray            # on hand by week, selling locations
    OH_dc: np.ndarray         # on hand by week, DC
    LIVE: np.ndarray
    BT: np.ndarray            # backtest forecast (one week ahead) on history
    F: np.ndarray             # forecast, selling locations
    F_base: np.ndarray        # forecast before planner overrides
    # tables
    params: pd.DataFrame
    store: pd.DataFrame
    dc: pd.DataFrame
    transfers: pd.DataFrame
    orders: pd.DataFrame
    vendor_summary: pd.DataFrame
    otb: pd.DataFrame
    otb_variance: pd.DataFrame
    accuracy: pd.DataFrame
    po_lines: pd.DataFrame
    vendor_scorecard: pd.DataFrame
    exceptions: pd.DataFrame
    launches: pd.DataFrame
    overrides: RetailOverrides

    def sku_index(self, sku_id: str) -> int:
        return int(self.skus.index[self.skus["sku_id"] == sku_id][0])


# ---------- helpers ----------
def _resolve_params(skus: pd.DataFrame, params: pd.DataFrame) -> pd.DataFrame:
    """One row per SKU with target/min/max WOS, service level and in-stock goal; the most specific level wins."""
    out = pd.DataFrame({"sku_id": skus["sku_id"]})
    for k, v in DEFAULT_PARAMS.items():
        out[k] = v
    out["param_source"] = "default"
    if params is None or params.empty:
        return out
    p = params.copy()
    p["level"] = p["level"].astype(str).str.lower().str.strip()
    p["key"] = p["key"].fillna("").astype(str).str.strip()
    for level, col in (("all", None), ("category", "category"), ("brand", "brand_id"), ("sku", "sku_id")):
        for _, r in p[p["level"] == level].iterrows():
            mask = np.ones(len(skus), bool) if col is None else (skus[col].astype(str) == r["key"]).to_numpy()
            if not mask.any():
                continue
            for k in DEFAULT_PARAMS:
                if pd.notna(r.get(k)):
                    out.loc[mask, k] = float(r[k])
            out.loc[mask, "param_source"] = level if col is None else f"{level} {r['key']}"
    return out


def _sum_weeks(arr: np.ndarray, weeks: float) -> np.ndarray:
    """Sum the first `weeks` weeks along the last axis, with a fractional last week."""
    w = max(weeks, 0.0)
    full = int(math.floor(w))
    out = arr[..., :full].sum(-1) if full else np.zeros(arr.shape[:-1])
    frac = w - full
    if frac > 0 and full < arr.shape[-1]:
        out = out + frac * arr[..., full]
    return out


def _round_case(q: np.ndarray, case: np.ndarray) -> np.ndarray:
    c = np.maximum(case, 1)
    return np.where(q > 0, np.ceil(q / c - 1e-9) * c, 0)


def _ss(sigma: np.ndarray, sl: np.ndarray, lead: np.ndarray, review: np.ndarray) -> np.ndarray:
    """Vectorised call of LongRange's safety_stock (weeks instead of months)."""
    f = np.vectorize(lambda s, z, lt, r: safety_stock(s, z, lt, r), otypes=[float])
    return f(np.nan_to_num(sigma), sl, lead, review)


def _date_ts(x):
    return pd.to_datetime(x, errors="coerce")


# ---------- main ----------
def run_retail(data: RetailData, overrides: RetailOverrides | None = None) -> RetailResult:
    ov = overrides or RetailOverrides()
    st = data.settings
    skus = data.skus.reset_index(drop=True).copy()
    skus["case_pack"] = pd.to_numeric(skus["case_pack"], errors="coerce").fillna(1).clip(lower=1)
    skus["unit_cost"] = pd.to_numeric(skus["unit_cost"], errors="coerce").fillna(0)
    skus["retail_price"] = pd.to_numeric(skus["retail_price"], errors="coerce").fillna(skus["unit_cost"] * 2)
    skus["lifecycle"] = skus["lifecycle"].fillna("Core").astype(str)
    brands = data.brands.set_index("brand_id")
    skus["vendor_id"] = skus["brand_id"].map(brands["vendor_id"])
    if "category" not in skus or skus["category"].isna().all():
        skus["category"] = skus["brand_id"].map(brands["category"])
    locs = data.locations.copy()
    locs["type"] = locs["type"].astype(str).str.title().replace({"Dc": "DC"})
    sell_ids = locs.loc[locs["type"] != "DC", "location_id"].tolist()
    dcs = locs.loc[locs["type"] == "DC", "location_id"].tolist()
    dc_id = dcs[0] if dcs else None
    transfer_wk = (pd.to_numeric(locs.set_index("location_id").reindex(sell_ids)["transfer_days"], errors="coerce")
                   .fillna(3).to_numpy() / 7)

    sales = data.sales_weekly.copy()
    sales["week"] = sales["week"].map(week_label)
    last_week = max(sales["week"])
    as_of = week_label(st.as_of_week) if st.as_of_week else add_weeks(last_week, 1)
    hist_weeks = week_range(add_weeks(as_of, -52), 52)
    fc_weeks = week_range(as_of, int(st.horizon_weeks))
    n, m, H, Fh = len(skus), len(sell_ids), len(hist_weeks), len(fc_weeks)
    si = {s: i for i, s in enumerate(skus["sku_id"])}
    li = {s: i for i, s in enumerate(sell_ids)}
    wi = {w: i for i, w in enumerate(hist_weeks)}

    # history arrays
    S, SO, NS, PR, LIVE = (np.zeros((n, m, H)) for _ in range(5))
    sh = sales[sales["week"].isin(wi) & sales["sku_id"].isin(si) & sales["location_id"].isin(li)]
    a, b, c = sh["sku_id"].map(si).to_numpy(), sh["location_id"].map(li).to_numpy(), sh["week"].map(wi).to_numpy()
    S[a, b, c] = pd.to_numeric(sh["units_sold"], errors="coerce").fillna(0).to_numpy()
    SO[a, b, c] = pd.to_numeric(sh.get("stockout_days", 0), errors="coerce").fillna(0).clip(0, 7).to_numpy()
    NS[a, b, c] = pd.to_numeric(sh.get("net_sales"), errors="coerce").fillna(0).to_numpy() if "net_sales" in sh else 0
    PR[a, b, c] = pd.to_numeric(sh.get("promo_flag", 0), errors="coerce").fillna(0).to_numpy()
    LIVE[a, b, c] = 1
    LIVE = LIVE.astype(bool)
    inv = data.inventory_weekly.copy()
    inv["week"] = inv["week"].map(week_label)
    inv = inv[inv["week"].isin(wi) & inv["sku_id"].isin(si)]
    OH, IT = np.zeros((n, m, H)), np.zeros((n, m, H))
    x = inv[inv["location_id"].isin(li)]
    OH[x["sku_id"].map(si), x["location_id"].map(li), x["week"].map(wi)] = pd.to_numeric(x["on_hand_units"], errors="coerce").fillna(0)
    IT[x["sku_id"].map(si), x["location_id"].map(li), x["week"].map(wi)] = pd.to_numeric(x["in_transit_units"], errors="coerce").fillna(0)
    OH_dc, IT_dc = np.zeros((n, H)), np.zeros((n, H))
    if dc_id:
        x = inv[inv["location_id"] == dc_id]
        OH_dc[x["sku_id"].map(si), x["week"].map(wi)] = pd.to_numeric(x["on_hand_units"], errors="coerce").fillna(0)
        IT_dc[x["sku_id"].map(si), x["week"].map(wi)] = pd.to_numeric(x["in_transit_units"], errors="coerce").fillna(0)

    # seasonal index by category and week of year (non-promo, in-stock weeks only)
    cats = skus["category"].fillna("").to_numpy()
    valid = LIVE & (PR == 0) & (SO == 0)
    woy_h = np.array([min(week_of_year(w), 52) for w in hist_weeks])
    woy_f = np.array([min(week_of_year(w), 52) for w in fc_weeks])
    I_h, I_f = np.ones((n, H)), np.ones((n, Fh))
    for cat in np.unique(cats):
        mk = cats == cat
        num = (S[mk] * valid[mk]).sum((0, 1))
        den = valid[mk].sum((0, 1))
        r = np.where(den > 0, num / np.maximum(den, 1), np.nan)
        if np.isnan(r).all() or np.nanmean(r) <= 0:
            continue
        r = pd.Series(r).interpolate(limit_direction="both").to_numpy()
        sm = np.convolve(np.r_[r[-1], r, r[0]], np.ones(3) / 3, "valid")
        idx = sm / sm.mean()
        by_woy = dict(zip(woy_h, idx, strict=True))
        I_h[mk] = idx
        I_f[mk] = np.array([by_woy.get(w, 1.0) for w in woy_f])

    # baseline: average of the last 8 weeks, excluding promo and stock-out weeks, de-seasonalised
    D = S / np.maximum(I_h[:, None, :], 1e-6)
    started = np.maximum.accumulate(LIVE & ((S > 0) | (OH > 0)), axis=2)
    V = valid & started
    k = int(st.baseline_weeks)
    win = slice(H - k, H)
    num, den = (D * V)[:, :, win].sum(2), V[:, :, win].sum(2)
    base = np.where(den > 0, num / np.maximum(den, 1), np.nan)
    fb_num, fb_den = (D * V)[:, :, H - 26:].sum(2), V[:, :, H - 26:].sum(2)
    base = np.where(np.isnan(base), np.where(fb_den > 0, fb_num / np.maximum(fb_den, 1), 0), base)

    F = base[:, :, None] * I_f[:, None, :]
    # promotions
    promo_f = np.zeros((n, Fh))
    promo_unplanned = np.zeros((n, Fh))      # lift of promotions not in the OTB sales plan
    for _, p in data.promotions.iterrows():
        w0, w1 = week_label(p["start_week"]), week_label(p["end_week"])
        wk = np.array([w0 <= w <= w1 for w in fc_weeks])
        if p.get("sku_id") and str(p.get("sku_id")) not in ("", "nan"):
            mk = (skus["sku_id"] == p["sku_id"]).to_numpy()
        else:
            mk = (skus["brand_id"] == p.get("brand_id")).to_numpy()
        lift = float(p["expected_lift_pct"]) / 100
        promo_f[np.ix_(mk, wk)] = np.maximum(promo_f[np.ix_(mk, wk)], lift)
        if str(p.get("in_otb_plan", "Y")).strip().upper().startswith("N"):
            promo_unplanned[np.ix_(mk, wk)] = np.maximum(promo_unplanned[np.ix_(mk, wk)], lift)
    F = F * (1 + promo_f[:, None, :])

    # lifecycle
    as_of_d = week_start(as_of)
    fcw = np.arange(Fh)
    launch_w = np.array([np.nan if pd.isna(d) else (pd.Timestamp(d).date() - as_of_d).days // 7 for d in skus["launch_date"]])
    end_w = np.array([np.nan if (d is None or pd.isna(d) or str(d) in ("", "None")) else (pd.Timestamp(d).date() - as_of_d).days / 7
                      for d in skus["end_date"]])
    life = skus["lifecycle"].to_numpy()
    lim_after = (life == "Limited life")[:, None] & ~np.isnan(end_w)[:, None] & (fcw[None, :] > np.nan_to_num(end_w)[:, None])
    F[np.broadcast_to(lim_after[:, None, :], F.shape)] = 0
    pre = ~np.isnan(launch_w)[:, None] & (fcw[None, :] < np.nan_to_num(launch_w, nan=-999)[:, None])
    F[np.broadcast_to(pre[:, None, :], F.shape)] = 0

    # launches: analog curve until 6 weeks of sales
    weeks_sold = (S.sum(1) > 0).sum(1)
    launch_rows = []
    for i in np.where(life == "Launch")[0]:
        if weeks_sold[i] >= st.launch_history_weeks:
            continue
        a_id = str(skus.at[i, "analog_sku_id"] or "")
        if a_id not in si:
            continue
        j = si[a_id]
        start = int(max(launch_w[i], 0)) if not np.isnan(launch_w[i]) else 0
        a_curve = base[j][:, None] * I_f[i][None, :]
        plu = pd.to_numeric(skus.at[i, "planned_launch_units"], errors="coerce")
        tot12 = a_curve[:, start:start + 12].sum()
        scale = (plu / tot12) if (pd.notna(plu) and tot12 > 0) else 1.0
        analog_fc = a_curve * scale
        analog_fc[:, :start] = 0
        actual_fc = F[i]
        rate_actual, rate_analog = actual_fc[:, start:start + 4].sum(), analog_fc[:, start:start + 4].sum()
        F[i] = np.maximum(analog_fc * (1 + promo_f[i])[None, :], actual_fc)
        ratio = rate_actual / rate_analog if rate_analog > 0 else np.nan
        launch_rows.append([skus.at[i, "sku_id"], a_id, int(weeks_sold[i]), round(float(scale), 2), ratio])
    launches = pd.DataFrame(launch_rows, columns=["sku_id", "analog_sku_id", "weeks_of_sales", "analog_scale", "actual_vs_analog"])

    # planner forecast overrides
    F_base = F.copy()
    for _, o in ov.forecast.iterrows():
        try:
            wk = fc_weeks.index(week_label(o["week"]))
        except ValueError:
            continue
        mk = (skus["brand_id"] == o["key"]).to_numpy() if str(o["scope"]).lower() == "brand" else (skus["sku_id"] == o["key"]).to_numpy()
        F[mk, :, wk] *= 1 + float(o["pct"]) / 100

    # backtest: one-week-ahead forecast on history, for sigma, accuracy and bias
    DV, VV = np.cumsum(D * V, axis=2), np.cumsum(V, axis=2)
    pad = lambda arr: np.concatenate([np.zeros(arr.shape[:2] + (1,)), arr], axis=2)  # noqa: E731
    DV, VV = pad(DV), pad(VV)
    tt = np.arange(H)
    lo = np.maximum(tt - k, 0)
    sumD = DV[:, :, tt] - DV[:, :, lo]
    sumV = VV[:, :, tt] - VV[:, :, lo]
    bt_b = np.where(sumV > 0, sumD / np.maximum(sumV, 1), np.nan)
    BT = bt_b * I_h[:, None, :] * (1 + HIST_PROMO_LIFT * PR)
    BT = np.where(LIVE & started, BT, np.nan)
    err = np.where(SO == 0, S - BT, np.nan)
    sw = slice(H - int(st.sigma_weeks), H)
    import warnings
    with np.errstate(all="ignore"), warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        cnt = np.sum(~np.isnan(err[:, :, sw]), axis=2)
        sigma = np.where(cnt >= 4, np.nanstd(err[:, :, sw], axis=2), np.nan)
    sigma = np.where(np.isnan(sigma), np.sqrt(np.maximum(F[:, :, :4].mean(2), 0)), sigma)   # Poisson fallback

    # parameters, safety stock and store replenishment
    P = _resolve_params(skus, data.parameters)
    sl, minw, maxw, tgtw = (P[c].to_numpy() for c in ("service_level", "min_wos", "max_wos", "target_wos"))
    case = skus["case_pack"].to_numpy(float)
    cost = skus["unit_cost"].to_numpy(float)
    avg4 = F[:, :, :4].mean(2)
    oh_now, it_now = OH[:, :, -1], IT[:, :, -1]
    lt_s = np.broadcast_to(transfer_wk[None, :], (n, m))
    ss_s = _ss(sigma, np.broadcast_to(sl[:, None], (n, m)), lt_s, np.ones((n, m)))
    out_s = np.zeros((n, m))
    dem_lt = np.zeros((n, m))
    for j in range(m):
        out_s[:, j] = _sum_weeks(F[:, j, :], lt_s[0, j] + 1) + ss_s[:, j]
        dem_lt[:, j] = _sum_weeks(F[:, j, :], lt_s[0, j])
    # never plan to land below min WOS (after lead-time sales) or above max WOS
    out_s = np.clip(out_s, minw[:, None] * avg4 + dem_lt, np.maximum(maxw[:, None] * avg4, minw[:, None] * avg4 + dem_lt))
    ip_s = oh_now + it_now
    tr_need = _round_case(np.maximum(out_s - ip_s, 0), np.broadcast_to(case[:, None], (n, m)))
    tr_need[avg4 <= 0] = 0
    # the DC can only ship what it has: allocate DC stock pro rata, in whole cases
    dc_avail = OH_dc[:, -1]
    need_tot = tr_need.sum(1)
    ratio = np.where(need_tot > 0, np.minimum(1, dc_avail / np.maximum(need_tot, 1e-9)), 0)
    tr_qty = np.floor(tr_need * ratio[:, None] / case[:, None]) * case[:, None]
    tr_short = tr_need - tr_qty
    with np.errstate(all="ignore"):
        wos_s = np.where(avg4 > 0, oh_now / avg4, np.where(oh_now > 0, np.inf, np.nan))
        proj_s = np.where(avg4 > 0, (ip_s + tr_qty - dem_lt) / avg4, np.nan)   # after this week's transfer lands
    rec_back = (S[:, :, -4:].sum(2) / 4)
    with np.errstate(all="ignore"):
        bwos_s = np.where(rec_back > 0, oh_now / rec_back, np.nan)
    no_sale = S[:, :, -int(st.aged_weeks):].sum(2) == 0

    nn, mm = np.meshgrid(np.arange(n), np.arange(m), indexing="ij")
    store = pd.DataFrame({
        "sku_id": skus["sku_id"].to_numpy()[nn.ravel()], "location_id": np.array(sell_ids)[mm.ravel()],
        "brand_id": skus["brand_id"].to_numpy()[nn.ravel()], "category": cats[nn.ravel()], "lifecycle": life[nn.ravel()],
        "on_hand": oh_now.ravel(), "in_transit": it_now.ravel(), "fc_now": F[:, :, 0].ravel(), "fc_week": avg4.ravel(), "wos": wos_s.ravel(),
        "backward_wos": bwos_s.ravel(), "min_wos": minw[nn.ravel()], "max_wos": maxw[nn.ravel()],
        "sigma": sigma.ravel(), "safety_stock": ss_s.ravel(), "order_up_to": out_s.ravel(), "inventory_position": ip_s.ravel(),
        "transfer_need": tr_need.ravel(), "transfer_qty": tr_qty.ravel(), "dc_short": tr_short.ravel(), "proj_wos_next_receipt": proj_s.ravel(), "no_sale_12w": no_sale.ravel(),
        "unit_cost": cost[nn.ravel()]})
    store = store[(store["fc_week"] > 0) | (store["on_hand"] > 0) | (store["in_transit"] > 0)].reset_index(drop=True)
    store["reason"] = np.where(store["wos"] < store["min_wos"], "below min", "replenish")
    transfers = store[store["transfer_need"] > 0][["sku_id", "location_id", "brand_id", "reason", "on_hand", "in_transit", "fc_week",
                                                   "wos", "min_wos", "safety_stock", "order_up_to", "transfer_need", "transfer_qty",
                                                   "dc_short"]].reset_index(drop=True)

    # DC replenishment from vendors
    vend = data.vendors.set_index("vendor_id")
    L = pd.to_numeric(skus["vendor_id"].map(vend["lead_time_weeks"]), errors="coerce").fillna(4).to_numpy()
    R = pd.to_numeric(skus["vendor_id"].map(vend["review_cycle_weeks"]), errors="coerce").fillna(1).to_numpy()
    F_net = F.sum(1)
    sig_net = np.sqrt(np.nansum(sigma ** 2, axis=1))
    ss_dc = _ss(sig_net, sl, L, R)
    out_dc = np.array([_sum_weeks(F_net[i], L[i] + R[i]) for i in range(n)]) + ss_dc
    avg4_net = F_net[:, :4].mean(1)
    out_dc = np.minimum(out_dc, maxw * avg4_net)

    po = data.open_pos.copy()
    if len(po):
        for col in ("qty_ordered", "qty_received"):
            po[col] = pd.to_numeric(po[col], errors="coerce").fillna(0)
        po["closed"] = po.get("closed", "N")
        po["closed"] = po["closed"].fillna("N").astype(str).str.upper().str.startswith("Y")
        po["remaining"] = np.where(po["closed"], 0, (po["qty_ordered"] - po["qty_received"]).clip(lower=0))
        po["promised_date"] = _date_ts(po["promised_date"])
        po["order_date"] = _date_ts(po["order_date"])
    else:
        po = pd.DataFrame(columns=["po_id", "vendor_id", "sku_id", "location_id", "qty_ordered", "qty_received",
                                   "order_date", "promised_date", "confirmed", "closed", "remaining"])
    on_order = po.groupby("sku_id")["remaining"].sum().reindex(skus["sku_id"]).fillna(0).to_numpy()
    dc_oh_now, dc_it_now = OH_dc[:, -1], IT_dc[:, -1]
    committed = tr_need.sum(1)   # what stores need this week is the DC's backorder
    ip_dc = dc_oh_now + dc_it_now + on_order - committed
    raw = np.maximum(out_dc - ip_dc, 0)
    blocked = np.full(n, "", dtype=object)
    blocked[life == "Discontinued"] = "Discontinued: no reorder"
    stop = (life == "Limited life") & ~np.isnan(end_w) & (end_w <= L + 2 * R)
    blocked[stop] = "Limited life: past the last order date"
    qty = _round_case(raw, case)
    qty[blocked != ""] = 0
    qty[avg4_net <= 0] = 0
    network_ip = ip_dc + oh_now.sum(1) + it_now.sum(1) + committed
    with np.errstate(all="ignore"):
        wos_net = np.where(avg4_net > 0, (dc_oh_now + oh_now.sum(1)) / avg4_net, np.nan)
        dem_L = np.array([_sum_weeks(F_net[i], L[i]) for i in range(n)])
        after = np.array([F_net[i, int(min(L[i], Fh - 1)):int(min(L[i], Fh - 1)) + 4].mean() for i in range(n)])
        proj_after = np.where(after > 0, (network_ip + qty - dem_L) / after, np.nan)
        proj_before = np.where(after > 0, (network_ip - dem_L) / after, np.nan)
    promo_soon = np.array([promo_f[i, :int(L[i] + R[i])].max() > 0 for i in range(n)])
    reason = np.where(life == "Launch", "launch", np.where(promo_soon, "promo", np.where(wos_net < minw, "below min", "replenish")))
    dc = pd.DataFrame({"sku_id": skus["sku_id"], "sku_name": skus["sku_name"], "brand_id": skus["brand_id"],
                       "vendor_id": skus["vendor_id"], "category": cats, "lifecycle": life, "dc_on_hand": dc_oh_now,
                       "dc_in_transit": dc_it_now, "open_po": on_order, "store_transfers": committed,
                       "fc_week": avg4_net, "network_wos": wos_net, "sigma": sig_net, "safety_stock": ss_dc,
                       "order_up_to": out_dc, "inventory_position": ip_dc, "raw_qty": raw, "case_pack": case,
                       "suggested_qty": qty, "unit_cost": cost, "lead_time_weeks": L, "review_weeks": R,
                       "proj_wos_before": proj_before, "proj_wos_after": proj_after, "reason": reason, "blocked": blocked,
                       "min_wos": minw, "max_wos": maxw, "target_wos": tgtw, "service_level": sl})

    orders = dc[dc["suggested_qty"] > 0].copy()
    orders["line_id"] = "SO-" + orders["vendor_id"].astype(str) + "-" + orders["sku_id"].astype(str)
    orders["moq_status"] = "ok"
    # MOQ by vendor
    vrows = []
    for vid, g in orders.groupby("vendor_id"):
        v = vend.loc[vid] if vid in vend.index else pd.Series(dtype=object)
        moq_v, moq_u = pd.to_numeric(v.get("moq_value"), errors="coerce"), pd.to_numeric(v.get("moq_units"), errors="coerce")
        tot_v = float((g["suggested_qty"] * g["unit_cost"]).sum())
        tot_u = float(g["suggested_qty"].sum())
        below = (pd.notna(moq_v) and tot_v < moq_v) or (pd.notna(moq_u) and tot_u < moq_u)
        status = "meets MOQ"
        if below and str(st.moq_rule).lower() == "hold":
            orders.loc[g.index, ["suggested_qty", "moq_status"]] = [0, "held: below MOQ"]
            status = "held: below MOQ"
        elif below:
            order_idx = g.sort_values("proj_wos_after").index.tolist()
            guard = 0
            while ((pd.notna(moq_v) and tot_v < moq_v) or (pd.notna(moq_u) and tot_u < moq_u)) and guard < 2000:
                ix = order_idx[guard % len(order_idx)]
                orders.at[ix, "suggested_qty"] += orders.at[ix, "case_pack"]
                orders.at[ix, "moq_status"] = "raised to MOQ"
                tot_v += orders.at[ix, "case_pack"] * orders.at[ix, "unit_cost"]
                tot_u += orders.at[ix, "case_pack"]
                guard += 1
            status = "raised to MOQ"
        vrows.append([vid, v.get("vendor_name", ""), len(g), tot_u, tot_v, moq_v, status])
    orders = orders[orders["suggested_qty"] > 0] if str(st.moq_rule).lower() == "hold" else orders
    # planner overrides on order lines
    orders["override_qty"] = np.nan
    orders["override_reason"] = ""
    if len(ov.orders):
        o = ov.orders.dropna(subset=["override_qty"]).set_index("line_id")
        hit = orders["line_id"].isin(o.index)
        orders.loc[hit, "override_qty"] = orders.loc[hit, "line_id"].map(o["override_qty"]).astype(float)
        orders.loc[hit, "override_reason"] = orders.loc[hit, "line_id"].map(o["reason"]).fillna("")
    orders["final_qty"] = np.where(orders["override_qty"].notna(), orders["override_qty"], orders["suggested_qty"])
    orders["cost"] = orders["final_qty"] * orders["unit_cost"]
    with np.errstate(all="ignore"):
        # astype(float): on pandas 3 an empty mapped string column stays str and cannot be subtracted
        def by_sku(values):
            return orders["sku_id"].map(dict(zip(dc["sku_id"], values, strict=True))).astype(float)
        aft = by_sku(after)
        orders["proj_wos_after"] = np.where(aft > 0, (by_sku(network_ip) + orders["final_qty"].astype(float) - by_sku(dem_L)) / aft,
                                            np.nan)
    orders["arrival_week"] = [add_weeks(as_of, int(lt)) for lt in orders["lead_time_weeks"]]
    orders["arrival_month"] = orders["arrival_week"].map(week_month)
    vendor_summary = pd.DataFrame(vrows, columns=["vendor_id", "vendor_name", "lines", "units", "value", "moq_value", "moq_status"])

    # ---------- OTB ----------
    F_plan = F_base * ((1 + promo_f - promo_unplanned) / (1 + promo_f))[:, None, :]   # sales plan excludes unplanned promos
    otb, otb_var, orders = _otb(skus, fc_weeks, F_plan, OH, OH_dc, IT, IT_dc, po, orders, P, ov, as_of, S, BT, hist_weeks, st)

    # ---------- accuracy by brand and month (backtest, SKU-month level) ----------
    accuracy = _accuracy(skus, S, BT, hist_weeks)

    # ---------- PO lines and vendor scorecard ----------
    po_lines, scorecard = _po_tables(data, po, as_of_d, skus)

    res = RetailResult(settings=st, as_of=as_of, hist_weeks=hist_weeks, fc_weeks=fc_weeks, skus=skus, locations=locs,
                       sell_ids=sell_ids, dc_id=dc_id, S=S, SO=SO, NS=NS, OH=OH, OH_dc=OH_dc, LIVE=LIVE, BT=BT, F=F,
                       F_base=F_base, params=P, store=store, dc=dc, transfers=transfers, orders=orders.reset_index(drop=True),
                       vendor_summary=vendor_summary, otb=otb, otb_variance=otb_var, accuracy=accuracy, po_lines=po_lines,
                       vendor_scorecard=scorecard, exceptions=pd.DataFrame(), launches=launches, overrides=ov)
    res.exceptions = _exceptions(res)
    return res


def _bucket(skus: pd.DataFrame, as_of: str, launch_weeks: int) -> np.ndarray:
    as_of_d = week_start(as_of)
    out = np.full(len(skus), "Replenishment", dtype=object)
    life = skus["lifecycle"].to_numpy()
    out[life == "Limited life"] = "Limited life"
    for i in np.where(life == "Launch")[0]:
        d = skus.at[i, "launch_date"]
        if pd.isna(d) or (as_of_d - pd.Timestamp(d).date()).days / 7 < launch_weeks:
            out[i] = "Core launches"
    return out


def _weeks_in_month(month: str) -> int:
    y, mo = int(month[:4]), int(month[5:7])
    first = pd.Timestamp(year=y, month=mo, day=1)
    days = pd.date_range(first, first + pd.offsets.MonthEnd(0))
    return int(sum(d.weekday() == 3 for d in days))     # Thursdays in the month


def _otb(skus, fc_weeks, F, OH, OH_dc, IT, IT_dc, po, orders, P, ov, as_of, S, BT, hist_weeks, st):
    cost = skus["unit_cost"].to_numpy(float)
    bucket = _bucket(skus, as_of, st.launch_weeks)
    months = sorted({week_month(w) for w in fc_weeks})[: int(st.otb_months) + 1]
    wk_month = np.array([week_month(w) for w in fc_weeks])
    sales_cost = np.stack([(F[:, :, wk_month == mo].sum((1, 2)) * cost) for mo in months], axis=1)   # n x months
    bom0 = (OH[:, :, -1].sum(1) + IT[:, :, -1].sum(1) + OH_dc[:, -1] + IT_dc[:, -1]) * cost
    tgt_brand = {}
    for b, g in P.assign(brand_id=skus["brand_id"]).groupby("brand_id"):
        tgt_brand[b] = float(ov.brand_target_wos.get(b, g["target_wos"].median()))
    po_due = po.copy()
    first_month = months[0]
    if len(po_due):
        po_due["month"] = po_due["promised_date"].map(lambda d: week_month(week_label(d)) if pd.notna(d) else first_month)
        po_due.loc[po_due["month"] < first_month, "month"] = first_month
        po_due["value"] = po_due["remaining"] * po_due["sku_id"].map(dict(zip(skus["sku_id"], cost, strict=True))).fillna(0)
        po_due["bucket"] = po_due["sku_id"].map(dict(zip(skus["sku_id"], bucket, strict=True)))
        po_due["brand_id"] = po_due["sku_id"].map(dict(zip(skus["sku_id"], skus["brand_id"], strict=True)))
    used = orders.assign(bucket=orders["sku_id"].map(dict(zip(skus["sku_id"], bucket, strict=True))))
    rows = []
    for b in skus["brand_id"].unique():
        plan_f = 1 + float(ov.brand_plan_pct.get(b, 0)) / 100
        tgt = tgt_brand.get(b, 6.0)
        for bk in BUCKETS:
            mk = ((skus["brand_id"] == b).to_numpy()) & (bucket == bk)
            if not mk.any():
                continue
            sales = sales_cost[mk].sum(0) * plan_f
            bom = float(bom0[mk].sum())
            for k_, mo in enumerate(months[:-1]):
                nxt = sales[k_ + 1] if k_ + 1 < len(months) - 1 else sales[k_] * _weeks_in_month(months[k_ + 1]) / max(_weeks_in_month(mo), 1)
                eom = nxt * tgt / max(_weeks_in_month(months[k_ + 1]), 1)
                onord = float(po_due.loc[(po_due.get("brand_id") == b) & (po_due.get("bucket") == bk) & (po_due.get("month") == mo), "value"].sum()) if len(po_due) else 0.0
                u = float(used.loc[(used["brand_id"] == b) & (used["bucket"] == bk) & (used["arrival_month"] == mo), "cost"].sum())
                otb_v = sales[k_] + eom - bom - onord
                rows.append([b, bk, mo, sales[k_], bom, eom, onord, otb_v, u, otb_v - u])
                bom = eom
    otb = pd.DataFrame(rows, columns=["brand_id", "bucket", "month", "planned_sales", "bom", "planned_eom", "on_order", "otb",
                                      "otb_used", "otb_remaining"])
    # OTB check on suggested lines: brand-month over budget -> rank by stockout risk, flag lines beyond budget
    orders = orders.copy()
    orders["otb_flag"] = ""
    orders["risk_rank"] = np.nan
    tot = otb.groupby(["brand_id", "month"])[["otb", "otb_used"]].sum().reset_index()
    for _, r in tot[tot["otb_used"] > tot["otb"].clip(lower=0) * (1 + st.otb_tolerance_pct / 100)].iterrows():
        g = orders[(orders["brand_id"] == r["brand_id"]) & (orders["arrival_month"] == r["month"])].sort_values("proj_wos_after")
        budget = max(float(r["otb"]), 0)
        cum = g["cost"].cumsum()
        orders.loc[g.index, "risk_rank"] = np.arange(1, len(g) + 1)
        orders.loc[g.index[cum > budget], "otb_flag"] = "over OTB: trim candidate"
    # variance for the last complete month
    last_m = week_month(add_weeks(as_of, -1))
    if last_m == week_month(as_of):
        last_m = None
    var_rows = []
    hm = np.array([week_month(w) for w in hist_weeks])
    if last_m and (hm == last_m).any():
        w_last = np.where(hm == last_m)[0]
        act = (S[:, :, w_last].sum((1, 2))) * cost
        pln = np.nan_to_num(BT[:, :, w_last]).sum((1, 2)) * cost
        eom_act = (OH[:, :, w_last[-1]].sum(1) + OH_dc[:, w_last[-1]]) * cost
        cur = months[0]
        for b in skus["brand_id"].unique():
            mk = (skus["brand_id"] == b).to_numpy()
            tgt = tgt_brand.get(b, 6.0)
            eom_plan = sales_cost[mk, 0].sum() * tgt / max(_weeks_in_month(cur), 1)
            var_rows.append([b, last_m, pln[mk].sum(), act[mk].sum(), act[mk].sum() - pln[mk].sum(), eom_plan,
                             eom_act[mk].sum(), eom_act[mk].sum() - eom_plan, eom_plan - eom_act[mk].sum()])
    otb_var = pd.DataFrame(var_rows, columns=["brand_id", "month", "planned_sales", "actual_sales", "sales_var",
                                              "planned_eom", "actual_eom", "eom_var", "otb_effect"])
    return otb, otb_var, orders


def _accuracy(skus, S, BT, hist_weeks) -> pd.DataFrame:
    hm = np.array([week_month(w) for w in hist_weeks])
    rows = []
    months = [mo for mo in dict.fromkeys(hm) if (hm == mo).sum() >= 4]
    for mo in months:
        w = hm == mo
        a = S[:, :, w].sum(1)                     # sku x weeks, all locations
        f = BT[:, :, w]
        ok = ~np.isnan(f).all(1)                  # weeks with a backtest
        f = np.nan_to_num(f).sum(1)
        a_m, f_m = (a * ok).sum(1), (f * ok).sum(1)
        for b in skus["brand_id"].unique():
            mk = (skus["brand_id"] == b).to_numpy()
            sa, sf = a_m[mk].sum(), f_m[mk].sum()
            if sa <= 0:
                continue
            wm = np.abs(a_m[mk] - f_m[mk]).sum() / sa
            rows.append([b, mo, sa, sf, 1 - wm, (sf - sa) / sa])
    return pd.DataFrame(rows, columns=["brand_id", "month", "actual", "forecast", "accuracy", "bias"])


def _po_tables(data, po, as_of_d, skus):
    if not len(po):
        return po, pd.DataFrame()
    rec = data.receipts.copy()
    rec["receipt_date"] = _date_ts(rec["receipt_date"])
    rec["qty"] = pd.to_numeric(rec["qty"], errors="coerce").fillna(0)
    p = po.copy()
    m_ = rec.merge(p[["po_id", "sku_id", "location_id", "promised_date"]], on=["po_id", "sku_id", "location_id"], how="left")
    on_time_qty = m_[m_["receipt_date"] <= m_["promised_date"]].groupby(["po_id", "sku_id", "location_id"])["qty"].sum()
    last_rec = m_.groupby(["po_id", "sku_id", "location_id"])["receipt_date"].max()
    key = list(zip(p["po_id"], p["sku_id"], p["location_id"], strict=True))
    p["received_on_time"] = [on_time_qty.get(k, 0.0) for k in key]
    p["last_receipt"] = [last_rec.get(k, pd.NaT) for k in key]
    asof = pd.Timestamp(as_of_d)
    p["open"] = p["remaining"] > 0
    p["days_late"] = np.where(p["open"] & (p["promised_date"] < asof), (asof - p["promised_date"]).dt.days, 0)
    p["status"] = np.where(~p["open"], "closed", np.where(p["days_late"] > 0, "late", "open"))
    p["unconfirmed"] = p["open"] & ~p["confirmed"].fillna("N").astype(str).str.upper().str.startswith("Y")
    p["brand_id"] = p["sku_id"].map(dict(zip(skus["sku_id"], skus["brand_id"], strict=True)))
    p["value_open"] = p["remaining"] * p["sku_id"].map(dict(zip(skus["sku_id"], skus["unit_cost"], strict=True))).fillna(0)
    due = p[p["promised_date"] < asof]
    due = due[due["promised_date"] >= asof - pd.Timedelta(weeks=13)]
    vend = data.vendors.set_index("vendor_id")
    rows = []
    for vid in sorted(set(p["vendor_id"])):
        g, d = p[p["vendor_id"] == vid], due[due["vendor_id"] == vid]
        fill = d["received_on_time"].sum() / d["qty_ordered"].sum() if d["qty_ordered"].sum() else np.nan
        ontime = ((d["received_on_time"] >= d["qty_ordered"]) | (d["closed"] & (d["received_on_time"] >= d["qty_received"]) & (d["qty_received"] > 0))).mean() if len(d) else np.nan
        rows.append([vid, vend.loc[vid, "vendor_name"] if vid in vend.index else "", len(d), fill, ontime,
                     float(pd.to_numeric(vend.loc[vid, "target_fill_rate"], errors="coerce")) if vid in vend.index else np.nan,
                     int(g["open"].sum()), int((g["status"] == "late").sum()), int(g["unconfirmed"].sum()),
                     float(g.loc[g["status"] == "late", "days_late"].mean()) if (g["status"] == "late").any() else 0.0,
                     float(g["value_open"].sum())])
    sc = pd.DataFrame(rows, columns=["vendor_id", "vendor_name", "lines_due_13w", "fill_rate", "on_time_pct", "target_fill_rate",
                                     "open_lines", "late_lines", "unconfirmed_lines", "avg_days_late", "open_value"])
    return p, sc


def _exceptions(r: RetailResult) -> pd.DataFrame:
    st = r.settings
    names = dict(zip(r.skus["sku_id"], r.skus["sku_name"], strict=True))
    rows = []

    def add(kind, sev, brand, sku, loc, detail, action, value):
        rows.append([kind, sev, brand, sku, loc, detail, action, float(value or 0)])

    s = r.store
    for x in s[(s["fc_week"] > 0) & (s["proj_wos_next_receipt"] < s["min_wos"]) & (s["on_hand"] > 0)].itertuples():
        add("Stockout risk", "High", x.brand_id, x.sku_id, x.location_id,
            f"{names.get(x.sku_id, '')}: {x.on_hand:.0f} on hand, {x.wos:.1f} weeks of supply; projected {x.proj_wos_next_receipt:.1f} at the next receipt vs min {x.min_wos:.0f}.",
            f"Transfer {x.transfer_qty:.0f} from the DC now" if x.transfer_qty > 0 else "Expedite the open transfer", x.fc_week * x.unit_cost)
    for x in r.dc[(r.dc["fc_week"] > 0) & (r.dc["proj_wos_before"] < r.dc["min_wos"]) & (r.dc["blocked"] == "")].itertuples():
        add("Stockout risk", "High", x.brand_id, x.sku_id, r.dc_id or "network",
            f"{x.sku_name}: network projected {x.proj_wos_before:.1f} weeks of supply at the next vendor receipt vs min {x.min_wos:.0f}.",
            "Expedite the open PO or raise the order", x.fc_week * x.unit_cost * x.lead_time_weeks)
    for x in s[(s["on_hand"] <= 0) & (s["fc_now"] > 0)].itertuples():
        add("Out of stock now", "High", x.brand_id, x.sku_id, x.location_id, f"{names.get(x.sku_id, '')}: 0 on hand, forecast {x.fc_week:.1f} a week.",
            "Transfer from the DC or another store", x.fc_week * x.unit_cost)
    for x in s[(s["on_hand"] > 0) & ((s["wos"] > s["max_wos"]) | ((s["fc_week"] <= 0) & s["lifecycle"].isin(["Limited life", "Discontinued"])))].itertuples():
        excess = x.on_hand - (x.max_wos * x.fc_week if x.fc_week > 0 else 0)
        add("Excess", "Medium", x.brand_id, x.sku_id, x.location_id,
            f"{names.get(x.sku_id, '')}: {x.on_hand:.0f} on hand, " + (f"{x.wos:.0f} weeks of supply vs max {x.max_wos:.0f}." if x.fc_week > 0 else "no forecast demand."),
            "Stop orders, transfer, or flag for markdown", excess * x.unit_cost)
    d = r.dc
    for x in d[(d["dc_on_hand"] > 0) & ((d["fc_week"] <= 0) | (d["dc_on_hand"] > d["max_wos"] * d["fc_week"]))].itertuples():
        excess = x.dc_on_hand - (x.max_wos * x.fc_week if x.fc_week > 0 else 0)
        add("Excess", "Medium", x.brand_id, x.sku_id, r.dc_id or "DC", f"{x.sku_name}: {x.dc_on_hand:.0f} at the DC; " +
            ("no forecast demand." if x.fc_week <= 0 else f"above {x.max_wos:.0f} weeks of network demand."),
            "Stop orders, transfer, or flag for markdown", excess * x.unit_cost)
    for x in s[(s["on_hand"] > 0) & s["no_sale_12w"]].itertuples():
        add("Aged stock", "Medium", x.brand_id, x.sku_id, x.location_id, f"{names.get(x.sku_id, '')}: {x.on_hand:.0f} units, no sale in {st.aged_weeks}+ weeks.",
            "Review with Merchandising", x.on_hand * x.unit_cost)
    p = r.po_lines
    if len(p):
        for x in p[p["status"] == "late"].itertuples():
            add("Late PO", "High" if x.days_late > 14 else "Medium", x.brand_id, x.sku_id, x.location_id,
                f"{x.po_id} ({x.vendor_id}): {x.remaining:.0f} of {x.qty_ordered:.0f} still due, {x.days_late:.0f} days late.",
                "Follow up with the vendor", x.value_open)
        asof = pd.Timestamp(week_start(r.as_of))
        for x in p[p["unconfirmed"] & (p["order_date"] < asof - pd.Timedelta(days=st.unconfirmed_days))].itertuples():
            add("Unconfirmed PO", "Low", x.brand_id, x.sku_id, x.location_id, f"{x.po_id} ({x.vendor_id}) ordered {x.order_date:%d %b}, not confirmed.",
                "Ask the vendor to confirm", x.value_open)
    acc = r.accuracy.sort_values("month")
    for b, g in acc.groupby("brand_id"):
        last2 = g.tail(2)
        if len(last2) == 2 and (last2["accuracy"] < st.forecast_miss_accuracy).all():
            add("Forecast miss", "High", b, "", "", f"Accuracy {last2['accuracy'].iloc[0]:.0%} and {last2['accuracy'].iloc[1]:.0%} in the last two months; bias {last2['bias'].mean():+.0%}.",
                "Review forecast inputs: trend, promotions, distribution changes", 0)
    t = r.otb.groupby(["brand_id", "month"])[["otb", "otb_used"]].sum().reset_index()
    tol = 1 + st.otb_tolerance_pct / 100
    for x in t[(t["otb_used"] > t["otb"].clip(lower=0) * tol) & (t["otb_used"] > 0)].itertuples():
        add("OTB overspend", "High", x.brand_id, "", "", f"{x.month}: suggested orders ${x.otb_used:,.0f} vs OTB ${x.otb:,.0f}.",
            "Trim the lowest-risk suggested lines", x.otb_used - max(x.otb, 0))
    for x in r.launches[r.launches["actual_vs_analog"] >= 1.5].itertuples():
        add("Hot launch", "High", r.skus.loc[r.skus["sku_id"] == x.sku_id, "brand_id"].iloc[0], x.sku_id, "",
            f"{names.get(x.sku_id, '')}: selling {x.actual_vs_analog:.1f}x its analog after {x.weeks_of_sales} weeks.",
            "Pull the reorder forward; plan on actual sales, not the analog", 0)
    ex = pd.DataFrame(rows, columns=["exception", "severity", "brand_id", "sku_id", "location_id", "detail", "action", "value"])
    ex = _group_store_rows(ex, set(r.sell_ids), names)
    sev = {"High": 0, "Medium": 1, "Low": 2}
    ex["_s"] = ex["severity"].map(sev)
    return ex.sort_values(["_s", "value"], ascending=[True, False]).drop(columns="_s").reset_index(drop=True)


def _group_store_rows(ex: pd.DataFrame, stores: set, names: dict) -> pd.DataFrame:
    """One row per SKU and exception for store-level exceptions, listing the locations."""
    st_rows = ex["location_id"].isin(stores)
    if not st_rows.any():
        return ex
    g = ex[st_rows].groupby(["exception", "severity", "brand_id", "sku_id", "action"], as_index=False).agg(
        locs=("location_id", list), value=("value", "sum"), detail=("detail", "first"))
    out = []
    for x in g.itertuples():
        locs = sorted(x.locs)
        detail = x.detail if len(locs) == 1 else f"{names.get(x.sku_id, '')}: {len(locs)} locations ({', '.join(locs)}). First: {x.detail.split(': ', 1)[-1]}"
        out.append([x.exception, x.severity, x.brand_id, x.sku_id, ", ".join(locs), detail, x.action, x.value])
    grouped = pd.DataFrame(out, columns=ex.columns)
    return pd.concat([ex[~st_rows], grouped], ignore_index=True)


# ---------- metrics for a filter ----------
def metrics(r: RetailResult, brands=None, categories=None, loc_types=None, weeks: tuple[str, str] | None = None) -> dict:
    """Retail KPIs for a filter; every ratio sums units or dollars first, then divides."""
    sk = np.ones(len(r.skus), bool)
    if brands:
        sk &= r.skus["brand_id"].isin(brands).to_numpy()
    if categories:
        sk &= r.skus["category"].isin(categories).to_numpy()
    types = dict(zip(r.locations["location_id"], r.locations["type"], strict=True))
    lt = set(loc_types or ["Store", "Online", "DC"])
    lm = np.array([types.get(lid) in lt for lid in r.sell_ids])
    use_dc = "DC" in lt and r.dc_id is not None
    w0, w1 = weeks or (r.hist_weeks[-13], r.hist_weeks[-1])
    wm = np.array([w0 <= w <= w1 for w in r.hist_weeks])
    cost = r.skus["unit_cost"].to_numpy(float)
    price = r.skus["retail_price"].to_numpy(float)
    S, OH = r.S[sk][:, lm][:, :, wm], r.OH[sk][:, lm]
    out = {}
    out["units_sold"] = float(S.sum())
    out["net_sales"] = float(r.NS[sk][:, lm][:, :, wm].sum())
    out["plan_sales"] = float((np.nan_to_num(r.BT[sk][:, lm][:, :, wm]).sum((1, 2)) * price[sk]).sum())
    out["sales_vs_plan"] = out["net_sales"] / out["plan_sales"] - 1 if out["plan_sales"] else np.nan
    fc4 = r.F[sk][:, lm, :4].sum((1, 2)) / 4 if lm.any() else np.zeros(sk.sum())
    if use_dc and not lm.any():
        fc4 = r.F[sk][:, :, :4].sum((1, 2)) / 4
    oh_now = OH[:, :, -1].sum() + (r.OH_dc[sk, -1].sum() if use_dc else 0)
    out["on_hand_units"] = float(oh_now)
    out["wos"] = float(oh_now / fc4.sum()) if fc4.sum() > 0 else np.nan
    live = r.LIVE[sk][:, lm][:, :, wm]
    so = r.SO[sk][:, lm][:, :, wm]
    out["in_stock"] = float(1 - (so * live).sum() / (7 * live.sum())) if live.sum() else np.nan
    idx = np.where(wm)[0]
    prev = r.OH[sk][:, lm][:, :, idx[0] - 1] if idx[0] > 0 else r.OH[sk][:, lm][:, :, idx[0]]
    ohw = r.OH[sk][:, lm][:, :, idx]
    oh_prev = np.concatenate([prev[:, :, None], ohw[:, :, :-1]], axis=2)
    received = np.clip(ohw - oh_prev + S, 0, None).sum()
    out["sell_through"] = float(S.sum() / (prev.sum() + received)) if (prev.sum() + received) > 0 else np.nan
    acc = r.accuracy[r.accuracy["brand_id"].isin(r.skus.loc[sk, "brand_id"].unique())]
    months = {week_month(w) for w in r.hist_weeks if w0 <= w <= w1}
    acc = acc[acc["month"].isin(months)]
    if len(acc):
        out["accuracy"] = float(1 - (np.abs(acc["actual"] - acc["forecast"]).sum() / acc["actual"].sum())) if False else \
            float(1 - ((1 - acc["accuracy"]) * acc["actual"]).sum() / acc["actual"].sum())
        out["bias"] = float((acc["forecast"].sum() - acc["actual"].sum()) / acc["actual"].sum())
    else:
        out["accuracy"] = out["bias"] = np.nan
    cogs = (S.sum((1, 2)) * cost[sk]).sum() * 52 / max(wm.sum(), 1)
    inv_cost = (ohw.sum(1) * cost[sk][:, None]).sum(0)
    if use_dc:
        inv_cost = inv_cost + (r.OH_dc[sk][:, idx] * cost[sk][:, None]).sum(0)
    out["turns"] = float(cogs / inv_cost.mean()) if inv_cost.mean() > 0 else np.nan
    st_ = r.store[r.store["sku_id"].isin(r.skus.loc[sk, "sku_id"]) & r.store["location_id"].isin(np.array(r.sell_ids)[lm])]
    out["excess_units"] = float(np.clip(st_["on_hand"] - st_["max_wos"] * st_["fc_week"], 0, None).sum())
    out["aged_units"] = float(st_.loc[st_["no_sale_12w"], "on_hand"].sum())
    p = r.po_lines
    if len(p):
        asof = pd.Timestamp(week_start(r.as_of))
        lo_d, hi_d = pd.Timestamp(week_start(w0)), min(pd.Timestamp(week_start(w1)) + pd.Timedelta(days=6), asof)
        d = p[p["sku_id"].isin(r.skus.loc[sk, "sku_id"]) & (p["promised_date"] >= lo_d) & (p["promised_date"] <= hi_d)]
        out["vendor_fill_rate"] = float(d["received_on_time"].sum() / d["qty_ordered"].sum()) if d["qty_ordered"].sum() else np.nan
        out["on_time_receipt"] = float((d["received_on_time"] >= d["qty_ordered"]).mean()) if len(d) else np.nan
    return out


def brand_table(r: RetailResult, categories=None, loc_types=None, weeks=None) -> pd.DataFrame:
    rows = []
    bnames = r.skus.groupby("brand_id")["brand_id"].first()
    for b in bnames.index:
        if categories and r.skus.loc[r.skus["brand_id"] == b, "category"].iloc[0] not in categories:
            continue
        k = metrics(r, [b], None, loc_types, weeks)
        prm = r.params[r.skus["brand_id"] == b]
        mn, mx, goal = prm["min_wos"].median(), prm["max_wos"].median(), prm["in_stock_goal"].median()
        wos_status = "red" if k["wos"] < mn else ("amber" if k["wos"] > mx else "green")
        status = "red" if (wos_status == "red" or k["in_stock"] < goal) else wos_status
        rows.append({"brand_id": b, "net_sales": k["net_sales"], "sales_vs_plan": k["sales_vs_plan"], "wos": k["wos"],
                     "in_stock": k["in_stock"], "in_stock_goal": goal, "sell_through": k["sell_through"],
                     "accuracy": k["accuracy"], "bias": k["bias"], "turns": k["turns"],
                     "vendor_fill_rate": k.get("vendor_fill_rate", np.nan), "status": status})
    return pd.DataFrame(rows)


def weekly_trend(r: RetailResult, brands=None, categories=None, loc_types=None) -> pd.DataFrame:
    sk = np.ones(len(r.skus), bool)
    if brands:
        sk &= r.skus["brand_id"].isin(brands).to_numpy()
    if categories:
        sk &= r.skus["category"].isin(categories).to_numpy()
    types = dict(zip(r.locations["location_id"], r.locations["type"], strict=True))
    lm = np.array([types.get(lid) in set(loc_types or ["Store", "Online", "DC"]) for lid in r.sell_ids])
    if not lm.any():
        lm = np.ones(len(r.sell_ids), bool)
    S, BT, SO, LV = r.S[sk][:, lm], np.nan_to_num(r.BT[sk][:, lm]), r.SO[sk][:, lm], r.LIVE[sk][:, lm]
    bt_any = ~np.isnan(r.BT[sk][:, lm]).all((0, 1))
    hist = pd.DataFrame({"week": r.hist_weeks, "actual": S.sum((0, 1)), "forecast": np.where(bt_any, BT.sum((0, 1)), np.nan),
                         "in_stock": 1 - (SO * LV).sum((0, 1)) / np.maximum(7 * LV.sum((0, 1)), 1),
                         "on_hand": r.OH[sk][:, lm].sum((0, 1))})
    fut = pd.DataFrame({"week": r.fc_weeks, "actual": np.nan, "forecast": r.F[sk][:, lm].sum((0, 1)),
                        "forecast_before_overrides": r.F_base[sk][:, lm].sum((0, 1)), "in_stock": np.nan, "on_hand": np.nan})
    return pd.concat([hist, fut], ignore_index=True)


def z_for(sl: float) -> float:
    return z_value(sl)
