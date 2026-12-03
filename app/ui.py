"""Navigation, theme and shared UI pieces for the LongRange Planner dashboard.

One registry (GROUPS, PAGES, RELATED) drives the sidebar, the page header and the Related links, so a new page
shows up everywhere at once. Styling hooks are keyed containers: st.container(key="x") adds the CSS class
st-key-x, and the CSS below targets those classes.
"""

from __future__ import annotations

from dataclasses import dataclass

import streamlit as st

# ---------- palette ----------
NAVY, PRIMARY, INK, INK2 = "#1F3A5F", "#1B3B5A", "#16212B", "#5B6770"
BG, PANEL, GRID = "#F7F9FA", "#FFFFFF", "#E3E8EC"
GREEN, AMBER, RED, INFO, NOTSET = "#1E8449", "#C9861A", "#C53030", "#2B6CB0", "#A0AEC0"
STATUS = {  # status: (strong, light background)
    "Green": (GREEN, "#E6F4EA"), "Amber": (AMBER, "#FDF3E3"), "Red": (RED, "#FDECEC"),
    "Info": (INFO, "#EEF2F6"), "Neutral": ("#4F6475", "#EFF1F3"), "Not set up": (NOTSET, "#F1F4F8"),
}
# informational deltas ("target 95%") show without an arrow where Streamlit supports it
NOARROW = {"delta_arrow": "off"} if "delta_arrow" in __import__("inspect").signature(st.metric).parameters else {}
SEV_ICON = {"Critical": "🔴", "Warning": "🟠", "Info": "🔵"}
SEV_STATUS = {"Critical": "Red", "Warning": "Amber", "Info": "Info"}
# series colours: muted business colours (status colours are kept for meaning)
SERIES = ["#1F4E79", "#6F93B8", "#2D6A73", "#7FB0B5", "#5E5A7A", "#A9A5C2", "#7A6648", "#C2B49A"]


def tint(color: str, alpha: float) -> str:
    """The colour mixed with white: alpha 0.09 = 9 % colour, 91 % white."""
    h = color.lstrip("#")
    rgb = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    return "#" + "".join(f"{round(255 - (255 - c) * alpha):02X}" for c in rgb)


# ---------- registry ----------
@dataclass(frozen=True)
class Group:
    key: str
    module: str          # "lr" (long-range plan) or "rr" (retail replenishment)
    title: str
    question: str
    icon: str
    color: str


@dataclass(frozen=True)
class PageDef:
    key: str
    title: str
    group: str           # group key, or "" for a module home page
    icon: str
    url: str
    module: str


GROUPS = [
    Group("lr_demand", "lr", "1 Demand", "Is the forecast right, and what has changed?", "📈", "#1F4E79"),
    Group("lr_supply", "lr", "2 Supply plan", "Is the plan feasible against capacity and materials?", "🏭", "#3E5C7E"),
    Group("lr_inventory", "lr", "3 Inventory", "Are we holding the right stock?", "📦", "#2D6A73"),
    Group("lr_orders", "lr", "4 Customer orders", "Can we keep our promises to customers?", "🚚", "#4F6475"),
    Group("lr_review", "lr", "5 S&OP review", "What do we decide this month, and how did last month go?", "🤝", "#3B6B5C"),
    Group("lr_data", "lr", "Settings & Data", "Is the data good enough to plan with?", "⚙️", "#4A5568"),
    Group("rr_sales", "rr", "1 Sales & forecast", "Are we selling to plan, and is the forecast right?", "📈", "#1F4E79"),
    Group("rr_replen", "rr", "2 Replenish", "What do we order this week, and is it arriving?", "🚚", "#3E5C7E"),
    Group("rr_otb", "rr", "3 Open to buy", "How much can each brand still spend?", "💰", "#2D6A73"),
    Group("rr_stock", "rr", "4 Stock health", "Where is stock missing, too high or too old?", "🩺", "#4F6475"),
    Group("rr_data", "rr", "Settings & Data", "Is the retail data complete?", "⚙️", "#4A5568"),
]
GROUP = {g.key: g for g in GROUPS}
MODULE_SHORT = {"lr": "Long-range", "rr": "Retail"}
MODULE_ICON = {"lr": "🏭", "rr": "🛍️"}
MODULES = {"lr": ("Long-range plan", "lr_home"), "rr": ("Retail replenishment", "rr_home")}


