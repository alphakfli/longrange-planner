# Retail Replenishment module

A weekly store-and-DC planning module inside LongRange Planner. It turns brand and SKU sales history into a forecast, suggests store transfers and vendor orders in case packs, checks them against vendor MOQ and an open-to-buy (OTB) budget, and lists the exceptions a planning analyst works through each day. It reuses LongRange's safety-stock function.

Code: `src/longrange/retail/` (models, sample, engine, io). Dashboard: `app/retail_page.py`, opened with **Module → Retail replenishment** in the sidebar.

## Planning logic

Weeks are ISO weeks (`2026-W49`); a week belongs to the month of its Thursday. The as-of week defaults to the week after the last sales week. Every roll-up sums units or dollars first, then divides.

1. **Seasonal index.** For each category, average units per SKU-location by week of year, using only weeks with no promotion and no stock-out; smoothed over 3 weeks and scaled to an average of 1.
2. **Baseline.** For each SKU and selling location: the average of the last 8 weeks of de-seasonalised sales, leaving out promotion and stock-out weeks (falls back to the last 26 weeks).
3. **Forecast.** Baseline × seasonal index of the forecast week × (1 + promotion lift). Limited-life SKUs stop after `end_date`; SKUs not yet launched are 0 before `launch_date`.
4. **Launches.** Until a launch has 6 weeks of sales it follows its `analog_sku_id`, scaled so its first 12 weeks equal `planned_launch_units`. If it already sells faster than the analog, the higher of the two is used, and a Hot launch exception is raised at 1.5× or more.
5. **Planner overrides.** A week's forecast can be changed by % for a brand or a SKU, with a reason; the forecast before overrides is kept.
6. **Forecast error.** A one-week-ahead backtest on history (same method, promo weeks lifted 30%). σ = standard deviation of the error over the last 26 weeks, stock-out weeks left out.
7. **Store transfers** (stores and online, from the DC; lead time = `transfer_days` ÷ 7, review 1 week):
   - safety stock = z × σ × √(lead time + review), with `safety_stock()` from `longrange.planning.safety_stock`
   - order-up-to = forecast over (lead time + review) + safety stock, never below min WOS after lead-time sales and never above max WOS
   - need = order-up-to − (on hand + in transit), rounded up to the case pack; the DC ships what it has, pro rata, in whole cases (`dc_short` is the rest).
8. **Vendor orders** (the DC, on the sum of store demand; vendor lead time and review cycle):
   - σ = √(Σ store σ²); order-up-to = network forecast over (lead time + review) + safety stock, capped at max WOS
   - inventory position = DC on hand + in transit + open PO quantity not received − this week's store transfer needs (the DC's backorders)
   - suggested = order-up-to − inventory position, rounded up to the case pack. Discontinued SKUs never reorder; limited-life SKUs stop once `end_date` is within lead time + 2 review cycles.
   - reason: launch, promo (a promotion inside lead time + review), below min (network WOS below min) or replenish.
9. **MOQ.** If a vendor's total is below `moq_value` (or `moq_units`), the `moq_rule` setting either raises the riskiest lines (lowest projected WOS first) a case at a time until MOQ is met, or holds the whole order to the next cycle.
10. **OTB check.** Each line is priced at unit cost and lands in the month of its arrival week. If a brand's orders arriving in a month exceed its OTB (beyond `otb_tolerance_pct`), lines are ranked by stockout risk and those beyond the budget are flagged as trim candidates.

## Open to buy

```
OTB = planned sales + planned EOM inventory − BOM inventory − on order due this month      (at cost)
planned EOM = next month's planned sales × target WOS ÷ weeks in that month
BOM of the first month = network on hand + in transit; BOM of later months = planned EOM of the month before
```

