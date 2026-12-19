from app.modules.registry import all_modules
from app.reports.plain import AGENTS, NOUNS, P, agent_summaries, grade, plain_fields, plain_reason


def test_every_module_and_check_has_plain_wording():
    for m in all_modules():
        assert m.key in AGENTS, m.key
        for c in m.checks:
            assert c.id in P, c.id
            if c.population in NOUNS and c.id in P:
                bad = P[c.id]["bad"]
                assert bad and bad[0].islower() and not bad.endswith("."), c.id  # reads as "We found 3 pages <bad>"


def _f(**kw):
    d = {"module": "meta_tags", "check_id": "meta.title_duplicate", "status": "FAIL", "title": "Duplicate titles",
         "affected": 1, "total": 98, "reason": None, "summary": None, "why": "", "fix": "", "priority": 2}
    d.update(kw)
    return d


def test_plain_fields_sentences():
    one = plain_fields(_f(), "pages")
    assert one["agent"] == "Search Listing Agent" and one["plain_status"] == "Needs fixing"
    assert one["plain_found"] == "We found 1 page sharing the same Google headline with other pages (out of 98 checked)."
    assert plain_fields(_f(affected=30), "pages")["plain_found"].startswith("We found 30 pages ")
    assert plain_fields(_f(status="PASS"), "pages")["plain_found"] == "No problems found."
    nc = plain_fields(_f(status="NOT_CHECKED", reason="Requires Google Search Console access. Setup: ..."), "pages")
    assert "Search Console" in nc["plain_found"] and "Setup" not in nc["plain_found"]


def test_reasons_and_grades():
    assert "later update" in plain_reason("This module is not built yet (planned for build phase 5)")
    assert "AI assistant" in plain_reason("Anthropic API key not configured (add the ANTHROPIC_API_KEY secret)")
    assert plain_reason("something odd") == "We couldn't check this automatically this time."
    assert grade(95)["label"] == "Excellent" and grade(80)["label"].startswith("Good") and grade(None)["label"]


def test_agent_summaries_verdicts():
    fs = [_f(), _f(status="WARNING", check_id="meta.title_too_short"), _f(module="images", check_id="img.broken", status="PASS")]
    ag = agent_summaries([{**f, **plain_fields(f)} for f in fs], ["meta_tags", "images", "schema"])
    assert [a["name"] for a in ag] == ["Search Listing Agent", "Image Agent"]
    assert ag[0]["tone"] == "FAIL" and ag[0]["verdict"] == "1 thing to fix, 1 to improve"
    assert ag[1]["verdict"] == "All good"


def test_coverage_confidence_and_access():
    from app.reports.plain import access_groups, confidence, coverage_sentence
    assert "single page" in coverage_sentence({"pages_fetched": 1}, False, 0, True)
    assert "limit set for this audit" in coverage_sentence(
        {"pages_fetched": 100, "limit_reached": True, "link_crawl_complete": False}, True, 250, False)
    assert coverage_sentence({"pages_fetched": 40, "link_crawl_complete": True}, True, 38, False) == \
        "Our agents found and checked all 40 pages reachable by following links and your page list (sitemap) of 38 addresses."
    assert confidence("content.gaps", "WARNING")["level"] == "Medium"
    assert confidence("tech.status_4xx", "FAIL") == {"level": "High", "basis": "Measured directly on your website."}
    assert confidence("tech.status_4xx", "NOT_CHECKED") is None
    g = access_groups([_f(status="NOT_CHECKED", reason="Requires Google Search Console access", plain_title="A"),
                       _f(status="NOT_CHECKED", reason="This module is not built yet", plain_title="B"),
                       _f(status="NOT_CHECKED", reason="Search Console needed", plain_title="C")])
    assert g[0]["checks"] == ["A", "C"] and "later update" in g[-1]["need"]


