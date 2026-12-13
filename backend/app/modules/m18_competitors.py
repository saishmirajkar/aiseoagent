"""Module 18: Competitor insights.

* Share of Google's first page: for the site's main searches, which domains take the top 10 and how often the site
  itself appears. Real Google results with DataForSEO; otherwise Brave Search results, labelled as such.
* Side by side: the site against its top competitors (named in the audit form, else found above) on the things that
  decide rankings: authority, size, estimated search traffic, speed, Google reviews and structured data.
* Keyword gap (DataForSEO): searches a competitor reaches Google's top 10 for that the site doesn't rank for at all,
  with monthly searches, biggest first.
"""
from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict
from statistics import median

from app.config import env
from app.crawler.fetcher import Fetcher
from app.crawler.parser import parse_page
from app.crawler.rate_limit import HostRateLimiter
from app.crawler.urls import SiteScope, host_of
from app.datalayer import authority
from app.datalayer.backlinks import registered
from app.datalayer.keyword_data import DataUnavailable
from app.modules.base import (
    AuditContext, Category, CheckModule, CheckResult, CheckSpec, FindingItem, Integration, Level, Need, Status,
)
from app.providers.search import SearchError
from app.sitemodel.types import PageData

log = logging.getLogger(__name__)
H, M, L = Level.HIGH, Level.MED, Level.LOW
SERP_KEYWORDS = 6
MAX_COMPETITORS = 3
# Marketplaces, directories, social networks and reference sites: they fill results pages but aren't competitors
# a business can copy, so they're listed but never picked as competitors.
NOT_COMPETITORS = {
    "amazon", "ebay", "etsy", "walmart", "target", "alibaba", "aliexpress", "made-in-china", "indiamart", "tradeindia",
    "justdial", "flipkart", "wikipedia", "youtube", "facebook", "instagram", "linkedin", "pinterest", "reddit", "quora",
    "twitter", "x", "tiktok", "medium", "yelp", "tripadvisor", "bbb", "yellowpages", "mapquest", "thomasnet",
    "indeed", "glassdoor", "google", "apple", "microsoft", "forbes", "nytimes", "bloomberg", "wikihow", "github",
    "nextdoor", "angi", "houzz", "thumbtack", "upwork", "fiverr", "trustpilot", "g2", "capterra", "shopify", "wix",
    "squarespace", "wordpress", "blogspot", "sulekha", "yell", "craigslist",
}


def is_platform(domain: str) -> bool:
    return registered(domain).split(".")[0] in NOT_COMPETITORS


def serp_keywords(ctx: AuditContext) -> list[str]:
    out = [k.lower() for k in ctx.inputs.keywords]
    kmap = ctx.shared.get("keyword_map") or {}
    home = ctx.site.homepage
    rows = sorted(kmap.values(), key=lambda r: (r.get("url") != (home.url if home else None)))
    out += [str(r["primary_keyword"]).lower() for r in rows if r.get("primary_keyword")]
    seen, uniq = set(), []
    for k in out:
        k = re.sub(r"\s+", " ", k).strip()
        if k and k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq[:SERP_KEYWORDS]


def tally(serps: dict[str, list[dict]], you: str) -> list[dict]:
    """Per domain: how many of the searches it appears for (top 10) and its average position."""
    pos: dict[str, list[int]] = defaultdict(list)
    for rows in serps.values():
        seen = set()
        for r in rows:
            d = registered(r.get("domain") or host_of(r.get("url") or "") or "")
            if d and d not in seen and r.get("rank"):
                seen.add(d)
                pos[d].append(int(r["rank"]))
    out = [{"domain": d, "searches": len(p), "avg_position": round(sum(p) / len(p), 1), "is_you": d == you,
            "platform": is_platform(d)} for d, p in pos.items()]
    if you not in pos:
        out.append({"domain": you, "searches": 0, "avg_position": None, "is_you": True, "platform": False})
    return sorted(out, key=lambda x: (-x["searches"], x["avg_position"] or 99))


