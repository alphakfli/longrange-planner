"""Acceptance tests for the Retail Replenishment module (from the module spec)."""

import numpy as np
import pandas as pd
import pytest

from longrange.retail.engine import RetailOverrides, _round_case, brand_table, metrics, run_retail
from longrange.retail.io import load_retail_files, orders_workbook, retail_csv_zip, retail_template_bytes
from longrange.retail.models import RetailData, RetailSettings, week_label, week_month
from longrange.retail.sample import build_retail_sample


@pytest.fixture(scope="module")
def sample():
    return build_retail_sample()


@pytest.fixture(scope="module")
def res(sample):
    return run_retail(sample)


def _tiny(stockout_week=None, promo_week=None):
    """1 SKU, 1 DC, 2 stores, 12 weeks of history: small enough to check by hand."""
    weeks = [week_label(pd.Timestamp("2026-09-07") + pd.Timedelta(weeks=i)) for i in range(12)]
    sales, inv = [], []
    for w in weeks:
        for loc, u in (("S1", 10), ("S2", 20)):
            so = 3 if w == stockout_week else 0
            pr = 1 if w == promo_week else 0
            sales.append(["K1", loc, w, u * (0.5 if so else (2 if pr else 1)), u * 10.0, pr, so])
            inv.append(["K1", loc, w, 40 if loc == "S1" else 60, 0])
        inv.append(["K1", "DC", w, 300, 0])
    return RetailData(
        brands=pd.DataFrame([["B", "Brand", "V", "Skincare"]], columns=["brand_id", "brand_name", "vendor_id", "category"]),
        skus=pd.DataFrame([["K1", "Cream", "B", "Skincare", "Moisturizer", "Core", "2020-01-01", None, 5.0, 10.0, 12, "", None]],
                          columns=["sku_id", "sku_name", "brand_id", "category", "subcategory", "lifecycle", "launch_date", "end_date",
                                   "unit_cost", "retail_price", "case_pack", "analog_sku_id", "planned_launch_units"]),
        locations=pd.DataFrame([["DC", "DC", "DC", "", None, 0], ["S1", "S1", "Store", "", None, 7], ["S2", "S2", "Store", "", None, 7]],
                               columns=["location_id", "location_name", "type", "region", "open_date", "transfer_days"]),
        vendors=pd.DataFrame([["V", "Vendor", 2, 1, None, 100, .95]], columns=["vendor_id", "vendor_name", "lead_time_weeks",
                                                                             "review_cycle_weeks", "moq_units", "moq_value", "target_fill_rate"]),
        sales_weekly=pd.DataFrame(sales, columns=["sku_id", "location_id", "week", "units_sold", "net_sales", "promo_flag", "stockout_days"]),
        inventory_weekly=pd.DataFrame(inv, columns=["sku_id", "location_id", "week", "on_hand_units", "in_transit_units"]),
        settings=RetailSettings(horizon_weeks=8))


def test_metrics_match_hand_calculation():
    r = run_retail(_tiny())
    k = metrics(r, weeks=(r.hist_weeks[-4], r.hist_weeks[-1]))
    # flat 30 units a week, no seasonality signal: forecast 30/week, on hand 40 + 60 + DC 300
    assert r.F[0].sum(0)[:4] == pytest.approx([30] * 4, rel=1e-6)
    assert k["wos"] == pytest.approx(400 / 30)
    assert k["in_stock"] == 1.0
    # sell-through over 4 weeks: 120 sold / (100 on hand at start + 120 received)
    assert k["sell_through"] == pytest.approx(120 / 220)


def test_brand_totals_are_sums_first(res):
    bt = brand_table(res)
    tot = metrics(res)
    assert bt["net_sales"].sum() == pytest.approx(tot["net_sales"])
    # WOS of the total is not the average of brand WOS: it is total stock / total forecast
    oh = res.OH[:, :, -1].sum() + res.OH_dc[:, -1].sum()
    assert tot["wos"] == pytest.approx(oh / (res.F[:, :, :4].sum() / 4))


def test_stockout_and_promo_weeks_are_excluded_from_the_baseline():
    base = run_retail(_tiny())
    so = run_retail(_tiny(stockout_week=_tiny().sales_weekly["week"].iloc[-1]))
    pr = run_retail(_tiny(promo_week=_tiny().sales_weekly["week"].iloc[-1]))
    assert so.F[0, :, 0].sum() == pytest.approx(base.F[0, :, 0].sum())
    assert pr.F[0, :, 0].sum() == pytest.approx(base.F[0, :, 0].sum())


