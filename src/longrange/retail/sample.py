"""Fictional beauty retailer "Lumiere Beauty" for the Retail Replenishment module.

1 DC, 8 stores and online; 12 fictional brands across skincare, makeup, haircare and fragrance;
600 SKUs (core, launches, limited life, a few discontinued); 10 vendors; 52 weeks of history.
The history is simulated week by week (store orders from the DC, DC orders from vendors), so stock,
stock-outs, PO lines and receipts are consistent with each other.

Planted problems, one per demo scenario:
- AUR-MOI-001 Aurelune Daily Moisturizer is below its minimum weeks of supply at three stores.
- Rouvaine (makeup) has a +40% promotion starting in 3 weeks, inside its vendor's lead time plus review cycle.
- CAL-SER-L01, a new Calvessa serum launched 4 weeks ago, sells at twice its analog.
- Vendor V07 (Teintora) ships late and short: about 78% fill rate.
- Strandmere (haircare) demand has been falling for ten weeks, so its forecast ran high for two months.
- The Lumivelle summer set (limited life) ended in September with stock left over.
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from longrange.retail.models import (
    RetailData,
    RetailSettings,
    add_weeks,
    week_of_year,
    week_range,
    week_start,
)

AS_OF = "2026-W49"
HIST = 52

BRANDS = [  # id, name, vendor, category, subcategories, retail price, cost share
    ("B01", "Aurelune Skin", "V01", "Skincare", ["Moisturizer", "Serum", "Cleanser", "SPF", "Eye"], 42, .42),
    ("B02", "Calvessa Lab", "V02", "Skincare", ["Serum", "Moisturizer", "Toner", "Mask", "Eye"], 48, .40),
    ("B03", "Mireloa Botanics", "V03", "Skincare", ["Cleanser", "Moisturizer", "Oil", "Mask", "Serum"], 34, .44),
    ("B04", "Dermaquill", "V03", "Skincare", ["Serum", "Moisturizer", "SPF", "Exfoliant", "Eye"], 39, .43),
    ("B05", "Rouvaine", "V04", "Makeup", ["Lipstick", "Foundation", "Mascara", "Blush", "Palette"], 29, .38),
    ("B06", "Lumivelle", "V05", "Makeup", ["Foundation", "Concealer", "Highlighter", "Lip gloss", "Palette"], 32, .38),
    ("B07", "Teintora", "V07", "Makeup", ["Foundation", "Powder", "Brow", "Liner", "Lipstick"], 26, .40),
    ("B08", "Halveri Hair", "V06", "Haircare", ["Shampoo", "Conditioner", "Mask", "Styling", "Oil"], 27, .41),
    ("B09", "Strandmere", "V06", "Haircare", ["Shampoo", "Conditioner", "Serum", "Styling", "Treatment"], 31, .41),
    ("B10", "Ambrevoix", "V08", "Fragrance", ["Eau de parfum", "Eau de toilette", "Body mist", "Travel spray", "Set"], 96, .45),
    ("B11", "Noctaline", "V09", "Fragrance", ["Eau de parfum", "Eau de toilette", "Body mist", "Candle", "Set"], 88, .45),
    ("B12", "Florenvy", "V10", "Fragrance", ["Eau de parfum", "Eau de toilette", "Body mist", "Travel spray", "Set"], 79, .46),
]
VENDORS = [  # id, name, lead weeks, review weeks, moq value, case pack, fill rate, late weeks
    ("V01", "Aurelune Laboratories", 4, 1, 4000, 12, .98, 0),
    ("V02", "Calvessa Group", 5, 1, 5000, 12, .97, 0),
    ("V03", "Greenfold Beauty Distribution", 6, 2, 8000, 12, .96, 0),
    ("V04", "Rouvaine Cosmetics", 3, 1, 3000, 6, .98, 0),
    ("V05", "Lumivelle Studio", 4, 1, 3000, 6, .97, 0),
    ("V06", "Halbrook Hair Co.", 2, 1, 2500, 24, .98, 0),
    ("V07", "Teintora Makeup", 5, 1, 3000, 12, .80, 2),
    ("V08", "Ambrevoix Parfums", 10, 2, 15000, 6, .97, 0),
    ("V09", "Noctaline Maison", 8, 2, 12000, 6, .96, 0),
    ("V10", "Florenvy Fragrances", 8, 2, 10000, 6, .97, 0),
]
STORES = [("DC01", "Distribution centre", "DC", "Central", 0), ("ST01", "Downtown", "Store", "Central", 1.45),
          ("ST02", "Yorkdale", "Store", "North", 1.30), ("ST03", "Eaton", "Store", "Central", 1.20),
          ("ST04", "Square One", "Store", "West", 1.05), ("ST05", "Scarborough", "Store", "East", 0.90),
          ("ST06", "Markville", "Store", "North", 0.80), ("ST07", "Oakville", "Store", "West", 0.75),
          ("ST08", "Kingston", "Store", "East", 0.60), ("ONL", "Online", "Online", "National", 1.90)]


def _season(category: str, woy: int) -> float:
    s = 1.0
    if woy >= 45:  # holiday build to week 51
        peak = {"Fragrance": 2.6, "Makeup": 1.8, "Skincare": 1.5, "Haircare": 1.3}[category]
        s *= 1 + (peak - 1) * min((woy - 44) / 7, 1.0) * (0.55 if woy >= 52 else 1)
    if woy <= 2:
        s *= 0.8
    if category == "Skincare" and 10 <= woy <= 20:
        s *= 1.25
    if category == "Fragrance" and woy in (6, 7):
        s *= 1.35
    return s


def build_retail_sample(seed: int = 7) -> RetailData:
    rng = np.random.default_rng(seed)
    hist_weeks = week_range(add_weeks(AS_OF, -HIST), HIST)
    as_of_start = week_start(AS_OF)
    vend = {v[0]: v for v in VENDORS}

    brands = pd.DataFrame([[b[0], b[1], b[2], b[3]] for b in BRANDS], columns=["brand_id", "brand_name", "vendor_id", "category"])
    vendors = pd.DataFrame([[v[0], v[1], v[2], v[3], None, v[4], 0.95] for v in VENDORS],
                           columns=["vendor_id", "vendor_name", "lead_time_weeks", "review_cycle_weeks", "moq_units",
                                    "moq_value", "target_fill_rate"])
    locations = pd.DataFrame([[s[0], s[1], s[2], s[3], "2015-03-01", 0 if s[2] == "DC" else (2 if s[2] == "Online" else 3)]
                              for s in STORES], columns=["location_id", "location_name", "type", "region", "open_date", "transfer_days"])

    # ---------- SKUs ----------
    sku_rows, rate = [], []
    for bid, bname, vid, cat, subs, price, cost_share in BRANDS:
        prefix = bname[:3].upper()
        cases = vend[vid][5]
        core = []
        for i in range(50):
            sub = subs[i % 5]
            code = sub[:3].upper()
            if i < 33:
                life, ld, ed, sid = "Core", "2021-01-01", None, f"{prefix}-{code}-{i + 1:03d}"
            elif i < 35:
                life, ld, ed, sid = "Discontinued", "2020-01-01", str(as_of_start - timedelta(weeks=int(rng.integers(6, 14)))), f"{prefix}-{code}-{i + 1:03d}"
            elif i < 43:
                k = i - 34
                weeks_ago = [18, 14, 10, 7, 4, 2, -3, -7][k - 1]
                ld = str(as_of_start - timedelta(weeks=weeks_ago))
                life, ed, sid = "Launch", None, f"{prefix}-{code}-L{k:02d}"
            else:
                k = i - 42
                if k <= 3:   # holiday sets
                    ld, ed = str(as_of_start - timedelta(weeks=8)), "2026-12-31"
                elif k <= 5:  # summer collection, ended
                    ld, ed = "2026-05-04", "2026-09-27"
                else:         # spring collection, coming
                    ld, ed = "2027-02-01", "2027-05-30"
                life, sid = "Limited life", f"{prefix}-{code}-T{k:02d}"
            p = round(price * rng.uniform(.7, 1.4))
            base = rng.lognormal(np.log(2.4), .55) * (0.45 if cat == "Fragrance" else 1)
            if life == "Limited life":
                base *= 1.6
            analog, plu = "", None
            if life == "Launch":
                analog = core[(i - 35) % len(core)][0]
                plu = None
            sku_rows.append([sid, f"{bname} {sub} {i + 1}", bid, cat, sub, life, ld, ed, round(p * cost_share, 2), p, cases, analog, plu])
            rate.append(base)
            if life == "Core":
                core.append((sid, base))
    skus = pd.DataFrame(sku_rows, columns=["sku_id", "sku_name", "brand_id", "category", "subcategory", "lifecycle", "launch_date",
                                           "end_date", "unit_cost", "retail_price", "case_pack", "analog_sku_id", "planned_launch_units"])
    rate = np.array(rate)
    # named demo SKUs
    skus.loc[skus["sku_id"] == "AUR-MOI-001", "sku_name"] = "Aurelune Daily Moisturizer 50 ml"
    i_moist = skus.index[skus["sku_id"] == "AUR-MOI-001"][0]
    rate[i_moist] = 6.0
    hot = skus.index[(skus["brand_id"] == "B02") & (skus["lifecycle"] == "Launch")][4]  # launched 4 weeks ago
    skus.loc[hot, ["sku_id", "sku_name", "subcategory"]] = ["CAL-SER-L05", "Calvessa Peptide Glow Serum 30 ml", "Serum"]
    analog_rates = {r[0]: rt for r, rt in zip(sku_rows, rate, strict=True)}
    shares = np.array([s[4] for s in STORES[1:]])
    for i in skus.index[skus["lifecycle"] == "Launch"]:
        a = skus.at[i, "analog_sku_id"]
        a_rate = analog_rates.get(a, 2.0)
        rate[i] = a_rate * rng.uniform(.8, 1.2)
        ld = pd.Timestamp(skus.at[i, "launch_date"]).date()
        seas12 = sum(_season(skus.at[i, "category"], (ld + timedelta(weeks=w)).isocalendar()[1]) for w in range(12))
        skus.at[i, "planned_launch_units"] = round(a_rate * shares.sum() * seas12)
    hot_analog = next(c[0] for c in sku_rows if c[2] == "B02" and c[5] == "Core" and c[4] == "Serum")
    skus.at[hot, "analog_sku_id"] = hot_analog
    ld = pd.Timestamp(skus.at[hot, "launch_date"]).date()
    skus.at[hot, "planned_launch_units"] = round(analog_rates[hot_analog] * shares.sum()
                                                 * sum(_season("Skincare", (ld + timedelta(weeks=w)).isocalendar()[1]) for w in range(12)))
    rate[hot] = analog_rates[hot_analog] * 2.0
    later = (skus["brand_id"] == "B09") & skus["sku_id"].str.contains("-L0[6-8]$")
    skus.loc[later, "planned_launch_units"] = (skus.loc[later, "planned_launch_units"] * 0.6).round()  # cut after the decline
    summer = skus.index[(skus["brand_id"] == "B06") & (skus["lifecycle"] == "Limited life") & (skus["end_date"] == "2026-09-27")]
    skus.loc[summer, "sku_name"] = ["Lumivelle Summer Glow Set", "Lumivelle Summer Lip Duo"]

    n, m, H = len(skus), len(STORES) - 1, HIST
    sell_ids = [s[0] for s in STORES[1:]]
    cats = skus["category"].to_numpy()
    life = skus["lifecycle"].to_numpy()
    launch_w = np.array([(pd.Timestamp(d).date() - as_of_start).days // 7 + H for d in skus["launch_date"]])
    end_w = np.array([H + 999 if not isinstance(d, str) else (pd.Timestamp(d).date() - as_of_start).days // 7 + H for d in skus["end_date"]])
    brand_idx = skus["brand_id"].map({b[0]: k for k, b in enumerate(BRANDS)}).to_numpy()
    vendor_of = skus["brand_id"].map(dict(zip(brands["brand_id"], brands["vendor_id"], strict=True))).to_numpy()

    # ---------- demand ----------
    season = np.array([[_season(c, week_of_year(w)) for w in hist_weeks] for c in cats])          # n x H
    promo = np.zeros((n, H))
    past_promos = {"B03": (19, 21), "B06": (36, 37), "B10": (6, 7), "B01": (14, 15)}
    for b, (w0, w1) in past_promos.items():
        for t, w in enumerate(hist_weeks):
            if w0 <= week_of_year(w) <= w1 and w.startswith("2026"):
                promo[brand_idx == [k for k, x in enumerate(BRANDS) if x[0] == b][0], t] = 1
    trend = np.ones((n, H))
    trend[brand_idx == 8, H - 10:] = np.linspace(0.85, 0.35, 10)   # Strandmere decline
    active = (np.arange(H)[None, :] >= launch_w[:, None]) & (np.arange(H)[None, :] <= end_w[:, None])
    disc = life == "Discontinued"
    mean = rate[:, None, None] * shares[None, :, None] * (season * trend * (1 + 0.35 * promo) * active)[:, None, :]
    mean[disc] *= 0.6
    demand = rng.poisson(mean).astype(float)

    # ---------- weekly simulation: stores order from the DC, the DC orders from vendors ----------
    lead = np.array([vend[v][2] for v in vendor_of])
    fill = np.array([vend[v][6] for v in vendor_of])
    late = np.array([vend[v][7] for v in vendor_of])
    case = skus["case_pack"].to_numpy(float)
    exp_rate = rate[:, None] * shares[None, :]
    store_cover = np.where(vendor_of == "V07", 2.5, 4.0)   # Teintora runs lean in stores
    store_oh = np.round(exp_rate * 5)
    store_oh[~active[:, 0]] = 0
    dc_oh = np.round(exp_rate.sum(1) * (lead + 4))
    dc_oh[~active[:, 0]] = 0
    in_transit = np.zeros((n, m))
    pipeline = []  # (arrive_t, sku_idx, qty, po_id, promised_t, order_t, ordered_qty)
    sales = np.zeros((n, m, H))
    so_days = np.zeros((n, m, H))
    inv_store = np.zeros((n, m, H))
    intr_store = np.zeros((n, m, H))
    inv_dc = np.zeros((n, H))
    po_lines = []
    po_seq = 5000
    for t in range(H):
        store_oh += in_transit
        in_transit = np.zeros((n, m))
        # DC receipts
        keep = []
        for p in pipeline:
            if p[0] == t:
                dc_oh[p[1]] += p[2]
            else:
                keep.append(p)
        pipeline = keep
        d = demand[:, :, t]
        sold = np.minimum(d, store_oh)
        short = d > store_oh
        frac = np.where(d > 0, store_oh / np.maximum(d, 1e-9), 1)
        so_days[:, :, t] = np.where(short, np.clip(np.round(7 * (1 - frac)), 1, 7), 0)
        sales[:, :, t] = sold
        store_oh = store_oh - sold
        # store orders (order up to 4 weeks of expected sales), filled from DC stock
        sea_next = season[:, min(t + 1, H - 1)][:, None]
        target = np.ceil(exp_rate * sea_next * trend[:, t][:, None] * store_cover[:, None])
        target[(~active[:, min(t + 1, H - 1)]) | disc] = 0
        need = np.maximum(target - store_oh, 0)
        need = np.ceil(need / case[:, None]) * case[:, None]
        tot = need.sum(1)
        ratio = np.where(tot > 0, np.minimum(1, dc_oh / np.maximum(tot, 1e-9)), 0)
        ship = np.floor(need * ratio[:, None])
        in_transit = ship
        dc_oh = dc_oh - ship.sum(1)
        # DC orders from vendors every review cycle
        for v in VENDORS:
            vid, L, R = v[0], v[2], v[3]
            if t % R:
                continue
            idx = np.where(vendor_of == vid)[0]
            idx = idx[active[idx, min(t + L, H - 1)] & ~disc[idx] & (end_w[idx] > t + L + 2 * R)]
            if not len(idx):
                continue
            on_order = np.zeros(n)
            for p in pipeline:
                on_order[p[1]] += p[2]
            # echelon order-up-to: DC + stores + pipeline cover lead time + review + 5 weeks (store stock and buffer)
            fut = [min(t + k, H - 1) for k in range(1, L + R + (3 if vid == "V07" else 6))]
            dem = (exp_rate[idx].sum(1)[:, None] * season[idx][:, fut] * trend[idx][:, fut]).sum(1)
            ech = dc_oh[idx] + on_order[idx] + store_oh[idx].sum(1) + in_transit[idx].sum(1)
            qty = np.maximum(dem - ech, 0)
            qty = np.ceil(qty / case[idx]) * case[idx]
            if qty.sum() == 0:
                continue
            po_seq += 1
            po = f"PO-{po_seq}"
            for j, q in zip(idx, qty, strict=True):
                if q <= 0:
                    continue
                bad = v[6] < .9
                worse = bad and t >= H - 7           # V07 got worse in the last 7 weeks
                f = (0.7 if worse else fill[j]) if bad else rng.uniform(fill[j], 1.0)
                full_p = (0.55 if worse else 0.8) if bad else 0.97
                shipped = q if rng.random() < full_p else np.floor(q * f / case[j]) * case[j]
                lt = L + (int(rng.integers(1, late[j] + 1)) if late[j] and rng.random() < (0.5 if worse else 0.05) else 0)
                pipeline.append((t + lt, j, shipped, po, t + L, t, q))
                po_lines.append([po, vid, j, q, t, t + L, t + lt, shipped])
        inv_store[:, :, t] = store_oh
        intr_store[:, :, t] = in_transit
        inv_dc[:, t] = dc_oh

    # ---------- planted end states ----------
    for s in (0, 2, 4):  # moisturizer low at Downtown, Eaton, Scarborough
        inv_store[i_moist, s, H - 1] = 2
        intr_store[i_moist, s, H - 1] = 0
    for j in summer:  # leftover summer sets
        inv_store[j, :, H - 1] = np.round(rng.uniform(8, 20, m))
        inv_dc[j, H - 1] = 240
    inv_dc[i_moist, H - 1] = 240                 # the DC has moisturizer to send
    inv_store[hot, :, H - 1] = np.round(exp_rate[hot] * 0.9)
    inv_dc[hot, H - 1] = 36

    # ---------- tables ----------
    nn, mm, hh = np.meshgrid(np.arange(n), np.arange(m), np.arange(H), indexing="ij")
    flat = (nn.ravel(), mm.ravel(), hh.ravel())
    live = active[flat[0], flat[2]] | (sales[flat] > 0) | (inv_store[flat] > 0)
    sku_ids = skus["sku_id"].to_numpy()
    price = skus["retail_price"].to_numpy(float)
    prom_f = promo[flat[0], flat[2]]
    sw = pd.DataFrame({"sku_id": sku_ids[flat[0]], "location_id": np.array(sell_ids)[flat[1]],
                       "week": np.array(hist_weeks)[flat[2]], "units_sold": sales[flat],
                       "net_sales": np.round(sales[flat] * price[flat[0]] * (1 - 0.2 * prom_f), 2),
                       "promo_flag": prom_f, "stockout_days": so_days[flat]})[live].reset_index(drop=True)
    inv = pd.DataFrame({"sku_id": sku_ids[flat[0]], "location_id": np.array(sell_ids)[flat[1]],
                        "week": np.array(hist_weeks)[flat[2]], "on_hand_units": inv_store[flat],
                        "in_transit_units": intr_store[flat]})[live].reset_index(drop=True)
    dn, dh = np.meshgrid(np.arange(n), np.arange(H), indexing="ij")
    dc_live = (active[dn.ravel(), dh.ravel()]) | (inv_dc[dn.ravel(), dh.ravel()] > 0)
    inv_dc_df = pd.DataFrame({"sku_id": sku_ids[dn.ravel()], "location_id": "DC01", "week": np.array(hist_weeks)[dh.ravel()],
                              "on_hand_units": inv_dc[dn.ravel(), dh.ravel()], "in_transit_units": 0.0})[dc_live]
    inventory = pd.concat([inv, inv_dc_df], ignore_index=True)

    def wdate(t, dow=2):
        return week_start(add_weeks(hist_weeks[0], int(t))) + timedelta(days=dow)

    pos, rec = [], []
    for po, vid, j, q, ot, pt, at, shipped in po_lines:
        if pt < H - 16 and at < H:
            continue  # older closed lines dropped
        received = shipped if at < H else 0
        short = at < H and received < q
        # short lines are closed (remainder cancelled), except V07's backorders from the last 6 weeks
        closed = "Y" if short and not (vid == "V07" and pt >= H - 6) else "N"
        pos.append([po, vid, sku_ids[j], "DC01", q, received, wdate(ot, 0), wdate(pt), "Y", closed])
        if received:
            rec.append([po, sku_ids[j], "DC01", received, wdate(at, 1)])
    open_pos = pd.DataFrame(pos, columns=["po_id", "vendor_id", "sku_id", "location_id", "qty_ordered", "qty_received",
                                          "order_date", "promised_date", "confirmed", "closed"])
    # a few recent lines not yet confirmed by the vendor
    recent = open_pos.index[(pd.to_datetime(open_pos["order_date"]) >= pd.Timestamp(as_of_start - timedelta(days=8)))
                            & (open_pos["qty_received"] == 0)]
    open_pos.loc[rng.choice(recent, size=min(len(recent), 9), replace=False), "confirmed"] = "N"
    receipts = pd.DataFrame(rec, columns=["po_id", "sku_id", "location_id", "qty", "receipt_date"])

    promotions = pd.DataFrame([   # PR-01 was added after the OTB budget was set
        ["PR-01", "", "B05", add_weeks(AS_OF, 3), add_weeks(AS_OF, 5), 40, "N"],
        ["PR-02", "", "B10", "2027-W06", "2027-W07", 35, "Y"],
        ["PR-03", "", "B01", "2027-W10", "2027-W11", 30, "Y"],
    ], columns=["promo_id", "sku_id", "brand_id", "start_week", "end_week", "expected_lift_pct", "in_otb_plan"])
    parameters = pd.DataFrame([
        ["all", "", 11, 3, 12, .95, .95],
        ["category", "Fragrance", 15, 4, 16, .95, .93],
        ["brand", "B05", 6, 3, 10, .95, .95],   # Rouvaine's budget was cut to 6 weeks of supply
        ["sku", "AUR-MOI-001", 6, 3, 10, .98, .98],
    ], columns=["level", "key", "target_wos", "min_wos", "max_wos", "service_level", "in_stock_goal"])
    skus["end_date"] = skus["end_date"].where(skus["end_date"].notna(), None)
    return RetailData(brands=brands, skus=skus, locations=locations, vendors=vendors, sales_weekly=sw,
                      inventory_weekly=inventory, open_pos=open_pos, receipts=receipts, promotions=promotions,
                      parameters=parameters, settings=RetailSettings(as_of_week=AS_OF))