def _p(key, title, group, icon, url):
    return PageDef(key, title, group, icon, url, key[:2])


PAGES = [
    _p("lr_home", "Home", "", "🏠", "home"),
    _p("lr_fc", "Review the forecast", "lr_demand", "📈", "forecast"),
    _p("lr_acc", "Check accuracy and bias", "lr_demand", "🎯", "accuracy"),
    _p("lr_alerts", "Work the alerts", "lr_supply", "🚨", "alerts"),
    _p("lr_mps", "Review MPS / MRP", "lr_supply", "🧮", "mps-mrp"),
    _p("lr_cap", "Check capacity load", "lr_supply", "⚙️", "capacity"),
    _p("lr_inv", "Check stock coverage", "lr_inventory", "📦", "inventory"),
    _p("lr_seg", "Set service levels", "lr_inventory", "🧩", "service-levels"),
    _p("lr_promise", "Promise orders", "lr_orders", "🤝", "orders"),
    _p("lr_otif", "Track delivery (OTIF)", "lr_orders", "🚚", "otif"),
    _p("lr_review", "Prepare the supply review", "lr_review", "🗒️", "supply-review"),
    _p("lr_attain", "Track plan attainment", "lr_review", "✅", "attainment"),
    _p("lr_health", "Fix planning data", "lr_data", "🩺", "data-health"),
    _p("lr_check", "Check the input data", "lr_data", "🔎", "data-check"),
    _p("lr_export", "Export reports", "lr_data", "⬇️", "export"),
    _p("rr_home", "Home", "", "🏠", "retail"),
    _p("rr_dash", "Check brand performance", "rr_sales", "📊", "retail-brands"),
    _p("rr_fc", "Review the forecast", "rr_sales", "📈", "retail-forecast"),
    _p("rr_orders", "Approve suggested orders", "rr_replen", "🛒", "retail-orders"),
    _p("rr_po", "Chase open orders and vendors", "rr_replen", "🚚", "retail-open-orders"),
    _p("rr_otb", "Manage open to buy", "rr_otb", "💰", "retail-otb"),
    _p("rr_exc", "Work the exception list", "rr_stock", "🩺", "retail-exceptions"),
    _p("rr_data", "Check the data", "rr_data", "🔎", "retail-data"),
]
PAGE = {p.key: p for p in PAGES}
RELATED = {
    "lr_fc": ["lr_acc", "lr_mps", "lr_review"],
    "lr_acc": ["lr_fc", "lr_inv"],
    "lr_alerts": ["lr_cap", "lr_mps", "lr_review"],
    "lr_mps": ["lr_cap", "lr_inv", "lr_promise"],
    "lr_cap": ["lr_mps", "lr_alerts", "lr_review"],
    "lr_inv": ["lr_seg", "lr_mps"],
    "lr_seg": ["lr_inv", "lr_acc"],
    "lr_promise": ["lr_mps", "lr_otif"],
    "lr_otif": ["lr_promise", "lr_review"],
    "lr_review": ["lr_alerts", "lr_attain", "lr_export"],
    "lr_attain": ["lr_cap", "lr_review"],
    "lr_health": ["lr_check", "lr_review"],
    "lr_check": ["lr_health", "lr_fc"],
    "lr_export": ["lr_review", "lr_health"],
    "rr_dash": ["rr_fc", "rr_exc", "rr_otb"],
    "rr_fc": ["rr_dash", "rr_orders"],
    "rr_orders": ["rr_otb", "rr_po", "rr_exc"],
    "rr_po": ["rr_orders", "rr_exc"],
    "rr_otb": ["rr_orders", "rr_dash"],
    "rr_exc": ["rr_orders", "rr_po", "rr_fc"],
    "rr_data": ["rr_dash"],
}
# global filters that must survive page and module changes (Streamlit drops widget state when a widget is not drawn)
KEEP_PREFIXES = ("g_lr_", "g_rr_")

# st.Page objects, filled in by streamlit_app.py
st_pages: dict = {}


def pages_in(group: str) -> list[PageDef]:
    return [p for p in PAGES if p.group == group]


def groups_of(module: str, with_data=True) -> list[Group]:
    return [g for g in GROUPS if g.module == module and (with_data or not g.key.endswith("_data"))]