def test_coverage_discovered_crawled_analysed():
    from app.reports.plain import coverage_sentence, coverage_table
    crawl = {"pages_fetched": 600, "limit": 600, "limit_reached": True, "discovered": 820, "analysed": 355,
             "not_crawled_limit": 70, "duplicate_addresses_skipped": 150, "not_crawled_robots": 0,
             "not_indexable": 200, "redirects": 30, "errors": 15}
    s = coverage_sentence(crawl, True, 302, False)
    assert "discovered 820" in s and "crawled 600" in s and "analysed 355" in s
    assert "70 discovered addresses were not crawled because the audit's page limit (600)" in s
    assert "150 duplicate product addresses" in s and "robots" not in s
    rows = {r["label"]: r["value"] for r in coverage_table(crawl)}
    assert rows["Discovered"] == 820 and rows["Analysed"] == 355 and "Not crawled: blocked by robots.txt" not in rows
    assert coverage_table({"pages_fetched": 5}) == []


def test_crawler_coverage_counts():
    import itertools
    from types import SimpleNamespace
    from app.crawler.crawl import Crawler
    from app.crawler.urls import SiteScope
    from app.sitemodel.types import UrlStatus
    B = "https://s.com"
    c = Crawler.__new__(Crawler)
    c.scope, c.cfg, c.fetched = SiteScope("s.com"), SimpleNamespace(max_pages=2), 2
    c.seen = {B + "/", B + "/a", B + "/b", B + "/private", B + "/cart"}
    c.pages = {B + "/": None, B + "/a": None}
    c.url_status = {B + "/private": UrlStatus(url=B + "/private", status=None, blocked_by_robots=True)}
    c._deferred = [(5000, 1, B + "/collections/x/products/y", 1, "link")]
    cov = c._coverage({B + "/c": None, B + "/a": None})
    assert cov["discovered"] == 6  # /, a, b, private, c, scoped copy (cart is an action URL)
    assert cov["not_crawled_robots"] == 1 and cov["duplicate_addresses_skipped"] == 1
    assert cov["not_crawled_limit"] == 2  # b and c


def test_performance_overview_keeps_lab_and_field_apart():
    from app.reports.build import performance_overview
    m = [{"module": "performance", "key": "psi:mobile:https://x.com/", "value": {
             "url": "https://x.com/", "strategy": "mobile", "score": 49, "reason": "homepage", "error": None,
             "lab": {"lcp_ms": 24700, "cls": 0.02, "tbt_ms": 422, "fcp_ms": 3100, "speed_index_ms": 9000},
             "field": {}, "origin_field": {"lcp_ms": 5100, "inp_ms": 55, "cls": 0.11}}},
         {"module": "performance", "key": "psi:desktop:https://x.com/", "value": {
             "url": "https://x.com/", "strategy": "desktop", "score": 86, "reason": "homepage", "error": None,
             "lab": {"lcp_ms": 2100}, "field": {"lcp_ms": 2000, "inp_ms": 40, "cls": 0.01}, "origin_field": {}}},
         {"module": "performance", "key": "psi:mobile:https://x.com/p", "value": {
             "url": "https://x.com/p", "strategy": "mobile", "error": "Lighthouse error: NO_FCP", "reason": "x"}}]
    o = performance_overview(m)
    mob = next(r for r in o["lab"] if r["url"] == "https://x.com/" and r["device"] == "mobile")
    assert mob["lcp_ms"] == {"value": "24.7 s", "rating": "poor"} and mob["reason"] == "homepage"
    assert any(r.get("error") for r in o["lab"])
    scopes = {(r["scope"], r["device"]) for r in o["field"]}
    assert scopes == {("whole site (origin)", "mobile"), ("this page", "desktop")}
    assert o["tested_urls"] == ["https://x.com/", "https://x.com/p"]


def test_small_samples_are_disclosed_and_never_site_wide_failures():
    from app.modules.base import CheckResult, CheckSpec, Level, Status
    from app.modules.m17_geo import GeoContent as Geo
    from app.reports.plain import confidence, plain_fields
    m = Geo()
    spec = CheckSpec("geo.faq", "FAQ", Level.MED, Level.LOW, "w", "f", population="pages")
    r = CheckResult(spec=spec, status=Status.FAIL, summary="Key pages without an FAQ section", affected=4, total=5)
    m.with_sample(r, 5, 120, how="the most important information pages")
    assert r.status == Status.WARNING and "based on 5 of 120 pages analysed" in r.summary
    assert r.sample == {"analysed": 5, "eligible": 120, "unit": "pages", "how": "the most important information pages"}
    c = confidence("geo.faq", "WARNING", r.sample)
    assert c["level"] == "Low" and "5 of 120" in c["basis"] and "not a verdict on the whole site" in c["basis"]
    d = {"check_id": "geo.faq", "module": "geo", "status": "WARNING", "affected": 4, "total": 5, "sample": r.sample}
    assert plain_fields(d, "pages")["plain_found"].startswith("In the 5 most important pages we analysed (of 120), 4 pages")
    full = CheckResult(spec=spec, status=Status.FAIL, summary="x", affected=2, total=10)
    m.with_sample(full, 10, 10)
    assert full.status == Status.FAIL and full.summary == "x"


