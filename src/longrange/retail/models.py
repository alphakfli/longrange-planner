"""Retail Replenishment data model: ten weekly tables keyed by SKU, location, vendor and ISO week.

Weeks are ISO week labels such as ``2026-W48`` (dates are accepted on import and turned into
the week that contains them). A week belongs to the month of its Thursday, the ISO rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date, datetime, timedelta

import pandas as pd

from longrange.models import Column


def _c(name, kind="text", required=False, default=None, help=""):
    return Column(name, kind, required, default, help)


RETAIL_SCHEMA: dict[str, dict] = {
    "brands": {"required": True, "help": "One row per brand.", "columns": [
        _c("brand_id", required=True), _c("brand_name", default=""), _c("vendor_id", required=True),
        _c("category", default="", help="Skincare, Makeup, Haircare, Fragrance ...")]},
    "skus": {"required": True, "help": "One row per SKU.", "columns": [
        _c("sku_id", required=True), _c("sku_name", default=""), _c("brand_id", required=True),
        _c("category", default=""), _c("subcategory", default=""),
        _c("lifecycle", default="Core", help="Core, Launch, Limited life or Discontinued"),
        _c("launch_date", "date", default=None), _c("end_date", "date", default=None, help="Last selling date (limited life)"),
        _c("unit_cost", "number", required=True), _c("retail_price", "number", default=None),
        _c("case_pack", "number", default=1.0, help="Units per case: suggested quantities are whole cases"),
        _c("analog_sku_id", default="", help="Launches: the SKU whose sales curve the launch follows"),
        _c("planned_launch_units", "number", default=None, help="Launches: planned units for the first 12 weeks, all locations")]},
    "locations": {"required": True, "help": "Stores, the DC and online.", "columns": [
        _c("location_id", required=True), _c("location_name", default=""),
        _c("type", required=True, help="Store, DC or Online"), _c("region", default=""), _c("open_date", "date", default=None),
        _c("transfer_days", "number", default=3.0, help="Days from the DC to this location")]},
    "vendors": {"required": True, "help": "Vendors that supply the DC.", "columns": [
        _c("vendor_id", required=True), _c("vendor_name", default=""),
        _c("lead_time_weeks", "number", required=True), _c("review_cycle_weeks", "number", default=1.0),
        _c("moq_units", "number", default=None), _c("moq_value", "number", default=None, help="Minimum order at cost"),
        _c("target_fill_rate", "number", default=0.95)]},
    "sales_weekly": {"required": True, "help": "Sales by SKU, selling location and week.", "columns": [
        _c("sku_id", required=True), _c("location_id", required=True), _c("week", required=True),
        _c("units_sold", "number", required=True), _c("net_sales", "number", default=None),
        _c("promo_flag", "number", default=0.0, help="1 when the SKU was on promotion that week"),
        _c("stockout_days", "number", default=0.0, help="Days out of stock that week (0-7)")]},
    "inventory_weekly": {"required": True, "help": "Stock at week end by SKU and location.", "columns": [
        _c("sku_id", required=True), _c("location_id", required=True), _c("week", required=True),
        _c("on_hand_units", "number", required=True), _c("in_transit_units", "number", default=0.0)]},
    "open_pos": {"required": False, "help": "Vendor PO lines, open and recently closed.", "columns": [
        _c("po_id", required=True), _c("vendor_id", required=True), _c("sku_id", required=True),
        _c("location_id", required=True), _c("qty_ordered", "number", required=True),
        _c("qty_received", "number", default=0.0), _c("order_date", "date", default=None),
        _c("promised_date", "date", required=True), _c("confirmed", default="N", help="Y when the vendor confirmed the line"),
        _c("closed", default="N", help="Y when the line is closed and any short quantity cancelled")]},
    "receipts": {"required": False, "help": "Receipt lines against POs.", "columns": [
        _c("po_id", required=True), _c("sku_id", required=True), _c("location_id", required=True),
        _c("qty", "number", required=True), _c("receipt_date", "date", required=True)]},
    "promotions": {"required": False, "help": "Planned promotions by SKU or brand.", "columns": [
        _c("promo_id", default=""), _c("sku_id", default=""), _c("brand_id", default=""),
        _c("start_week", required=True), _c("end_week", required=True), _c("expected_lift_pct", "number", required=True),
        _c("in_otb_plan", default="Y", help="N when the promotion was added after the OTB sales plan was set")]},
    "parameters": {"required": False, "help": "Stock targets by SKU, brand, category or all; the most specific level wins.",
                   "columns": [
        _c("level", required=True, help="sku, brand, category or all"), _c("key", default="", help="The SKU, brand or category id"),
        _c("target_wos", "number", default=None), _c("min_wos", "number", default=None), _c("max_wos", "number", default=None),
        _c("service_level", "number", default=None), _c("in_stock_goal", "number", default=None)]},
}

DEFAULT_PARAMS = {"target_wos": 6.0, "min_wos": 3.0, "max_wos": 12.0, "service_level": 0.95, "in_stock_goal": 0.95}


def empty_retail(sheet: str) -> pd.DataFrame:
    kinds = {"number": "float64", "date": "datetime64[ns]"}
    return pd.DataFrame({c.name: pd.Series(dtype=kinds.get(c.kind, "object")) for c in RETAIL_SCHEMA[sheet]["columns"]})


@dataclass
class RetailSettings:
    as_of_week: str | None = None        # the current week; default = the week after the last sales week
    horizon_weeks: int = 26
    moq_rule: str = "raise"              # raise: top up the riskiest lines to reach MOQ; hold: wait for the next cycle
    otb_months: int = 6
    otb_tolerance_pct: float = 5.0       # overspend below this share of OTB is not flagged
    baseline_weeks: int = 8
    sigma_weeks: int = 26
    aged_weeks: int = 12
    forecast_miss_accuracy: float = 0.70
    unconfirmed_days: int = 3
    launch_weeks: int = 12               # a launch counts as a "core launch" for OTB in its first 12 weeks
    launch_history_weeks: int = 6        # launches use the analog until they have 6 weeks of sales

    @classmethod
    def from_table(cls, df: pd.DataFrame | None) -> RetailSettings:
        s = cls()
        if df is None or df.empty:
            return s
        types = {f.name: f.type for f in fields(cls)}
        for _, r in df.iterrows():
            k = str(r.iloc[0]).strip()
            if k in types and pd.notna(r.iloc[1]):
                v = r.iloc[1]
                t = str(types[k])
                s.__dict__[k] = int(float(v)) if "int" in t else (str(v) if "str" in t else float(v))
        return s


@dataclass
class RetailData:
    brands: pd.DataFrame = field(default_factory=lambda: empty_retail("brands"))
    skus: pd.DataFrame = field(default_factory=lambda: empty_retail("skus"))
    locations: pd.DataFrame = field(default_factory=lambda: empty_retail("locations"))
    vendors: pd.DataFrame = field(default_factory=lambda: empty_retail("vendors"))
    sales_weekly: pd.DataFrame = field(default_factory=lambda: empty_retail("sales_weekly"))
    inventory_weekly: pd.DataFrame = field(default_factory=lambda: empty_retail("inventory_weekly"))
    open_pos: pd.DataFrame = field(default_factory=lambda: empty_retail("open_pos"))
    receipts: pd.DataFrame = field(default_factory=lambda: empty_retail("receipts"))
    promotions: pd.DataFrame = field(default_factory=lambda: empty_retail("promotions"))
    parameters: pd.DataFrame = field(default_factory=lambda: empty_retail("parameters"))
    settings: RetailSettings = field(default_factory=RetailSettings)

    def table(self, name: str) -> pd.DataFrame:
        return getattr(self, name)


# ---------- ISO weeks ----------
def week_label(d) -> str:
    """ISO week label of a date, or the label itself if already one ('2026-W48')."""
    if isinstance(d, str) and "-W" in d.upper():
        y, w = d.upper().split("-W")
        return f"{int(y):04d}-W{int(w):02d}"
    d = pd.Timestamp(d).date()
    y, w, _ = d.isocalendar()
    return f"{y:04d}-W{w:02d}"


def week_start(label: str) -> date:
    y, w = label.split("-W")
    return date.fromisocalendar(int(y), int(w), 1)


def add_weeks(label: str, n: int) -> str:
    return week_label(week_start(label) + timedelta(weeks=n))


def week_range(start: str, n: int) -> list[str]:
    return [add_weeks(start, i) for i in range(n)]


def week_month(label: str) -> str:
    """The month a week belongs to: the month of its Thursday."""
    return (week_start(label) + timedelta(days=3)).strftime("%Y-%m")


def week_of_year(label: str) -> int:
    return int(label.split("-W")[1])


def date_week(d) -> str | None:
    if d is None or (isinstance(d, float) and pd.isna(d)) or pd.isna(d):
        return None
    return week_label(pd.Timestamp(d))


def to_date(d) -> datetime | None:
    if d is None or pd.isna(d):
        return None
    return pd.Timestamp(d).to_pydatetime()
