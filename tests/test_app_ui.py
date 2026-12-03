"""The dashboard: every page of both modules renders, alerts open the page that fixes them, and the palette helper."""

import sys
from pathlib import Path

import pytest

APP = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP))

import ui  # noqa: E402


def test_tint_mixes_with_white():
    assert ui.tint("#000000", 0) == "#FFFFFF"
    assert ui.tint("#1F4E79", 1) == "#1F4E79"
    # the guide's 9 % heading tint and 20 % border tint for the navy group
    assert ui.tint("#1F4E79", .09) == "#EBEFF3"
    assert ui.tint("#1F4E79", .20) == "#D2DCE4"


def test_registry_is_consistent():
    keys = {p.key for p in ui.PAGES}
    assert len(keys) == len(ui.PAGES) and len({p.url for p in ui.PAGES}) == len(ui.PAGES)
    assert all(p.group in ui.GROUP for p in ui.PAGES if p.group)
    assert all(k in keys and all(x in keys for x in v) for k, v in ui.RELATED.items())
    for g in ui.GROUPS:   # every group has a page, 1 to 6 per group
        assert 1 <= len(ui.pages_in(g.key)) <= 6


def test_status_by():
    assert ui.status_by(96, lambda v: v >= 95, lambda v: v >= 85) == "Green"
    assert ui.status_by(85.1, lambda v: v >= 95, lambda v: v >= 85) == "Amber"
    assert ui.status_by(70, lambda v: v >= 95, lambda v: v >= 85) == "Red"
    assert ui.status_by(float("nan"), lambda v: True, lambda v: True) == "Not set up"


@pytest.fixture(scope="module")
def app():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(APP / "streamlit_app.py"), default_timeout=240)
    at.run()
    assert not at.exception
    return at


def _visit(at, page_key):
    at.session_state["_nav"] = {"page": page_key, "state": {}}   # the same route an alert button takes
    at.run()
    assert not at.exception, f"{page_key}: {at.exception}"
    return at


def test_long_range_home_keeps_the_plan_numbers(app):
    tiles = {m.label: m.value for m in app.metric}
    assert tiles["Critical alerts"] == "6"
    assert tiles["Peak load"] == "130%"
    assert tiles["OTIF"] == "85.1%"
    assert tiles["Data health"] == "80.6%"


def test_every_page_renders(app):
    for p in ui.PAGES:
        if p.group:
            _visit(app, p.key)
            assert app.title[0].value == p.title


def test_retail_home(app):
    _visit(app, "rr_home")
    assert app.title[0].value == "Retail replenishment"
    labels = [m.label for m in app.metric]
    assert labels[:2] == ["Net sales", "In-stock rate"]
    assert any(b.key.startswith("sfalert_") for b in app.button)


def test_alert_opens_the_page_that_fixes_it(app):
    _visit(app, "lr_home")
    btn = next(b for b in app.button if b.key.startswith("sfalert_Critical_lr_supply"))
    btn.click().run()
    assert not app.exception
    assert app.title[0].value == "Check capacity load"
    assert app.selectbox(key="lr_cap_wc").value == "FL1"
