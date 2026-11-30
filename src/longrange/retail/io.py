"""Load Retail Replenishment data from one workbook or a set of CSVs, and write templates."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pandas as pd

from longrange.io.importer import ValidationIssue
from longrange.retail.models import RETAIL_SCHEMA, RetailData, RetailSettings, empty_retail, week_label


def _snake(s: str) -> str:
    return str(s).strip().lower().replace(" ", "_").replace("-", "_")


def _build(tables: dict[str, pd.DataFrame]) -> tuple[RetailData, list[ValidationIssue]]:
    issues: list[ValidationIssue] = []
    data = RetailData()
    found = {_snake(k): v for k, v in tables.items()}
    for name, spec in RETAIL_SCHEMA.items():
        df = found.get(name)
        if df is None:
            if spec["required"]:
                issues.append(ValidationIssue("error", name, "Missing table."))
            continue
        df = df.rename(columns={c: _snake(c) for c in df.columns})
        missing = [c.name for c in spec["columns"] if c.required and c.name not in df.columns]
        if missing:
            issues.append(ValidationIssue("error", name, f"Missing required column(s): {', '.join(missing)}."))
            continue
        for c in spec["columns"]:
            if c.name not in df.columns:
                df[c.name] = c.default
            elif c.kind == "number":
                bad = pd.to_numeric(df[c.name], errors="coerce").isna() & df[c.name].notna()
                if bad.any():
                    issues.append(ValidationIssue("warning", name, f"{c.name}: {int(bad.sum())} non-numeric value(s) treated as blank."))
                df[c.name] = pd.to_numeric(df[c.name], errors="coerce")
        for col in ("week", "start_week", "end_week"):
            if col in df.columns:
                df[col] = df[col].map(lambda v: week_label(v) if pd.notna(v) else v)
        setattr(data, name, df[[c.name for c in spec["columns"]]].copy())
    if "settings" in found:
        data.settings = RetailSettings.from_table(found["settings"])
    # cross checks
    if not data.skus.empty:
        known_b = set(data.brands["brand_id"])
        bad = sorted(set(data.skus["brand_id"]) - known_b)
        if bad:
            issues.append(ValidationIssue("error", "skus", f"Unknown brand_id: {', '.join(map(str, bad[:10]))}."))
        dup = data.skus["sku_id"][data.skus["sku_id"].duplicated()]
        if len(dup):
            issues.append(ValidationIssue("error", "skus", f"Duplicate sku_id: {', '.join(map(str, dup.unique()[:10]))}."))
        cp = pd.to_numeric(data.skus["case_pack"], errors="coerce")
        if (cp <= 0).any():
            issues.append(ValidationIssue("warning", "skus", "case_pack must be 1 or more; treated as 1."))
    if not data.brands.empty and not data.vendors.empty:
        bad = sorted(set(data.brands["vendor_id"]) - set(data.vendors["vendor_id"]))
        if bad:
            issues.append(ValidationIssue("error", "brands", f"Unknown vendor_id: {', '.join(map(str, bad[:10]))}."))
    if not data.locations.empty:
        t = data.locations["type"].astype(str).str.title().replace({"Dc": "DC"})
        if not (t == "DC").any():
            issues.append(ValidationIssue("warning", "locations", "No DC: vendor orders are planned on the sum of store demand without DC stock."))
    for name in ("sales_weekly", "inventory_weekly", "open_pos"):
        df = data.table(name)
        if len(df) and not data.skus.empty:
            unk = set(df["sku_id"]) - set(data.skus["sku_id"])
            if unk:
                issues.append(ValidationIssue("warning", name, f"{len(unk)} unknown sku_id ignored, e.g. {sorted(unk)[0]}."))
    return data, issues


def load_retail_files(files: dict[str, bytes]) -> tuple[RetailData, list[ValidationIssue]]:
    """One .xlsx workbook (a sheet per table) or CSVs named by table, or a .zip of CSVs."""
    xlsx = [n for n in files if n.lower().endswith((".xlsx", ".xlsm"))]
    if xlsx:
        sheets = pd.read_excel(io.BytesIO(files[xlsx[0]]), sheet_name=None, engine="openpyxl")
        return _build({k: v for k, v in sheets.items() if _snake(k) not in ("readme", "instructions")})
    tables = {}
    for n, b in files.items():
        if n.lower().endswith(".zip"):
            with zipfile.ZipFile(io.BytesIO(b)) as z:
                for zn in z.namelist():
                    if zn.lower().endswith(".csv"):
                        tables[Path(zn).stem] = pd.read_csv(z.open(zn))
        elif n.lower().endswith(".csv"):
            tables[Path(n).stem] = pd.read_csv(io.BytesIO(b))
    return _build(tables)


def retail_template_bytes() -> bytes:
    """A blank workbook with one sheet per table and a README sheet."""
    buf = io.BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        rows = [[name, spec["help"], c.name, "yes" if c.required else "", c.help] for name, spec in RETAIL_SCHEMA.items()
                for c in spec["columns"]]
        pd.DataFrame(rows, columns=["table", "about", "column", "required", "meaning"]).to_excel(xw, sheet_name="README", index=False)
        for name in RETAIL_SCHEMA:
            empty_retail(name).to_excel(xw, sheet_name=name, index=False)
        pd.DataFrame({"key": ["as_of_week", "horizon_weeks", "moq_rule"], "value": ["", 26, "raise"]}).to_excel(xw, sheet_name="settings", index=False)
    return buf.getvalue()


def retail_csv_zip(data: RetailData) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in RETAIL_SCHEMA:
            z.writestr(f"{name}.csv", data.table(name).to_csv(index=False))
        z.writestr("settings.csv", pd.DataFrame({"key": ["as_of_week"], "value": [data.settings.as_of_week or ""]}).to_csv(index=False))
    return buf.getvalue()


def orders_workbook(r) -> bytes:
    """Suggested vendor orders and store transfers, with planner overrides, for review and upload to the ERP."""
    buf = io.BytesIO()
    names = dict(zip(r.skus["sku_id"], r.skus["sku_name"], strict=True))
    o = r.orders.copy()
    o["sku_name"] = o["sku_id"].map(names)
    cols = ["line_id", "vendor_id", "brand_id", "sku_id", "sku_name", "reason", "raw_qty", "case_pack", "suggested_qty",
            "moq_status", "override_qty", "override_reason", "final_qty", "unit_cost", "cost", "arrival_week",
            "proj_wos_after", "otb_flag", "risk_rank"]
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        o[cols].to_excel(xw, sheet_name="Vendor orders", index=False)
        r.vendor_summary.to_excel(xw, sheet_name="By vendor", index=False)
        t = r.transfers.copy()
        t["sku_name"] = t["sku_id"].map(names)
        t.to_excel(xw, sheet_name="Store transfers", index=False)
        r.otb.to_excel(xw, sheet_name="OTB", index=False)
        r.exceptions.to_excel(xw, sheet_name="Exceptions", index=False)
    return buf.getvalue()
