"""One cause behind many items is reported as one fix."""
from app.modules.base import CheckResult, CheckSpec, FindingItem, Level, Status
from app.modules.rootcause import find_root_causes, title_suffix
from tests.unit.helpers import BASE, page, site


def _r(cid, items, total, pop="pages"):
    return CheckResult(spec=CheckSpec(cid, cid, Level.MED, Level.LOW, "w", "f", population=pop),
                       status=Status.WARNING, summary="s", items=items, affected=len(items), total=total)


def test_title_suffix_detected():
    titles = [f"Service {i} | GTLA Apparel Development — GTLA Apparel Development, Inc." for i in range(5)] + ["Home"]
    assert title_suffix(titles) == " — GTLA Apparel Development, Inc."


def test_platform_title_suffix_is_the_root_cause():
    suffix = " — GTLA Apparel Development, Inc."
    titles = [f"Pattern making {i} | GTLA Apparel Development{suffix}" for i in range(6)]
    s = site([page(f"/p{i}", title=t) for i, t in enumerate(titles)])
    r = _r("meta.title_too_long", [FindingItem(BASE + f"/p{i}", {"title": t, "chars": len(t)}) for i, t in enumerate(titles)], 6)
    find_root_causes([r], s)
    assert r.root_cause and "Inc.\" (33 characters)" in r.root_cause.replace("Inc.\"", "Inc.\"")
    assert "6 of these 6 titles would fit" in r.root_cause and "appears twice" in r.root_cause


def test_sitemap_host_mismatch_is_one_cause():
    s = site([page("/")])
    items = [FindingItem(f"https://lalaland-design.com/{p}", {"status": 301, "redirects_to": f"https://www.lalaland-design.com/{p}"})
             for p in ("", "footwear", "canvas", "contact", "canvas-faq")]
    r = _r("crawl.sitemap_bad_urls", items, 5, pop="urls")
    find_root_causes([r], s)
    assert "sitemap lists addresses on https://lalaland-design.com but the site lives on https://www.lalaland-design.com" in r.root_cause


def test_site_wide_template_issue():
    s = site([page(f"/p{i}") for i in range(10)])
    r = _r("tech.canonical_missing", [FindingItem(BASE + f"/p{i}", {"canonical": "(missing)"}) for i in range(10)], 10)
    find_root_causes([r], s)
    assert r.root_cause.startswith("site-wide: 10 of 10 pages")
    thin = _r("content.thin", [FindingItem(BASE + f"/p{i}", {}) for i in range(10)], 10)
    find_root_causes([thin], s)
    assert thin.root_cause is None  # content isn't controlled by the template


def test_template_menu_links_to_redirects():
    s = site([page(f"/p{i}") for i in range(6)])
    items = [FindingItem(BASE + f"/p{i}", {"links": [{"link": BASE + "/services-1", "redirects_to": BASE + "/services"}], "count": 1})
             for i in range(6)]
    r = _r("tech.links_to_redirects", items, 6)
    find_root_causes([r], s)
    assert "/services-1 → /services" in r.root_cause
