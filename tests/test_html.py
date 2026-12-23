"""Phase 3: the self-contained HTML impact map."""

from __future__ import annotations

import base64
import hashlib
import re

from arch_impact.render import render

ROUTES = (
    "from fastapi import APIRouter\n"
    "from app.billing import price_order, apply_coupon\n\n"
    "router = APIRouter()\n\n\n"
    '@router.post("/orders")\n'
    "def create_order(items: list):\n"
    "    return apply_coupon(price_order(items))\n\n\n"
    '@router.get("/x/<script>alert(1)</script>")\n'
    "def evil():\n"
    "    return price_order([])\n"
)
BEFORE = {
    "app/billing.py": "def apply_coupon(total):\n    return total\n\n\ndef price_order(items):\n    return sum(items)\n",
    "app/routes.py": ROUTES,
    "web/checkout.py": "from app.billing import price_order\n\n\ndef checkout(cart):\n    return price_order(cart)\n",
}
AFTER = {
    **BEFORE,
    "app/billing.py": "def apply_promo(total):\n    return total\n\n\ndef price_order(items, currency):\n    return sum(items)\n",
}


def page(run, before=BEFORE, after=AFTER) -> str:
    return render(run(before, after), "html")


def test_map_runs_from_change_to_endpoints(run):
    html = page(run)
    for name in ("price_order", "checkout", "create_order", "POST /orders"):
        assert re.search(rf'<a class="st [^"]*"[^>]*aria-label="{re.escape(name)},', html), name
    assert "Changed</text>" in html and "Endpoints</text>" in html
    assert re.search(r"<h1[^>]*>\d+ things will break</h1>", html)


def test_every_station_has_a_panel_and_every_link_lands(run):
    html = page(run)
    stations = set(re.findall(r'id="st-(n\d+)"', html))
    details = set(re.findall(r'id="d-(n\d+)"', html))
    assert stations and stations == details
    assert set(re.findall(r'href="#d-(n\d+)"', html)) <= details
    # a breaking card points at the station that breaks, whose panel shows the path from the change
    card = re.search(r'<a class="card sev-breaking"[^>]*href="#d-(n\d+)"', html).group(1)
    panel = html[html.index(f'id="d-{card}"') :].split("</section>", 1)[0]
    assert "Why it is on the map" in panel and "Findings" in panel


def test_code_derived_text_is_escaped_and_csp_matches(run):
    html = page(run)
    assert "<script>alert(1)" not in html and "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert html.count("<script>") == 1
    csp = re.search(r'Content-Security-Policy" content="([^"]+)"', html).group(1)
    assert "default-src 'none'" in csp
    style = re.search(r"<style>(.*)</style>", html, re.S).group(1)
    script = re.search(r"<script>(.*)</script>", html, re.S).group(1)
    for text in (style, script):
        digest = base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in csp
    assert ' style="' not in html  # inline style attributes would be blocked by the policy


def test_filters_and_tabs_work_without_script(run):
    html = page(run)
    for control in ('id="f-sev-breaking"', 'id="f-conf-exact"', 'name="tab"', 'id="theme-light"'):
        assert control in html
    assert ':root:has(#f-sev-breaking:not(:checked)) [data-sev="breaking"]' in html
    assert ".detail:target{display:block" in html  # the panel opens with no script at all


def test_quiet_change_shows_an_empty_map(run):
    before = {"app/util.py": "def add(a, b):\n    return a + b\n"}
    html = page(run, before, {"app/util.py": "def add(a, b):\n    return a + b + 0\n"})
    assert "Nothing breaks</h1>" in html and 'class="empty"' in html and 'class="st ' not in html