# ---------- state ----------
def keep_state():
    ss = st.session_state
    for k in list(ss.keys()):
        if isinstance(k, str) and k.startswith(KEEP_PREFIXES):
            ss[k] = ss[k]


def go(page_key: str, **state):
    """Button callback: open page_key with the given widget values preset."""
    st.session_state["_nav"] = {"page": page_key, "state": state}


def apply_pending(current_key: str):
    """Call at the top of a run, before any widget: switch to the requested page, then write its preset state."""
    ss = st.session_state
    req = ss.get("_nav")
    if not req:
        return
    if req["page"] != current_key:
        st.switch_page(st_pages[req["page"]])
    del ss["_nav"]
    for k, v in req["state"].items():
        ss[k] = v


def choice(widget, label, options, key, default=None, **kw):
    """A selectbox/radio/select_slider keyed for presets: uses the preset when it is a valid option."""
    ss = st.session_state
    if key in ss and ss[key] not in list(options):
        del ss[key]
    if key not in ss and default is not None and default in list(options):
        ss[key] = default
    return widget(label, options, key=key, **kw)


# ---------- CSS ----------
_BASE_CSS = f"""
.stMainBlockContainer{{padding-top:3.4rem;padding-bottom:2rem}}
.stMainBlockContainer h1{{font-size:1.7rem;padding:.1rem 0 0;color:{INK}}}
.stMainBlockContainer h3{{font-size:1.05rem;font-weight:700;color:{NAVY};padding-top:.8rem}}
div[data-testid="stMetricValue"]{{font-size:1.55rem}}
/* top bar */
.st-key-topbar{{background:{NAVY};border-radius:8px;padding:.5rem .9rem .65rem;gap:.3rem}}
.st-key-topbar .tb-label{{font-size:.72rem;text-transform:uppercase;font-weight:700;letter-spacing:.04em;color:#C9D6E5;
  margin:0 0 2px 1px;white-space:nowrap}}
.st-key-topbar .tb-brand{{color:#fff;font-weight:700;font-size:1.05rem;line-height:1.2;padding-bottom:.55rem}}
.st-key-topbar .tb-sub{{color:#C9D6E5;font-size:.76rem}}
.st-key-topbar [data-baseweb="select"]>div{{background:#fff}}
.st-key-topbar [data-testid="stPopover"] button{{background:#fff;color:{NAVY};border:1px solid #fff;font-weight:600;width:100%}}
.st-key-topbar [data-testid="stPopover"] button:hover{{background:#E4E9F0}}
/* page header */
.chip-row{{margin:.5rem 0 .3rem;line-height:1.7;display:block}}
.chip{{display:inline-block;border-radius:999px;padding:.12rem .65rem;color:#fff;font-weight:700;font-size:.76rem}}
.hdr-q{{color:{INK2};font-size:.85rem;margin-left:.45rem}}
.ctx{{color:{INK2};font-size:.85rem;margin-top:-.4rem}}
.badge{{float:right;border-radius:999px;padding:.08rem .55rem;color:#fff;font-weight:700;font-size:.72rem}}
.sec{{font-size:1.05rem;font-weight:700;color:{NAVY};margin:.4rem 0 .3rem}}
.muted{{color:{INK2};font-size:.82rem}}
/* clickable things: fill, border, darker hover */
.stMainBlockContainer [data-testid="stPageLink-NavLink"]{{background:#F4F6F9;border:1px solid #AAB7C6;border-radius:6px;
  padding:.25rem .7rem}}
.stMainBlockContainer [data-testid="stPageLink-NavLink"]:hover{{background:#E4E9F0;border-color:{NAVY}}}
.stMainBlockContainer [data-testid="stPageLink-NavLink"] p{{font-weight:700;color:{NAVY}}}
.stMainBlockContainer button[data-testid="stBaseButton-secondary"],
.stMainBlockContainer [data-testid="stDownloadButton"] button[kind="secondary"]{{background:#EEF2F7;border:1px solid #9FB3CB;font-weight:600}}
.stMainBlockContainer button[data-testid="stBaseButton-secondary"]:hover,
.stMainBlockContainer [data-testid="stDownloadButton"] button[kind="secondary"]:hover{{background:#DCE6F2;border-color:{NAVY};color:{NAVY}}}
.stMainBlockContainer button[data-baseweb="tab"]{{background:#EEF2F7;border-radius:6px 6px 0 0;padding:.3rem .8rem;margin-right:4px}}
.stMainBlockContainer button[data-baseweb="tab"][aria-selected="true"]{{background:{NAVY}}}
.stMainBlockContainer button[data-baseweb="tab"][aria-selected="true"] p{{color:#fff;font-weight:700}}
.stMainBlockContainer [data-baseweb="tab-highlight"]{{display:none}}
.stMainBlockContainer [data-testid="stExpander"] summary{{background:#F1F4F8;border-radius:6px}}
.stMainBlockContainer [data-testid="stExpander"] summary:hover{{background:#E2E8F0}}
/* glance tiles */
[class*="st-key-glance_"]{{border-radius:8px;padding:.55rem .85rem .45rem}}
[class*="st-key-glance_"] [data-testid="stMetric"]{{background:transparent}}
[class*="st-key-glance_"] [data-testid="stMetricLabel"] p{{font-weight:600;color:{INK2}}}
/* home cards */
[class*="st-key-card_"]{{background:{PANEL};border:1px solid {GRID};border-top-width:5px;border-radius:8px;padding:.7rem .85rem .8rem;
  gap:.45rem}}
.card-title{{font-size:.95rem;font-weight:700}}
.card-q{{color:{INK2};font-size:.78rem;line-height:1.3;margin-top:.1rem}}
.card-kpi{{font-size:1.45rem;font-weight:700;line-height:1.2;margin-top:.35rem}}
.card-lbl{{color:{INK2};font-size:.78rem}}
.card-trend{{font-size:.78rem;color:{INK2}}}
.card-cap{{color:{INK2};font-size:.76rem;margin-bottom:-.6rem}}
.ok{{color:{GREEN};font-size:.85rem;font-weight:600}}
/* alert buttons */
[class*="st-key-sfalert_"] button{{justify-content:flex-start;text-align:left;border:none;border-radius:4px;min-height:2rem;
  padding:.25rem .6rem;width:100%}}
[class*="st-key-sfalert_"] button div{{justify-content:flex-start}}
[class*="st-key-sfalert_"] button p{{text-align:left;font-size:.82rem;color:{INK}}}
/* guide panel */
.st-key-guide{{border:1px solid #9FB3CB;border-radius:8px;background:#fff;padding:.8rem 1rem}}
/* sidebar: navigation only */
section[data-testid="stSidebar"] [data-testid="stPageLink-NavLink"]{{background:#fff;border-radius:6px;padding:.15rem .6rem;margin:1px 0}}
section[data-testid="stSidebar"] [data-testid="stExpander"] details{{border:none;background:transparent}}
section[data-testid="stSidebar"] [data-testid="stExpander"] summary{{border-radius:4px;font-weight:700}}
section[data-testid="stSidebar"] [data-testid="stExpanderDetails"]{{padding:.2rem 0 .3rem .5rem}}
section[data-testid="stSidebar"] .st-key-nav_home [data-testid="stPageLink-NavLink"]{{background:{NAVY}}}
section[data-testid="stSidebar"] .st-key-nav_home [data-testid="stPageLink-NavLink"] p{{color:#fff;font-weight:700}}
section[data-testid="stSidebar"] [class*="st-key-mod_"] [data-testid="stPageLink-NavLink"]{{border:1px solid #AAB7C6;justify-content:center;
  padding:.15rem .3rem}}
section[data-testid="stSidebar"] [class*="st-key-mod_"] p{{font-size:.84rem;white-space:nowrap}}
section[data-testid="stSidebar"] [class*="st-key-mod_"][class*="_cur"] [data-testid="stPageLink-NavLink"]{{background:{PRIMARY};border-color:{PRIMARY}}}
section[data-testid="stSidebar"] [class*="st-key-mod_"][class*="_cur"] p{{color:#fff;font-weight:700}}
.sb-brand{{font-weight:800;color:{NAVY};font-size:1.1rem;margin:-.6rem 0 .1rem}}
.sb-sub{{color:{INK2};font-size:.78rem;margin-bottom:.3rem}}
"""