Planned sales come from the forecast before planner overrides, without the lift of promotions marked `in_otb_plan = N` (added after the budget was set). Each brand is split into three buckets: Replenishment (core), Limited life, and Core launches (launches in their first 12 weeks). OTB used = suggested orders arriving in the month. The dashboard lets the planner change a brand's sales plan (%) and target WOS and recalculates live. Variance for the last complete month: actual vs planned sales, actual vs planned EOM, and OTB effect = planned EOM − actual EOM.

## Metrics

| Metric | Formula |
| --- | --- |
| Weeks of supply | on hand ÷ average forecast per week over the next 4 weeks |
| Backward WOS | on hand ÷ average actual units per week over the last 4 weeks |
| Sell-through | units sold in period ÷ (on hand at start + units received in period); received = on hand change + units sold |
| In-stock rate | 1 − Σ stock-out days ÷ (7 × SKU-location-weeks on sale) |
| Vendor fill rate | units received by the promised date ÷ units ordered, PO lines promised in the period |
| On-time receipt | PO lines fully received by the promised date ÷ PO lines due |
| Forecast accuracy | 1 − Σ\|actual − forecast\| ÷ Σ actual, SKU-month level, by brand and month (one-week-ahead forecast) |
| Forecast bias | (Σ forecast − Σ actual) ÷ Σ actual |
| Turns | annualised cost of goods sold ÷ average inventory at cost |
| Excess units | on hand above max WOS × weekly forecast |
| Aged stock | units at a location with no sale in 12+ weeks |

Brand status: red when WOS is below min or in-stock is below goal, amber when WOS is above max, green otherwise.

## Exceptions

| Exception | Trigger |
| --- | --- |
| Stockout risk | store: projected WOS after this week's transfer below min (usually the DC cannot send enough); network: projected WOS when the next vendor order can land below min |
| Out of stock now | 0 on hand at a location with forecast this week |
| Excess | WOS above max, or stock of a limited-life or discontinued SKU with no forecast (stores and DC) |
| Aged stock | no sale in 12+ weeks |
| Late PO | promised date passed and quantity still open |
| Unconfirmed PO | not confirmed and ordered more than 3 days ago |
| Forecast miss | brand accuracy below 70% in each of the last two months |
| OTB overspend | brand orders arriving in a month above its OTB |
| Hot launch | a launch selling 1.5× its analog or more |

Store-level exceptions are grouped by SKU, listing the locations.

## Data format

One workbook with a sheet per table, CSVs named by table, or a .zip of CSVs. The dashboard's Data tab downloads a blank template and the sample as CSVs.

### brands (required)

One row per brand.

| Column | Required | Meaning |
| --- | --- | --- |
| `brand_id` | yes |  |
| `brand_name` |  |  |
| `vendor_id` | yes |  |
| `category` |  | Skincare, Makeup, Haircare, Fragrance ... |

### skus (required)

One row per SKU.

| Column | Required | Meaning |
| --- | --- | --- |
| `sku_id` | yes |  |
| `sku_name` |  |  |
| `brand_id` | yes |  |
| `category` |  |  |
| `subcategory` |  |  |
| `lifecycle` |  | Core, Launch, Limited life or Discontinued |
| `launch_date` |  |  |
| `end_date` |  | Last selling date (limited life) |
| `unit_cost` | yes |  |
| `retail_price` |  |  |
| `case_pack` |  | Units per case: suggested quantities are whole cases |
| `analog_sku_id` |  | Launches: the SKU whose sales curve the launch follows |
| `planned_launch_units` |  | Launches: planned units for the first 12 weeks, all locations |

### locations (required)

Stores, the DC and online.

| Column | Required | Meaning |
| --- | --- | --- |
| `location_id` | yes |  |
| `location_name` |  |  |
| `type` | yes | Store, DC or Online |
| `region` |  |  |
| `open_date` |  |  |
| `transfer_days` |  | Days from the DC to this location |

### vendors (required)

Vendors that supply the DC.

| Column | Required | Meaning |
| --- | --- | --- |
| `vendor_id` | yes |  |
| `vendor_name` |  |  |
| `lead_time_weeks` | yes |  |
| `review_cycle_weeks` |  |  |
| `moq_units` |  |  |
| `moq_value` |  | Minimum order at cost |
| `target_fill_rate` |  |  |

