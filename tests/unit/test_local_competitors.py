"""Modules 13 (Google Business Profile), 14 (Local SEO), 15 (Reviews), 18 (Competitor insights) and the local /
competitor data providers."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import cache
from app.datalayer import authority
from app.datalayer.competitor_data import CompetitorData
from app.datalayer.local_data import (
    DataForSEOLocal, Listing, Review, dfs_listing, pick_listing, places_listing,
)
from app.modules.base import Status
from app.modules.m13_gbp import BusinessProfile
from app.modules.m14_local import LocalSEO, directories_for, is_listing_for, names_business
from app.modules.m15_reviews import Reviews
from app.modules.m18_competitors import CompetitorInsights, tally
from app.providers.search import SearchResponse, SearchResult

from tests.unit.helpers import BASE, ctx, link, page, run, site

TODAY = datetime.now(timezone.utc)


def days_ago(n: int) -> str:
    return (TODAY - timedelta(days=n)).date().isoformat()


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.setattr(cache, "get", lambda ns, key: None)
    monkeypatch.setattr(cache, "put", lambda ns, key, value, ttl: None)


def _site(**home_kw):
    home = page("/", title="Acme Plumbing | Plumbers in Springfield",
                nap={"tel_links": ["+1-555-201-3000"], "address_element": "12 Main Street, Springfield"},
                text="Acme Plumbing, 12 Main Street, Springfield. Call (555) 201-3000.", **home_kw)
    contact = page("/contact", nap={"tel_links": ["+1-555-201-3000"]},
                   text="Visit us at 12 Main Street, Springfield",
                   links=[link("https://maps.google.com/?cid=123", internal=False)])
    s = site([home, contact])
    return s


def _me(**kw) -> Listing:
    d = dict(name="Acme Plumbing", source="DataForSEO (Google Maps data)", place_id="ChIJme", cid="123",
             address="12 Main St, Springfield, IL 62701", city="Springfield", phone="+1 555-201-3000",
             website="https://ex.com/", category="Plumber", categories=["Plumber"], rating=4.6, reviews_count=12,
             lat=39.8, lng=-89.6, claimed=True, hours={"monday": "8:00-17:00"}, photos=25,
             description="Family-run plumbers in Springfield since 1990. " * 8, status="OPERATIONAL",
             maps_url="https://maps.google.com/?cid=123")
    d.update(kw)
    return Listing(**d)


def _rival(i: int, **kw) -> Listing:
    d = dict(name=f"Rival {i} Plumbing", source="x", place_id=f"ChIJ{i}", rating=4.8, reviews_count=80 + i,
             website=f"https://rival{i}.com/", category="Plumber", categories=["Plumber", "Water heater installation service"],
             rank=i)
    d.update(kw)
    return Listing(**d)


class FakeLocal:
    name = "DataForSEO (Google Maps data)"
    exact_ranks = True
    has_replies = True

    def __init__(self, me: Listing | None, maps=None, reviews=None):
        self.me, self.maps, self._reviews = me, maps or {}, reviews or []
        self.found_queries, self.maps_queries = [], []

    async def find(self, query, country, lang, near=None):
        self.found_queries.append(query)
        return [_rival(9), self.me] if self.me else [_rival(9)]

    async def maps_search(self, keyword, lat, lng, country, lang):
        self.maps_queries.append(keyword)
        return self.maps.get(keyword, [])

    async def reviews(self, listing, lang, depth=40):
        return self._reviews


class FakeSearch:
    def __init__(self, fn):
        self.fn, self.queries = fn, []

    async def search(self, q, **kw):
        self.queries.append(q)
        return SearchResponse(query=q, results=self.fn(q))


class FakeLLM:
    def __init__(self, resp):
        self.resp, self.calls = resp, []

    async def json(self, *, task, **kw):
        self.calls.append(task)
        return self.resp[task]


def _ctx(s, local=None, **inputs):
    c = ctx(s)
    c.local = local
    c.inputs.business_name = "Acme Plumbing"
    c.inputs.country = "US"
    for k, v in inputs.items():
        setattr(c.inputs, k, v)
    return c


# ------------------------------------------------------------------ providers
def test_dfs_listing_parses_business_info():
    it = {"type": "google_business_info", "title": "Acme Plumbing", "category": "Plumber",
          "additional_categories": ["Drainage service"], "cid": 123, "place_id": "ChIJme",
          "address": "12 Main St, Springfield", "address_info": {"city": "Springfield"}, "phone": "+15552013000",
          "url": "https://ex.com/", "rating": {"value": 4.6, "votes_count": 12}, "latitude": 39.8, "longitude": -89.6,
          "is_claimed": False, "total_photos": 4, "description": None,
          "work_time": {"work_hours": {"timetable": {"monday": [{"open": {"hour": 8, "minute": 0},
                                                                 "close": {"hour": 17, "minute": 30}}],
                                                     "sunday": None}, "current_status": "open"}}}
    li = dfs_listing(it, "dfs")
    assert li.categories == ["Plumber", "Drainage service"] and li.claimed is False
    assert li.hours == {"monday": "8:00-17:30"} and li.photos == 4 and li.reviews_count == 12
    assert li.status == "OPERATIONAL" and li.maps_url.endswith("cid=123")


def test_places_listing_parses_and_caps_photos():
    p = {"id": "abc", "displayName": {"text": "Acme Plumbing"}, "formattedAddress": "12 Main St",
         "addressComponents": [{"longText": "Springfield", "types": ["locality", "political"]}],
         "nationalPhoneNumber": "(555) 201-3000", "websiteUri": "https://ex.com/", "rating": 4.6,
         "userRatingCount": 12, "primaryTypeDisplayName": {"text": "Plumber"}, "businessStatus": "OPERATIONAL",
         "photos": [{}] * 10, "location": {"latitude": 1.0, "longitude": 2.0},
         "regularOpeningHours": {"periods": [{"open": {"day": 1, "hour": 8, "minute": 0},
                                              "close": {"day": 1, "hour": 17, "minute": 0}}]},
         "reviews": [{"rating": 5, "text": {"text": "Great"}, "publishTime": "2026-11-01T10:00:00Z",
                      "authorAttribution": {"displayName": "Ann"}}]}
    li = places_listing(p, "places")
    assert li.city == "Springfield" and li.hours == {"monday": "8:00-17:00"}
    assert li.photos == 10 and li.photos_capped and li.claimed is None
    assert li.reviews[0].date == "2026-11-01" and li.reviews[0].reply is None


def test_pick_listing_needs_domain_phone_or_most_of_the_name():
    me, other = _me(), _rival(1)
    assert pick_listing([other, me], domain="ex.com", name="Acme Plumbing", phones=set()) is me
    stranger = _me(name="Acme Hardware", website="https://acmehardware.com", phone="+1 555 999 0000")
    assert pick_listing([stranger], domain="ex.com", name="Acme Plumbing Services Springfield", phones=set()) is None


def test_dataforseo_reviews_task_polls_until_ready(monkeypatch):
    calls = []

    async def no_sleep(_):
        return None
    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        if req.url.path.endswith("task_post"):
            assert json.loads(req.content)[0]["place_id"] == "ChIJme"
            return httpx.Response(200, json={"tasks": [{"id": "t1", "status_code": 20100}]})
        if len(calls) < 4:
            return httpx.Response(200, json={"tasks": [{"id": "t1", "status_code": 40602, "status_message": "In queue"}]})
        return httpx.Response(200, json={"tasks": [{"status_code": 20000, "result": [{"items": [
            {"review_text": "Fixed our leak fast", "rating": {"value": 5}, "timestamp": "2026-11-20 10:00:00 +00:00",
             "owner_answer": "Thanks!", "owner_timestamp": "2026-11-21 09:00:00 +00:00"}]}]}]})
    p = DataForSEOLocal(login="l", password="p", transport=httpx.MockTransport(handler))
    revs = asyncio.run(p.reviews(_me(), "en"))
    assert revs[0].rating == 5 and revs[0].reply == "Thanks!" and revs[0].date == "2026-11-20"
    assert sum(1 for c in calls if c.endswith("task_post")) == 1 and len(calls) == 4


def test_competitor_data_parses_keyword_gap():
    def handler(req):
        body = json.loads(req.content)[0]
        assert body["intersections"] is False and body["target1"] == "rival1.com"
        return httpx.Response(200, json={"tasks": [{"status_code": 20000, "result": [{"items": [
            {"keyword_data": {"keyword": "emergency plumber", "keyword_info": {"search_volume": 1900},
                              "keyword_properties": {"keyword_difficulty": 35},
                              "search_intent_info": {"main_intent": "transactional"}},
             "first_domain_serp_element": {"rank_group": 3, "url": "https://rival1.com/emergency"}}]}]}]})
    d = CompetitorData(login="l", password="p", transport=httpx.MockTransport(handler))
    gap = asyncio.run(d.keyword_gap("rival1.com", "ex.com", "US", "en"))
    assert gap == [{"keyword": "emergency plumber", "monthly_searches": 1900, "difficulty": 35,
                    "intent": "transactional", "their_position": 3, "their_page": "https://rival1.com/emergency"}]


# ------------------------------------------------------------------ module 13
def test_gbp_flags_mismatches_and_missing_details():
    me = _me(phone="+1 555-777-1111", claimed=False, website="https://other.com/", hours={}, photos=3,
             description=None)
    c = _ctx(_site(), FakeLocal(me, maps={"plumber": [_rival(1), _rival(2), me]}))
    r = run(BusinessProfile(), c)
    assert r["gbp.listing"].status == Status.PASS
    assert r["gbp.claimed"].status == Status.FAIL
    assert r["gbp.website"].status == Status.FAIL and "other.com" in r["gbp.website"].summary
    nap = r["gbp.nap_match"]
    assert nap.status == Status.FAIL and nap.items[0].evidence["what"] == "phone"
    assert r["gbp.categories"].status == Status.WARNING and "Water heater" in r["gbp.categories"].summary
    assert r["gbp.hours"].status == Status.WARNING
    assert r["gbp.photos"].status == Status.WARNING
    assert r["gbp.description"].status == Status.WARNING and r["gbp.description"].generated_fix is None


def test_gbp_all_good_and_description_draft():
    llm = FakeLLM({"gbp.description": {"description": "Acme Plumbing fixes leaks across Springfield."}})
    c = _ctx(_site(), FakeLocal(_me(description=None)))
    c.llm = llm
    r = run(BusinessProfile(), c)
    for cid in ("gbp.listing", "gbp.claimed", "gbp.website", "gbp.nap_match", "gbp.hours", "gbp.photos"):
        assert r[cid].status == Status.PASS, (cid, r[cid].summary)
    assert r["gbp.description"].generated_fix["text"].startswith("Acme Plumbing")


def test_gbp_not_found_closed_not_local_and_unconfigured():
    r = run(BusinessProfile(), _ctx(_site(), FakeLocal(None)))
    assert r["gbp.listing"].status == Status.FAIL and r["gbp.claimed"].status == Status.NOT_APPLICABLE
    r = run(BusinessProfile(), _ctx(_site(), FakeLocal(_me(status="CLOSED_PERMANENTLY"))))
    assert r["gbp.listing"].status == Status.FAIL and "permanently closed" in r["gbp.listing"].summary
    online = site([page("/", text="We sell software online.")])
    assert run(BusinessProfile(), _ctx(online, FakeLocal(_me())))["gbp.listing"].status == Status.NOT_APPLICABLE
    r = run(BusinessProfile(), _ctx(_site(), None))
    assert r["gbp.listing"].status == Status.NOT_CHECKED and "DATAFORSEO" in r["gbp.listing"].reason


# ------------------------------------------------------------------ module 14
def test_local_map_rank_on_site_and_citations():
    me = _me()
    maps = {"plumber": [_rival(1), _rival(2), _rival(3), _rival(4), _me(rank=5)],
            "emergency plumber": [_me(rank=2), _rival(1)]}
    s = _site()
    c = _ctx(s, FakeLocal(me, maps=maps), keywords=["emergency plumber"])

    def results(q):
        if "yelp.com" in q:
            return [SearchResult(url="https://www.yelp.com/biz/acme-plumbing-springfield", title="Acme Plumbing - Yelp",
                                 snippet="Acme Plumbing, 12 Main St. Call (555) 201-3000")]
        if "bbb.org" in q:
            return [SearchResult(url="https://www.bbb.org/us/il/acme-plumbing", title="Acme Plumbing | BBB",
                                 snippet="Acme Plumbing. Phone: (555) 444-9999")]
        return []
    c.search = FakeSearch(results)
    r = run(LocalSEO(), c)
    rank = r["local.map_rank"]
    assert rank.status == Status.WARNING and rank.affected == 1
    assert {i.evidence["search"]: i.evidence["your_position"] for i in rank.items} == {"plumber": 5,
                                                                                     "emergency plumber": 2}
    on = r["local.on_site"]
    assert on.status == Status.PASS, on.items
    cit = r["local.citations"]
    assert cit.status == Status.FAIL
    wrong = [i.evidence for i in cit.items if i.evidence["problem"] == "different phone number"]
    assert wrong[0]["directory"] == "bbb.org" and wrong[0]["phone_shown"] == ["(555) 444-9999"]
    assert wrong[0]["problem"] == "different phone number"
    assert len(c.search.queries) == len(directories_for("US"))


def test_local_on_site_lists_missing_signals():
    home = page("/", title="Acme Plumbing", nap={"address_element": "12 Main Street, Springfield"},
                text="Acme Plumbing, 12 Main Street. Call 555 201 3000")
    c = _ctx(site([home]), FakeLocal(_me()))
    c.search = FakeSearch(lambda q: [])
    on = run(LocalSEO(), c)["local.on_site"]
    labels = [i.evidence["signal"] for i in on.items]
    assert on.status == Status.WARNING
    assert any("Tap-to-call" in x for x in labels) and any("Google Maps" in x for x in labels)
    assert any("Springfield" in x for x in labels)


def test_names_business():
    assert names_business("Acme Plumbing - Springfield - Yelp", "Acme Plumbing")
    assert not names_business("Best plumbers in Springfield", "Acme Plumbing")


def test_listing_must_name_the_business_and_country():
    yelp = "https://www.yelp.ca/biz/coastal-pavers-port-orange-2"
    assert not is_listing_for(yelp, "COASTAL PAVERS - Updated 2026 - Yelp", "Coastal Built", "CA")
    bbb = "https://www.bbb.org/us/nc/wilmington/profile/construction-services/coastal-built-construction-0593"
    assert not is_listing_for(bbb, "Coastal Built Construction | BBB Business Profile", "Coastal Built", "CA")
    assert is_listing_for(bbb, "Coastal Built Construction | BBB Business Profile", "Coastal Built", "US")
    assert is_listing_for("https://www.yellowpages.ca/bus/British-Columbia/Surrey/Coastal-Built/123.html",
                          "Coastal Built - Surrey, BC", "Coastal Built", "CA")


# ------------------------------------------------------------------ module 15
def test_reviews_standing_recency_replies_and_themes():
    me = _me(rating=4.1, reviews_count=12)
    maps = {"plumber": [_rival(1), _rival(2), _rival(3), me]}
    revs = [Review(5, "Great job", days_ago(200), "Ann", reply="Thanks Ann"),
            Review(1, "Never showed up", days_ago(150), "Bob"),
            Review(4, "Good but pricey", days_ago(300), "Cy"),
            Review(5, "Fast and tidy", days_ago(400), "Di", reply="Thank you")]
    llm = FakeLLM({"reviews.replies": {"replies": [{"id": 0, "reply": "Sorry Bob, please call us."}]},
                   "reviews.themes": {"sentiment": "mixed", "summary": "Mostly happy; some no-shows.",
                                      "praise": [{"theme": "fast", "reviews": 2}],
                                      "complaints": [{"theme": "no-show", "reviews": 1}]}})
    c = _ctx(_site(), FakeLocal(me, maps=maps, reviews=revs))
    c.llm = llm
    r = run(Reviews(), c)
    st = r["reviews.standing"]
    assert st.status == Status.FAIL and "reviews behind" in st.summary  # 12 vs ~82 reviews
    assert r["reviews.recency"].status == Status.WARNING and "150 days" in r["reviews.recency"].summary
    rep = r["reviews.replies"]
    assert rep.status == Status.FAIL and rep.items[0].generated_fix["text"].startswith("Sorry Bob")
    assert r["reviews.themes"].status == Status.WARNING


def test_reviews_places_limits_are_reported():
    me = _me(source="Google Places API", claimed=None)
    loc = FakeLocal(me, maps={}, reviews=[Review(5, "ok", days_ago(400)), Review(4, "fine", days_ago(500))])
    loc.has_replies, loc.exact_ranks, loc.name = False, False, "Google Places API"
    r = run(Reviews(), _ctx(_site(), loc))
    assert r["reviews.recency"].status == Status.NOT_CHECKED
    assert r["reviews.replies"].status == Status.NOT_CHECKED
    assert r["reviews.themes"].status == Status.NOT_CHECKED  # fewer than 3 reviews with text


# ------------------------------------------------------------------ module 18
class FakeCompData:
    def __init__(self):
        self.serps = {
            "plumber springfield": [{"rank": 1, "domain": "rival1.com"}, {"rank": 2, "domain": "www.yelp.com"},
                                    {"rank": 4, "domain": "ex.com"}, {"rank": 5, "domain": "rival2.com"}],
            "emergency plumber": [{"rank": 1, "domain": "rival1.com"}, {"rank": 3, "domain": "rival2.com"}],
        }

    async def serp_top(self, k, country, lang):
        return self.serps[k]

    async def overview(self, d, country, lang):
        return {"ex.com": {"traffic": 40, "keywords": 30}, "rival1.com": {"traffic": 900, "keywords": 400},
                "rival2.com": {"traffic": 300, "keywords": 150}}[d]

    async def keyword_gap(self, comp, you, country, lang):
        return [{"keyword": "emergency plumber", "monthly_searches": 1900, "difficulty": 35, "intent": "transactional",
                 "their_position": 1, "their_page": f"https://{comp}/emergency"},
                {"keyword": "water heater repair", "monthly_searches": 700, "difficulty": 20,
                 "intent": "transactional", "their_position": 4, "their_page": f"https://{comp}/heaters"}]


def test_tally_counts_domains_once_per_search():
    rows = tally({"a": [{"rank": 1, "domain": "rivalx.com"}, {"rank": 3, "domain": "www.rivalx.com"}],
                  "b": [{"rank": 2, "domain": "rivalx.com"}]}, "me.com")
    assert rows[0] == {"domain": "rivalx.com", "searches": 2, "avg_position": 1.5, "is_you": False, "platform": False}
    assert rows[-1]["is_you"] and rows[-1]["searches"] == 0


def test_competitor_insights(monkeypatch):
    monkeypatch.setattr(authority, "lookup", lambda doms: {"ex.com": {"score": 20}, "rival1.com": {"score": 45},
                                                           "rival2.com": {"score": 40}})

    async def fake_homes(self, ctx, comps):
        return {d: page("/", url=f"https://{d}/", final_url=f"https://{d}/", word_count=900) for d in comps}
    monkeypatch.setattr(CompetitorInsights, "_homepages", fake_homes)
    c = _ctx(site([page("/", word_count=150)]), None, keywords=["plumber springfield", "emergency plumber"])
    c.competitor_data = FakeCompData()
    r = run(CompetitorInsights(), c)
    share = r["comp.serp_share"]
    assert share.status == Status.WARNING and "rival1.com" in share.summary
    assert c.shared["competitor_domains"] == ["rival1.com", "rival2.com"]  # yelp is a directory, not a competitor
    cmp_ = r["comp.compare"]
    behind = cmp_.items[0].evidence["where_you_are_behind"]
    assert cmp_.status == Status.WARNING and any(b.startswith("authority score") for b in behind)
    assert any(b.startswith("visits from Google") for b in behind)
    gap = r["comp.keyword_gap"]
    assert gap.status == Status.WARNING and gap.items[0].evidence["search"] == "emergency plumber"
    assert gap.items[0].evidence["who_ranks"] == "rival1.com, rival2.com"


def test_competitor_insights_without_dataforseo_uses_brave(monkeypatch):
    monkeypatch.setattr(authority, "lookup", lambda doms: {})

    async def fake_homes(self, ctx, comps):
        return {}
    monkeypatch.setattr(CompetitorInsights, "_homepages", fake_homes)
    c = _ctx(site([page("/")]), None, keywords=["plumber springfield"])
    c.search = FakeSearch(lambda q: [SearchResult(url="https://rival1.com/", title="Rival", snippet=""),
                                     SearchResult(url=BASE + "/", title="Acme", snippet="")])
    r = run(CompetitorInsights(), c)
    assert r["comp.serp_share"].status == Status.WARNING and "Brave" in r["comp.serp_share"].sources[0]
    assert r["comp.keyword_gap"].status == Status.NOT_CHECKED


def test_google_review_themes_cover_snippet_sentiment():
    from app.modules.base import CheckResult, CheckSpec, Level
    from app.modules.merge import merge_overlaps
    spec = lambda cid: CheckSpec(cid, cid, Level.MED, Level.MED, "w", "f")
    themes = CheckResult(spec=spec("reviews.themes"), status=Status.WARNING, summary="mixed")
    snippets = CheckResult(spec=spec("mentions.reviews"), status=Status.WARNING, summary="mixed")
    changed = merge_overlaps({"reviews": [themes], "brand_mentions": [snippets]})
    assert snippets in changed and snippets.status == Status.NOT_APPLICABLE and "Google reviews" in snippets.reason


def test_citation_with_a_different_street_address_is_flagged():
    c = _ctx(_site(), FakeLocal(_me()))
    c.search = FakeSearch(lambda q: [SearchResult(
        url="https://www.mapquest.com/us/illinois/acme-plumbing-1", title="Acme Plumbing, 713 E 32nd St, Springfield",
        snippet="Acme Plumbing in Springfield")] if "mapquest" in q else [])
    cit = run(LocalSEO(), c)["local.citations"]
    bad = [i.evidence for i in cit.items if i.evidence.get("problem") == "different address"]
    assert cit.status == Status.FAIL and bad[0]["address_shown"] == ["713 E 32nd St"]
    assert bad[0]["website_shows"] == ["12 Main Street"]


def test_compare_without_competitor_data_is_not_a_pass(monkeypatch):
    monkeypatch.setattr(authority, "lookup", lambda doms: {})

    async def fake_homes(self, ctx, comps):
        return {}
    monkeypatch.setattr(CompetitorInsights, "_homepages", fake_homes)
    c = _ctx(site([page("/")]), None, competitors=["https://rival1.com/"])
    r = run(CompetitorInsights(), c)
    assert r["comp.compare"].status == Status.NOT_CHECKED


def test_local_on_site_counts_a_footer_address():
    """A street address in the footer's visible text counts (most shops put it there, not in <address>)."""
    from app.crawler.parser import parse_page
    from app.crawler.urls import SiteScope
    from app.sitemodel.types import PageData
    html = ("<html><head><title>KIS Jewelry</title></head><body><main><h1>Fine jewelry</h1></main>"
            "<footer>KIS Jewelry 550 S. Hill St Suite 1205 Los Angeles, CA 90013 (626) 864-0090</footer>"
            "<div>Ring size 4 4.5 5 5.5 6 6.5 7 10.5 11 11.5 12</div></body></html>")
    parsed = PageData(url=BASE + "/", final_url=BASE + "/", status=200, is_html=True)
    parse_page(parsed, html, SiteScope("ex.com"))
    assert parsed.nap["text_streets"] == ["550 S. Hill St"]
    assert parsed.nap["text_phones"] == ["(626) 864-0090"]  # the ring sizes are not phone numbers
    home = page("/", title="KIS Jewelry", nap=parsed.nap, text="Fine jewelry")
    c = _ctx(site([home]), FakeLocal(_me()))
    c.search = FakeSearch(lambda q: [])
    labels = [i.evidence["signal"] for i in run(LocalSEO(), c)["local.on_site"].items]
    assert not any("Street address" in x for x in labels)