def _group_css(g: Group) -> str:
    t9, t12, t18, t20 = tint(g.color, .09), tint(g.color, .12), tint(g.color, .18), tint(g.color, .20)
    sb = 'section[data-testid="stSidebar"]'
    pg = f'{sb} [class*="st-key-pg_{g.key}_"]'
    return f"""
{sb} .st-key-nav_{g.key} summary{{background:{t9};border-left:4px solid {g.color}}}
{sb} .st-key-nav_{g.key} summary:hover{{background:{t18}}}
{sb} .st-key-nav_{g.key} summary p, {sb} .st-key-nav_{g.key} summary span{{color:{g.color};font-weight:700}}
{pg} [data-testid="stPageLink-NavLink"]{{border:1px solid {t20}}}
{pg} [data-testid="stPageLink-NavLink"]:hover{{background:{t12};border-color:{g.color}}}
{pg}[class*="_cur"] [data-testid="stPageLink-NavLink"]{{background:{g.color};border-color:{g.color}}}
{pg}[class*="_cur"] p{{color:#fff;font-weight:700}}
.st-key-card_{g.key}{{border-top-color:{g.color} !important}}
"""


def _status_css() -> str:
    out = []
    for name, (strong, light) in STATUS.items():
        k = name.replace(" ", "")
        out.append(f'[class*="st-key-glance_{k}"]{{background:{light};border-left:6px solid {strong}}}')
    for sev, name in SEV_STATUS.items():
        strong, light = STATUS[name]
        out.append(f'[class*="st-key-sfalert_{sev}"] button{{background:{light};border-left:4px solid {strong}}}')
        out.append(f'[class*="st-key-sfalert_{sev}"] button:hover{{background:{tint(strong, .2)};border-left-color:{strong}}}')
    return "\n".join(out)


