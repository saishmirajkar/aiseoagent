"""Every problem points at its place on the page."""
from app.crawler.parser import parse_page, where_text
from app.crawler.urls import SiteScope
from app.modules.base import CheckResult, CheckSpec, FindingItem, Level, Status
from app.modules.locate import add_locations
from app.sitemodel.types import PageData, SiteFacts, SiteModel

HTML = """<html><body><header><nav><a href="/about">About</a></nav><img src="/logo.png"></header>
<main><h1>Shoe care</h1><p>Intro text for the page.</p><h2>Cleaning your shoes</h2>
<p>Use a <a href="/brush">shoe cleaning brush</a>. Lorem ipsum dolor sit amet consectetur.</p><img src="/brush.jpg" alt="">
</main><footer><h3>Help</h3><a href="/contact">here</a></footer></body></html>"""


def _site():
    p = PageData(url="https://s.com/care", final_url="https://s.com/care", status=200, is_html=True)
    parse_page(p, HTML, SiteScope("s.com"))
    s = SiteModel(facts=SiteFacts(input_url="https://s.com/", start_url="https://s.com/", origin="https://s.com",
                                  host="s.com"), pages={p.url: p})
    return s, p


def _r(cid, items, pop="pages"):
    return CheckResult(spec=CheckSpec(cid, cid, Level.MED, Level.LOW, "w", "f", population=pop),
                       status=Status.FAIL, items=items, affected=len(items), total=5)


def test_parser_records_region_section_position_and_snippet():
    _, p = _site()
    loc = {l.target: l.loc for l in p.links}
    assert loc["https://s.com/about"]["region"] == "main menu"
    b = loc["https://s.com/brush"]
    assert b["region"] == "main content" and b["section"] == "Cleaning your shoes"
    assert b["snippet"] == '<a href="/brush">shoe cleaning brush</a>'
    assert loc["https://s.com/contact"]["region"] == "site footer" and loc["https://s.com/contact"]["section"] == "Help"
    img = {i.src: i.loc for i in p.images}
    assert img["https://s.com/logo.png"]["region"] == "site header" and "(no alt attribute)" in img["https://s.com/logo.png"]["snippet"]
    assert where_text(p.sections, "Lorem ipsum dolor sit amet")["section"] == "Cleaning your shoes"


def test_findings_get_where_and_element():
    s, p = _site()
    broken = _r("tech.broken_internal_links", [FindingItem(p.url, {"broken_links": [{"link": "https://s.com/brush", "status": 404}]})])
    anchors = _r("links.generic_anchors", [FindingItem(p.url, {"anchor": "here", "target": "https://s.com/contact", "pages": 40},
                                                       also_on=[f"https://s.com/p{i}" for i in range(39)])], pop="links")
    img = _r("img.alt_missing", [FindingItem(p.url, {"src": "https://s.com/logo.png", "pages": 1})], pop="images")
    ph = _r("content.placeholder", [FindingItem(p.url, {"found_text": "brush . Lorem ipsum dolor sit amet consectetur."})])
    meta = _r("meta.description_missing", [FindingItem(p.url, {"meta_description": "(missing)"})])
    add_locations([broken, anchors, img, ph, meta], s)
    e = broken.items[0].evidence["broken_links"][0]
    assert e["where"].startswith('main content, under "Cleaning your shoes"') and e["element"].startswith("<a href=\"/brush\"")
    w = anchors.items[0].evidence["where"]
    assert w.startswith('site footer, under "Help"') and "on 40 pages (part of the site template" in w
    assert img.items[0].evidence["where"].startswith("site header")
    assert ph.items[0].evidence["where"] == 'main content, under "Cleaning your shoes" (section 2)'
    assert meta.items[0].evidence["where"] == "in the page's <head> (not visible on the page)"


def test_breadcrumb_needs_a_real_trail_not_a_body_class():
    from app.crawler.parser import has_breadcrumb_trail
    from selectolax.lexbor import LexborHTMLParser
    squarespace = LexborHTMLParser('<html><body class="tweak-product-item-nav-show-breadcrumb-and-pagination"><p>x</p></body></html>')
    trail = LexborHTMLParser('<body><nav aria-label="Breadcrumb"><a href="/">Home</a> › <a href="/shop">Shop</a> › Shoes</nav></body>')
    assert not has_breadcrumb_trail(squarespace) and has_breadcrumb_trail(trail)


def test_image_link_snippet_shows_the_image():
    p = PageData(url="https://s.com/", final_url="https://s.com/")
    parse_page(p, '<html><body><main><h2>VIEW MORE</h2><a href="/workshop"><img src="/w.jpg" alt=""></a></main></body></html>',
               SiteScope("s.com"))
    assert p.links[0].loc["snippet"] == '<a href="/workshop"><img src=".../w.jpg" alt=""></a>'


def test_run_on_digits_are_not_phone_numbers():
    from app.modules.m17_geo import _phone_key
    assert _phone_key("424-434-8446") == "4244348446" and _phone_key("+1 (424) 434-8446") == "4244348446"
    assert _phone_key("434-8446 3020") is None and _phone_key("34 8446 3020 9") is None
    assert _phone_key("10.5 11 11.5 12") is None  # ring sizes, not (105) 111-1512
    assert _phone_key("+33 1 23 45 67 89") is not None and _phone_key("1-800-555-1212") == "8005551212"