class CompetitorInsights(CheckModule):
    key = "competitors"
    number = 18
    name = "Competitor Insights"
    category = Category.OFFPAGE
    needs = frozenset({Need.PAGES, Need.SITE_FACTS})
    integrations = frozenset({Integration.SEARCH})
    depends_on = ("keywords", "backlinks", "gbp")
    checks = (
        CheckSpec("comp.serp_share", "Share of Google's first page", M, H,
                  "Who takes the first-page spots for your main searches is who you actually compete with online.",
                  "Study the pages that outrank you for each search and cover the topic better on yours."),
        CheckSpec("comp.compare", "You vs your top competitors", M, H,
                  "Seeing where competitors are ahead (links, pages, reviews, speed) shows what to work on first.",
                  "Close the biggest gaps first; the comparison lists where you're behind."),
        CheckSpec("comp.keyword_gap", "Searches competitors win that you don't", H, H,
                  "Searches that already bring competitors visitors are proven demand you're missing.",
                  "Create or extend pages for the biggest searches on the list."),
    )

    async def run(self, ctx: AuditContext) -> list[CheckResult]:
        you = registered(ctx.site.facts.host)
        out = [await self._serp_share(ctx, you)]
        comps = self._pick(ctx, you)
        ctx.shared["competitor_domains"] = comps
        out.append(await self._compare(ctx, you, comps))
        out.append(await self._keyword_gap(ctx, you, comps))
        return out

    # ------------------------------------------------------------------ first page share
    async def _serp_share(self, ctx, you) -> CheckResult:
        kws = serp_keywords(ctx)
        if not kws:
            return self.not_checked("comp.serp_share", "No keywords to check (add keywords in the audit form, or "
                                                       "configure the AI provider for the keyword map)")
        serps: dict[str, list[dict]] = {}
        src = None
        try:
            if ctx.competitor_data is not None:
                src = "DataForSEO (Google results)"
                for k in kws:
                    serps[k] = await ctx.competitor_data.serp_top(k, ctx.inputs.country, ctx.inputs.language)
            elif ctx.search is not None:
                src = "Brave Search results (similar to Google's, not the same)"
                for k in kws:
                    resp = await ctx.search.search(k, count=10, country=ctx.inputs.country, lang=ctx.inputs.language)
                    serps[k] = [{"rank": i, "domain": registered(host_of(r.url) or ""), "url": r.url, "title": r.title}
                                for i, r in enumerate(resp.results[:10], 1)]
            else:
                return self.not_checked("comp.serp_share", "Needs DataForSEO or Brave Search (add DATAFORSEO_LOGIN/"
                                                           "DATAFORSEO_PASSWORD or BRAVE_API_KEY)")
        except (DataUnavailable, SearchError) as e:
            if not serps:
                return self.not_checked("comp.serp_share", str(e))
        rows = tally(serps, you)
        ctx.shared["serp_tally"] = rows
        mine = next(r for r in rows if r["is_you"])
        rivals = [r for r in rows if not r["is_you"] and not r["platform"]]
        ahead = [r for r in rivals if r["searches"] > mine["searches"]
                 or (r["searches"] == mine["searches"] and mine["avg_position"] and r["avg_position"] < mine["avg_position"])]
        per_kw = []
        for k, res in serps.items():
            my = next((r["rank"] for r in res if registered(r.get("domain") or "") == you), None)
            per_kw.append({"search": k, "your_position": my or "not in top 10",
                           "top_3": [registered(r.get("domain") or "") for r in res[:3]]})
        items = ([FindingItem(None, {"search": p["search"], "your_position": p["your_position"], "top_3": p["top_3"]})
                  for p in per_kw]
                 + [FindingItem(None, {"domain": r["domain"] + (" (you)" if r["is_you"] else ""),
                                       "on_first_page_for": f"{r['searches']} of {len(serps)} searches",
                                       "average_position": r["avg_position"],
                                       **({"note": "marketplace / directory"} if r["platform"] else {})})
                    for r in rows[:12]])
        if mine["searches"] == 0:
            status, summary = Status.FAIL, f"Not on the first page for any of {len(serps)} main searches"
        elif ahead:
            status = Status.WARNING
            summary = (f"On the first page for {mine['searches']} of {len(serps)} searches; "
                       f"{', '.join(r['domain'] for r in ahead[:3])} appear more often or higher")
        else:
            status = Status.PASS
            summary = f"On the first page for {mine['searches']} of {len(serps)} searches, more than any competitor"
        return CheckResult(spec=self.spec("comp.serp_share"), status=status, summary=summary, items=items,
                           affected=len(serps) - mine["searches"], total=len(serps), sources=[src])

    def _pick(self, ctx, you) -> list[str]:
        named = [registered(host_of(c) or "") for c in ctx.inputs.competitors]
        found = [r["domain"] for r in ctx.shared.get("serp_tally") or []
                 if not r["is_you"] and not r["platform"] and r["searches"] >= 1]
        out = []
        for d in named + found:
            if d and d != you and d not in out:
                out.append(d)
        return out[:MAX_COMPETITORS]

    # ------------------------------------------------------------------ side by side
    async def _compare(self, ctx, you, comps) -> CheckResult:
        if not comps:
            return self.not_applicable("comp.compare", "No competitors named in the audit form or found in search "
                                                       "results")
        domains = [you] + comps
        homes = await self._homepages(ctx, comps)
        auth = {}
        try:
            auth = await asyncio.to_thread(authority.lookup, domains)
        except Exception as e:  # the authority table may not be loaded yet
            log.info("Authority lookup failed: %s", e)
        overview: dict[str, dict] = {}
        if ctx.competitor_data is not None:
            for d in domains:
                try:
                    overview[d] = await ctx.competitor_data.overview(d, ctx.inputs.country, ctx.inputs.language) or {}
                except DataUnavailable as e:
                    log.info("Domain overview failed: %s", e)
                    break
        speed = await self._speed(ctx, you, comps, homes)
        maps = self._maps(ctx, domains)
        rows = []
        for d in domains:
            page = ctx.site.homepage if d == you else homes.get(d)
            row = {"site": d + (" (you)" if d == you else ""),
                   "authority": (auth.get(d) or {}).get("score"),
                   "est_monthly_visits_from_google": _round((overview.get(d) or {}).get("traffic")),
                   "keywords_ranked": (overview.get(d) or {}).get("keywords"),
                   "speed_score_mobile": speed.get(d),
                   "google_rating": maps.get(d, {}).get("rating"),
                   "google_reviews": maps.get(d, {}).get("reviews"),
                   "homepage_words": page.word_count if page else None,
                   "structured_data": sorted(set(page.structured_data.get("types", [])))[:6] if page else None}
            if d != you and page is None:
                row["note"] = "homepage could not be fetched"
            rows.append(row)
        measured = [k for k in ("authority", "est_monthly_visits_from_google", "keywords_ranked", "speed_score_mobile",
                                "google_reviews", "homepage_words")
                    if isinstance(rows[0].get(k), (int, float))
                    and any(isinstance(r.get(k), (int, float)) for r in rows[1:])]
        if not measured:
            return self.not_checked("comp.compare", "Couldn't get comparable data for the competitors (their "
                                                    "homepages couldn't be fetched and no authority, traffic or "
                                                    "review data was available)")
        behind = self._behind(rows)
        items = [FindingItem(None, {k: v for k, v in r.items() if v is not None}) for r in rows]
        sources = ["Crawl (homepages)"]
        if auth:
            sources.append(authority.source_label(None))
        if overview:
            sources.append("DataForSEO Labs (traffic estimates)")
        if speed:
            sources.append("PageSpeed Insights")
        if maps:
            sources.append(ctx.shared["local"].provider)
        if behind:
            items.insert(0, FindingItem(None, {"where_you_are_behind": behind}))
        status = Status.WARNING if len(behind) >= 2 else Status.PASS
        summary = (f"Behind the typical competitor on {', '.join(b.split(':')[0] for b in behind)}" if behind
                   else f"On par with or ahead of {', '.join(comps)} on the measures available")
        return CheckResult(spec=self.spec("comp.compare"), status=status, summary=summary, items=items,
                           affected=len(behind), sources=sources)

    @staticmethod
    def _behind(rows: list[dict]) -> list[str]:
        me, them = rows[0], rows[1:]
        out = []
        for key, label in (("authority", "authority score"), ("est_monthly_visits_from_google", "visits from Google"),
                           ("keywords_ranked", "keywords ranked"), ("speed_score_mobile", "mobile speed"),
                           ("google_reviews", "Google reviews"), ("google_rating", "Google rating"),
                           ("homepage_words", "homepage text")):
            vals = [r[key] for r in them if isinstance(r.get(key), (int, float))]
            mine = me.get(key)
            if not vals or not isinstance(mine, (int, float)):
                continue
            med = median(vals)
            margin = 0.2 if key == "google_rating" else 0.8 * med
            if (key == "google_rating" and mine < med - margin) or (key != "google_rating" and mine < margin):
                out.append(f"{label}: you {mine}, typical competitor {round(med, 1)}")
        return out

    async def _homepages(self, ctx, comps: list[str]) -> dict[str, PageData]:
        from app.crawler.robots import build_robots
        cfg = ctx.settings.crawl
        out: dict[str, PageData] = {}
        async with Fetcher(env().user_agent, HostRateLimiter(cfg.rate_limit_per_sec), timeout=cfg.timeout_s,
                           retries=1, max_bytes=cfg.max_html_bytes) as f:
            for d in comps:
                for origin in (f"https://www.{d}", f"https://{d}"):
                    try:
                        rr = await f.fetch(origin + "/robots.txt", max_bytes=256_000)
                        robots = build_robots(origin + "/robots.txt", rr.status, rr.text() if rr.status == 200 else "",
                                              rr.error)
                        if not robots.can_fetch(origin + "/", cfg.user_agent_token):
                            break
                        res = await f.fetch(origin + "/", html_only=True)
                    except Exception as e:
                        log.info("Competitor fetch failed for %s: %s", origin, e)
                        continue
                    if res.status == 200 and res.is_html:
                        p = PageData(url=origin + "/", final_url=res.final_url)
                        parse_page(p, res.text(), SiteScope(host_of(res.final_url or origin)))
                        out[d] = p
                        break
        return out

    async def _speed(self, ctx, you, comps, homes) -> dict[str, int]:
        if not ctx.integrations.get("pagespeed"):
            return {}
        from app.modules.m08_performance import _fetch_one
        from app.providers.pagespeed import PageSpeedClient
        client = PageSpeedClient(env().pagespeed_api_key)
        home = ctx.site.homepage
        urls = {you: home.final_url or home.url} if home else {}
        urls.update({d: (p.final_url or p.url) for d, p in homes.items()})
        res = await asyncio.gather(*(_fetch_one(client, u, "mobile", ctx.audit_id) for u in urls.values()),
                                   return_exceptions=True)
        return {d: r.score for d, r in zip(urls, res) if not isinstance(r, Exception) and r.score is not None}

    @staticmethod
    def _maps(ctx, domains) -> dict[str, dict]:
        from app.datalayer.local_data import _domain
        snap = ctx.shared.get("local")
        if not snap:
            return {}
        out = {}
        everyone = ([snap.listing] if snap.listing else []) + [li for rows in snap.maps.values() for li in rows]
        for li in everyone:
            d = _domain(li.website)
            if d in domains and d not in out and li.reviews_count is not None:
                out[d] = {"rating": li.rating, "reviews": li.reviews_count}
        return out

    # ------------------------------------------------------------------ keyword gap
    async def _keyword_gap(self, ctx, you, comps) -> CheckResult:
        if ctx.competitor_data is None:
            return self.not_checked("comp.keyword_gap", "Needs DataForSEO (add DATAFORSEO_LOGIN and "
                                                        "DATAFORSEO_PASSWORD); the Keyword Agent's AI topic comparison "
                                                        "covers this without it")
        if not comps:
            return self.not_applicable("comp.keyword_gap", "No competitors named in the audit form or found in "
                                                           "search results")
        rows: dict[str, dict] = {}
        try:
            for d in comps[:2]:
                for g in await ctx.competitor_data.keyword_gap(d, you, ctx.inputs.country, ctx.inputs.language):
                    k = g["keyword"].lower()
                    if k in rows:
                        rows[k]["competitors"].append(d)
                    else:
                        rows[k] = {**g, "competitors": [d]}
        except DataUnavailable as e:
            if not rows:
                return self.not_checked("comp.keyword_gap", str(e))
        top = sorted(rows.values(), key=lambda r: -(r.get("monthly_searches") or 0))[:25]
        if not top:
            return self.result("comp.keyword_gap", Status.PASS,
                               f"No searches where {', '.join(comps[:2])} rank in the top 10 and you don't",
                               sources=["DataForSEO Labs"])
        total = sum(r.get("monthly_searches") or 0 for r in top)
        items = [FindingItem(r.get("their_page"), {"search": r["keyword"], "monthly_searches": r.get("monthly_searches"),
                                                  "difficulty": r.get("difficulty"), "intent": r.get("intent"),
                                                  "who_ranks": ", ".join(r["competitors"]),
                                                  "their_position": r.get("their_position")})
                 for r in top]
        return CheckResult(spec=self.spec("comp.keyword_gap"), status=Status.WARNING,
                           summary=f"{len(rows)} searches competitors rank for and you don't; the top {len(top)} "
                                   f"add up to {total:,} searches a month",
                           items=items, affected=len(top), sources=["DataForSEO Labs (Google rankings, estimates)"])


def _round(x):
    return int(round(x)) if isinstance(x, (int, float)) else None