CSS = "<style>" + _BASE_CSS + "".join(_group_css(g) for g in GROUPS) + _status_css() + "</style>"


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


# ---------- layout pieces ----------
def sidebar(current: str):
    page = PAGE[current]
    mod = page.module
    cur_group = page.group
    with st.sidebar:
        st.markdown('<div class="sb-brand">LongRange Planner</div><div class="sb-sub">Open-source planning, fictional sample data</div>',
                    unsafe_allow_html=True)
        cols = st.columns(2)
        for col, (m, (_title, home)) in zip(cols, MODULES.items(), strict=True):
            with col, st.container(key=f"mod_{m}" + ("_cur" if m == mod else "")):
                st.page_link(st_pages[home], label=MODULE_SHORT[m], icon=MODULE_ICON[m])
        with st.container(key="nav_home"):
            st.page_link(st_pages[MODULES[mod][1]], label="Home", icon="🏠")
        for g in groups_of(mod):
            with st.container(key=f"nav_{g.key}"), st.expander(g.title, expanded=g.key == cur_group, icon=g.icon):
                st.caption(g.question)
                for p in pages_in(g.key):
                    with st.container(key=f"pg_{g.key}_{p.key}" + ("_cur" if p.key == current else "")):
                        st.page_link(st_pages[p.key], label=p.title, icon=p.icon)


def topbar_label(text: str):
    st.markdown(f'<div class="tb-label">{text}</div>', unsafe_allow_html=True)


def page_header(current: str, context: str):
    p = PAGE[current]
    if p.group:
        g = GROUP[p.group]
        st.markdown(f'<span class="chip" style="background:{g.color}">{g.title}</span>'
                    f'<span class="hdr-q">{g.question}</span>', unsafe_allow_html=True)
        st.title(p.title)
    else:
        st.title(MODULES[p.module][0])
    st.markdown(f'<div class="ctx">{context}</div>', unsafe_allow_html=True)


def related(current: str):
    keys = RELATED.get(current, [])
    if not keys:
        return
    st.markdown('<div class="sec" style="margin-top:1.4rem">Related</div>', unsafe_allow_html=True)
    cols = st.columns(4)
    for c, k in zip(cols, keys, strict=False):
        c.page_link(st_pages[k], label=PAGE[k].title, icon=PAGE[k].icon)


def glance(tiles: list[tuple[str, str, str, str | None, str | None]]):
    """tiles: (label, value, status, help, delta). status is a key of STATUS."""
    cols = st.columns(len(tiles))
    for i, (col, (lab, val, status, hlp, delta)) in enumerate(zip(cols, tiles, strict=True)):
        with col, st.container(key=f"glance_{status.replace(' ', '')}_{i}"):
            st.metric(lab, val, delta, help=hlp, delta_color="off", **NOARROW)


