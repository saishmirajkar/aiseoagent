"""Competitor data from DataForSEO: Google's real first page for a keyword, the domains that compete with a site
across its rankings, each domain's estimated organic traffic, and the keywords a competitor ranks for that the
site doesn't (the measured keyword gap). Without DataForSEO the competitor agent falls back to Brave Search
results, which are labelled as Brave (not Google) positions.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.config import env
from app.datalayer.keyword_data import DataForSEO, location_name


def _g(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


class CompetitorData(DataForSEO):
    source = "DataForSEO (Google results and Labs estimates)"

    async def serp_top(self, keyword: str, country: str | None, lang: str | None, depth: int = 10) -> list[dict]:
        loc, _ = location_name(country)
        res = await self._post("serp/google/organic/live/regular",
                               {"keyword": keyword[:700], "location_name": loc, "language_code": (lang or "en")[:2],
                                "depth": depth}, ttl=timedelta(days=7))
        out = []
        for block in res:
            for it in block.get("items") or []:
                if it.get("type") == "organic":
                    out.append({"rank": it.get("rank_group"), "domain": it.get("domain"), "url": it.get("url"),
                                "title": it.get("title")})
        return out

    async def competitors(self, domain: str, country: str | None, lang: str | None, limit: int = 10) -> list[dict]:
        loc, _ = location_name(country)
        res = await self._post("dataforseo_labs/google/competitors_domain/live",
                               {"target": domain, "location_name": loc, "language_code": (lang or "en")[:2],
                                "limit": limit + 1, "exclude_top_domains": True}, ttl=timedelta(days=14))
        out = []
        for block in res:
            for it in block.get("items") or []:
                if it.get("domain") and it["domain"] != domain:
                    out.append({"domain": it["domain"], "shared_keywords": it.get("intersections"),
                                "avg_position": it.get("avg_position"),
                                "traffic": _g(it, "full_domain_metrics", "organic", "etv"),
                                "keywords": _g(it, "full_domain_metrics", "organic", "count")})
        return out[:limit]

    async def overview(self, domain: str, country: str | None, lang: str | None) -> dict | None:
        loc, _ = location_name(country)
        res = await self._post("dataforseo_labs/google/domain_rank_overview/live",
                               {"target": domain, "location_name": loc, "language_code": (lang or "en")[:2]},
                               ttl=timedelta(days=14))
        for block in res:
            for it in block.get("items") or []:
                org = _g(it, "metrics", "organic") or {}
                return {"traffic": org.get("etv"), "keywords": org.get("count"),
                        "top3": (org.get("pos_1") or 0) + (org.get("pos_2_3") or 0),
                        "top10": (org.get("pos_1") or 0) + (org.get("pos_2_3") or 0) + (org.get("pos_4_10") or 0)}
        return {"traffic": 0, "keywords": 0, "top3": 0, "top10": 0}

    async def keyword_gap(self, competitor: str, you: str, country: str | None, lang: str | None,
                          limit: int = 30) -> list[dict]:
        """Keywords the competitor ranks for in Google's top 10 and you don't rank for at all, biggest first."""
        loc, _ = location_name(country)
        res = await self._post("dataforseo_labs/google/domain_intersection/live",
                               {"target1": competitor, "target2": you, "intersections": False,
                                "location_name": loc, "language_code": (lang or "en")[:2], "limit": limit,
                                "filters": [["first_domain_serp_element.rank_group", "<=", 10]],
                                "order_by": ["keyword_data.keyword_info.search_volume,desc"]}, ttl=timedelta(days=14))
        out = []
        for block in res:
            for it in block.get("items") or []:
                kd = it.get("keyword_data") or {}
                if not kd.get("keyword"):
                    continue
                out.append({"keyword": kd["keyword"], "monthly_searches": _g(kd, "keyword_info", "search_volume"),
                            "difficulty": _g(kd, "keyword_properties", "keyword_difficulty"),
                            "intent": _g(kd, "search_intent_info", "main_intent"),
                            "their_position": _g(it, "first_domain_serp_element", "rank_group"),
                            "their_page": _g(it, "first_domain_serp_element", "url")})
        return out


def make_competitor_data() -> CompetitorData | None:
    e = env()
    return CompetitorData() if e.dataforseo_login and e.dataforseo_password else None