def test_suggested_quantities_are_whole_cases_and_never_negative(res):
    o = res.orders
    assert (o["suggested_qty"] > 0).all()
    assert ((o["suggested_qty"] % o["case_pack"]) == 0).all()
    t = res.transfers
    assert (t["transfer_qty"] >= 0).all()
    assert (_round_case(np.array([-3.0, 0.0, 1.0, 12.0, 12.1]), np.array([12.0] * 5)) == [0, 0, 12, 12, 24]).all()


def test_discontinued_never_and_limited_life_stops_before_end(res):
    d = res.dc
    assert (d.loc[d["lifecycle"] == "Discontinued", "suggested_qty"] == 0).all()
    ll = d[d["lifecycle"] == "Limited life"]
    ending = ll[ll["blocked"] != ""]
    assert len(ending) and (ending["suggested_qty"] == 0).all()
    assert not res.orders["sku_id"].isin(d.loc[d["lifecycle"] == "Discontinued", "sku_id"]).any()


def test_otb_recalculates_when_plan_or_target_changes(sample, res):
    b = "B01"
    first = res.otb[(res.otb["brand_id"] == b)].groupby("month")["otb"].sum().iloc[0]
    up = run_retail(sample, RetailOverrides(brand_plan_pct={b: 10}))
    more = run_retail(sample, RetailOverrides(brand_target_wos={b: 14}))
    assert up.otb[up.otb["brand_id"] == b].groupby("month")["otb"].sum().iloc[0] > first
    assert more.otb[more.otb["brand_id"] == b].groupby("month")["otb"].sum().iloc[0] > first
    # the identity holds on every line
    o = res.otb
    assert np.allclose(o["otb"], o["planned_sales"] + o["planned_eom"] - o["bom"] - o["on_order"])


def test_overrides_keep_the_original_and_a_reason(sample, res):
    line = res.orders[res.orders["brand_id"] != "B01"].iloc[0]
    r2 = run_retail(sample, RetailOverrides(orders=pd.DataFrame([[line["line_id"], 0, "Store reset next month"]],
                                                                columns=["line_id", "override_qty", "reason"]),
                                            forecast=pd.DataFrame([["brand", "B01", res.fc_weeks[0], 20, "Event"]],
                                                                  columns=["scope", "key", "week", "pct", "reason"])))
    x = r2.orders.set_index("line_id").loc[line["line_id"]]
    assert x["suggested_qty"] == line["suggested_qty"] and x["final_qty"] == 0 and x["override_reason"] == "Store reset next month"
    b01 = (r2.skus["brand_id"] == "B01").to_numpy()
    assert r2.F[b01, :, 0].sum() == pytest.approx(r2.F_base[b01, :, 0].sum() * 1.2)


def test_sample_demo_scenarios(sample, res):
    ex = res.exceptions
    # 1 routine replenishment: moisturizer below min at three stores, case-pack order, vendor meets MOQ
    t = res.transfers[res.transfers["sku_id"] == "AUR-MOI-001"]
    assert len(t) == 3 and (t["reason"] == "below min").all() and (t["transfer_qty"] % 12 == 0).all()
    assert res.vendor_summary.set_index("vendor_id").at["V01", "moq_status"] == "meets MOQ"
    # 2 promo build: Rouvaine goes over OTB
    assert ((ex["exception"] == "OTB overspend") & (ex["brand_id"] == "B05")).any()
    assert (res.orders.loc[res.orders["brand_id"] == "B05", "reason"] == "promo").any()
    # 3 hot launch
    assert ((ex["exception"] == "Hot launch") & (ex["sku_id"] == "CAL-SER-L05")).any()
    # 4 vendor problem: V07 fill rate well below target, brand status red
    sc = res.vendor_scorecard.set_index("vendor_id")
    assert sc.at["V07", "fill_rate"] < 0.85 and sc.drop("V07")["fill_rate"].min() > 0.95
    assert brand_table(res).set_index("brand_id").at["B07", "status"] == "red"
    # planted: forecast miss and leftover limited-life stock
    assert ((ex["exception"] == "Forecast miss") & (ex["brand_id"] == "B09")).any()
    assert (ex["detail"].str.contains("Summer") & (ex["exception"] == "Excess")).any()


def test_hold_rule_and_files_round_trip(sample):
    from dataclasses import replace
    held = run_retail(replace(sample, settings=replace(sample.settings, moq_rule="hold")))
    assert (held.orders["suggested_qty"] > 0).all()
    data, issues = load_retail_files({"retail.zip": retail_csv_zip(sample)})
    assert not [i for i in issues if i.severity == "error"]
    assert len(data.skus) == 600 and data.settings.as_of_week == "2026-W49"
    assert retail_template_bytes()[:2] == b"PK"
    assert orders_workbook(held)[:2] == b"PK"
    assert week_month("2026-W53") == "2026-12"