def badge(status: str) -> str:
    strong = STATUS[status][0]
    return f'<span class="badge" style="background:{strong}">{status}</span>'


def card_head(g: Group, status: str, kpi: str, kpi_label: str, trend: str = "", kpi_status: str | None = None):
    """kpi_status colours the KPI when it differs from the card's overall status (e.g. a red alert on a green KPI)."""
    kc = {"Amber": AMBER, "Red": RED}.get(kpi_status or status, INK)
    st.markdown(f'{badge(status)}<div class="card-title" style="color:{g.color}">{g.title}</div>'
                f'<div class="card-q">{g.question}</div>'
                f'<div class="card-kpi" style="color:{kc}">{kpi}</div><div class="card-lbl">{kpi_label}</div>'
                + (f'<div class="card-trend">{trend}</div>' if trend else ""), unsafe_allow_html=True)


def card_chart(fig, caption: str, height=120, all_y_labels=False):
    st.markdown(f'<div class="card-cap">{caption}</div>', unsafe_allow_html=True)
    fig.update_layout(height=height, margin=dict(l=4, r=6, t=6, b=4), plot_bgcolor="white", paper_bgcolor="white",
                      showlegend=False, font=dict(size=10), bargap=.25)
    fig.update_xaxes(showgrid=False, tickangle=0, nticks=4)
    fig.update_yaxes(gridcolor=GRID, **({} if all_y_labels else {"nticks": 3}))
    st.plotly_chart(fig, width="stretch", config={"staticPlot": True, "displayModeBar": False})


def alert_button(text: str, severity: str, uid: str, page: str, **state):
    st.button(text, key=f"sfalert_{severity}_{uid}", on_click=go, args=(page,), kwargs=state, width="stretch")


def alert_list(alerts: list[dict], uid: str, limit=3):
    """alerts: dicts with text, severity, page, state; worst first."""
    if not alerts:
        st.markdown('<div class="ok">✓ Nothing open</div>', unsafe_allow_html=True)
    for i, a in enumerate(alerts[:limit]):
        alert_button(f"{SEV_ICON[a['severity']]} {a['text']}", a["severity"], f"{uid}_{i}", a["page"], **a.get("state", {}))


def open_link(g: Group):
    first = pages_in(g.key)[0]
    st.page_link(st_pages[first.key], label=f"Open {g.title.split(' ', 1)[-1]}", icon="➡️")


def open_link_page(page_key: str, text: str):
    st.page_link(st_pages[page_key], label=text, icon="➡️")


def guide_panel(module: str, intro: str):
    ss = st.session_state
    flag = f"guide_seen_{module}"
    if ss.get(flag):
        return
    with st.container(key="guide"):
        st.markdown(f"**How this app is organised.** {intro}")
        rows = "".join(f'<li><span class="chip" style="background:{g.color}">{g.title}</span> '
                       f'<span class="muted">{g.question}</span></li>' for g in groups_of(module))
        st.markdown(f'<ul style="list-style:none;padding-left:0;margin:0">{rows}</ul>', unsafe_allow_html=True)
        st.caption("Change the data, filters and scenario in the bar at the top: they apply to every page. "
                   "Click an alert to open the page that fixes it.")
        st.button("Got it", key=f"guide_ok_{module}", on_click=lambda: ss.__setitem__(flag, True))


def guide_reopen(module: str):
    ss = st.session_state
    if ss.get(f"guide_seen_{module}"):
        with st.expander("How this app is organised"):
            st.button("Show the guide again", key=f"guide_again_{module}",
                      on_click=lambda: ss.__setitem__(f"guide_seen_{module}", False))


def fig_layout(fig, height=340, **kw):
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=30, b=10), plot_bgcolor="white", colorway=SERIES,
                      legend=dict(orientation="h", y=1.1, x=0), font=dict(size=12), **kw)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor=GRID)
    return fig


def status_by(value, green_if, amber_if) -> str:
    """Green when green_if(value), Amber when amber_if(value), else Red; 'Not set up' when value is missing."""
    if value is None or value != value:
        return "Not set up"
    return "Green" if green_if(value) else ("Amber" if amber_if(value) else "Red")