### sales_weekly (required)

Sales by SKU, selling location and week.

| Column | Required | Meaning |
| --- | --- | --- |
| `sku_id` | yes |  |
| `location_id` | yes |  |
| `week` | yes |  |
| `units_sold` | yes |  |
| `net_sales` |  |  |
| `promo_flag` |  | 1 when the SKU was on promotion that week |
| `stockout_days` |  | Days out of stock that week (0-7) |

### inventory_weekly (required)

Stock at week end by SKU and location.

| Column | Required | Meaning |
| --- | --- | --- |
| `sku_id` | yes |  |
| `location_id` | yes |  |
| `week` | yes |  |
| `on_hand_units` | yes |  |
| `in_transit_units` |  |  |

### open_pos

Vendor PO lines, open and recently closed.

| Column | Required | Meaning |
| --- | --- | --- |
| `po_id` | yes |  |
| `vendor_id` | yes |  |
| `sku_id` | yes |  |
| `location_id` | yes |  |
| `qty_ordered` | yes |  |
| `qty_received` |  |  |
| `order_date` |  |  |
| `promised_date` | yes |  |
| `confirmed` |  | Y when the vendor confirmed the line |
| `closed` |  | Y when the line is closed and any short quantity cancelled |

### receipts

Receipt lines against POs.

| Column | Required | Meaning |
| --- | --- | --- |
| `po_id` | yes |  |
| `sku_id` | yes |  |
| `location_id` | yes |  |
| `qty` | yes |  |
| `receipt_date` | yes |  |

### promotions

Planned promotions by SKU or brand.

| Column | Required | Meaning |
| --- | --- | --- |
| `promo_id` |  |  |
| `sku_id` |  |  |
| `brand_id` |  |  |
| `start_week` | yes |  |
| `end_week` | yes |  |
| `expected_lift_pct` | yes |  |
| `in_otb_plan` |  | N when the promotion was added after the OTB sales plan was set |

### parameters

Stock targets by SKU, brand, category or all; the most specific level wins.

| Column | Required | Meaning |
| --- | --- | --- |
| `level` | yes | sku, brand, category or all |
| `key` |  | The SKU, brand or category id |
| `target_wos` |  |  |
| `min_wos` |  |  |
| `max_wos` |  |  |
| `service_level` |  |  |
| `in_stock_goal` |  |  |

Parameters without a value fall back level by level (SKU → brand → category → all) to the defaults: `target_wos` 6.0, `min_wos` 3.0, `max_wos` 12.0, `service_level` 0.95, `in_stock_goal` 0.95.

### settings

Two columns, `key` and `value`.

| Key | Default |
| --- | --- |
| `as_of_week` | blank |
| `horizon_weeks` | 26 |
| `moq_rule` | raise |
| `otb_months` | 6 |
| `otb_tolerance_pct` | 5.0 |
| `baseline_weeks` | 8 |
| `sigma_weeks` | 26 |
| `aged_weeks` | 12 |
| `forecast_miss_accuracy` | 0.7 |
| `unconfirmed_days` | 3 |
| `launch_weeks` | 12 |
| `launch_history_weeks` | 6 |

## Sample data

Lumière Beauty (fictional): 1 DC, 8 stores and online; 12 fictional brands; 600 SKUs (396 core, 96 launches, 84 limited life, 24 discontinued); 10 vendors with lead times of 2 to 10 weeks, case packs of 6 to 24 and MOQs by value; 52 weeks of history simulated week by week, so stock, stock-outs, PO lines and receipts agree. As-of week 2026-W49.

Planted situations: the Aurelune moisturizer below min at three stores; a Rouvaine +40% promotion added after the budget; a Calvessa serum launch selling well above its analog; vendor V07 (Teintora) shipping late and short; Strandmere demand falling for ten weeks; Lumivelle summer sets left over after the program ended.
