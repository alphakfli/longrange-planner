"""LongRange Planner dashboard.  Run:  streamlit run app/streamlit_app.py

This file is the entry point: it registers every page, draws the sidebar (navigation only), lets the module draw
its top bar (data, filters, scenario) and computes the plan, then runs the current page between its header and
its Related links. Pages live in lr_pages.py (long-range plan) and retail_page.py (retail replenishment).
"""

from __future__ import annotations

import sys
from pathlib import Path

# Let the app find the package without installing it (Streamlit Community Cloud runs this file directly).
_HERE = Path(__file__).resolve().parent
_SRC = _HERE.parent / "src"
for _p in (_SRC, _HERE):
    if _p.is_dir() and str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import streamlit as st

import lr_pages
import retail_page
import ui

st.set_page_config(page_title="LongRange Planner", page_icon="📈", layout="wide")
ui.keep_state()

FUNCS = {**lr_pages.PAGES, **retail_page.PAGES}
ui.st_pages.clear()
for p in ui.PAGES:
    ui.st_pages[p.key] = st.Page(FUNCS[p.key], title=p.title if p.group else f"{ui.MODULES[p.module][0]}: Home",
                                 icon=p.icon, url_path=p.url, default=p.key == "lr_home")
current = st.navigation(list(ui.st_pages.values()), position="hidden")   # we draw our own sidebar
CUR = next(k for k, v in ui.st_pages.items() if v is current or v.url_path == current.url_path)
ui.apply_pending(CUR)

ui.inject_css()
ui.sidebar(CUR)
module = ui.PAGE[CUR].module
context = lr_pages.setup() if module == "lr" else retail_page.setup()
ui.page_header(CUR, context)
current.run()
ui.related(CUR)