def test_pending_checks_are_classified_by_what_they_need():
    from app.reports.plain import PENDING_KINDS, reason_kind
    cases = {
        "Google Maps data not configured: add the DATAFORSEO_LOGIN secrets": "integration",
        "PageSpeed Insights failed for every URL: HTTP 403: Permission denied on the service.": "integration",
        "Anthropic API key not configured (add the ANTHROPIC_API_KEY secret)": "integration",
        "Requires Google Search Console access.": "integration",
        "No business name to search for": "details",
        # a competitor check that failed on the network is a one-off, not missing audit details
        "Couldn't get comparable data for the competitors (their homepages couldn't be fetched)": "this_run",
        "Low authority (outside top 1,000,000): the free Common Crawl ranking": "no_data",
        "Agent not built yet": "planned",
        None: "this_run",
    }
    for reason, kind in cases.items():
        assert reason_kind(reason) == kind, reason
    assert set(PENDING_KINDS) == {"integration", "details", "this_run", "no_data", "planned"}


def test_check_summary_and_agent_states():
    from app.reports.plain import check_summary
    maps = "Google Maps data not configured"
    fs = [_f(module="technical", status="PASS"), _f(module="technical", status="FAIL", affected=2, total=9),
          _f(module="technical", status="NOT_CHECKED", reason="timed out"),
          _f(module="gbp", check_id="gbp.listing", status="NOT_CHECKED", reason=maps),
          _f(module="gbp", check_id="gbp.hours", status="NOT_CHECKED", reason=maps),
          _f(module="schema", status="N/A")]
    agents = agent_summaries([{**f, **plain_fields(f)} for f in fs], ["technical", "gbp", "schema"])
    by = {a["key"]: a for a in agents}
    assert (by["technical"]["done"], by["technical"]["pending"], by["technical"]["state"]) == (2, 1, "partial")
    assert by["gbp"]["state"] == "pending" and by["gbp"]["verdict"] == "Pending integration"
    c = check_summary(fs, agents)
    assert (c["completed"], c["pending"], c["not_applicable"], c["completed_pct"]) == (2, 3, 1, 40)
    assert [(k["kind"], k["count"]) for k in c["pending_by_kind"]] == [("integration", 2), ("this_run", 1)]
    assert c["groups"][0]["kind_label"] == "Pending integration" and len(c["groups"][0]["checks"]) == 2


def test_score_words_never_claim_a_google_ranking():
    from app.reports.plain import BETA, SCORE_NOTE, counts_sentence
    assert "not a Google ranking" in SCORE_NOTE and "beta" in BETA["note"].lower()
    for s in (None, 95, 80, 60, 20):
        g = grade(s)
        assert "rank" not in (g["label"] + g["sentence"]).lower()
    s = counts_sentence({"PASS": 5, "FAIL": 1, "WARNING": 2, "NOT_CHECKED": 4})
    assert s.startswith("We completed 8 checks") and "4 more are still pending" in s and "not counted in the score" in s


def test_site_wide_blocker_replaces_the_grade_words():
    from app.reports.plain import grade
    f = {"check_id": "tech.canonical_offsite", "status": "FAIL", "affected": 13, "total": 13,
         "items": [{"evidence": {"canonical_host": "ex.vercel.app"}}]}
    g = grade(86.0, [f])
    assert g["label"] == "Critical issue found" and "ex.vercel.app" in g["sentence"] and g["critical"]
    assert grade(86.0, [{**f, "affected": 2}])["label"].startswith("Good")  # a couple of pages: not site-wide
    assert grade(86.0)["label"].startswith("Good")
