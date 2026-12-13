"""Measured keyword data: DataForSEO (volume, difficulty, intent) and Google Search Console (clicks,
impressions, position). Every value carries its source so the report can tell measured data from AI estimates.

DataForSEO needs DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD. Search Console needs GSC_SERVICE_ACCOUNT_JSON (a Google
Cloud service-account key whose client_email has been added as a user on the Search Console property) and, when
the property can't be found automatically, GSC_PROPERTY ("sc-domain:example.com" or "https://www.example.com/").
"""
from __future__ import annotations

import asyncio
import base64
import json
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app import cache
from app.config import env, ssl_context

DFS = "https://api.dataforseo.com/v3"
COUNTRIES = {"US": "United States", "USA": "United States", "GB": "United Kingdom", "UK": "United Kingdom",
             "IN": "India", "CA": "Canada", "AU": "Australia", "NZ": "New Zealand", "IE": "Ireland",
             "DE": "Germany", "FR": "France", "ES": "Spain", "IT": "Italy", "NL": "Netherlands", "AE": "United Arab Emirates",
             "SG": "Singapore", "ZA": "South Africa", "MX": "Mexico", "BR": "Brazil"}


class DataUnavailable(Exception):
    pass


def location_name(country: str | None) -> tuple[str, bool]:
    """DataForSEO location and whether it was assumed (no country given)."""
    if not country:
        return "United States", True
    c = country.strip()
    return COUNTRIES.get(c.upper(), c), False


# ============================================================================ DataForSEO
class DataForSEO:
    source = "DataForSEO (Google Ads data)"

    def __init__(self, login: str | None = None, password: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        e = env()
        self.login, self.password = login or e.dataforseo_login, password or e.dataforseo_password
        if not (self.login and self.password):
            raise DataUnavailable("DataForSEO credentials not configured (DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD)")
        self.transport = transport

    async def _post(self, path: str, task: dict, ttl: timedelta = timedelta(days=30)) -> list[dict]:
        key = cache.cache_key("dfs-v1", path, task)
        hit = await asyncio.to_thread(cache.get, "dataforseo", key)
        if hit is not None:
            return hit
        auth = base64.b64encode(f"{self.login}:{self.password}".encode()).decode()
        async with httpx.AsyncClient(verify=ssl_context(), timeout=60, transport=self.transport,
                                     headers={"Authorization": f"Basic {auth}"}) as c:
            r = await c.post(f"{DFS}/{path}", json=[task])
        if r.status_code in (401, 403):
            raise DataUnavailable("DataForSEO rejected the credentials")
        r.raise_for_status()
        body = r.json()
        tasks = body.get("tasks") or []
        if not tasks or tasks[0].get("status_code") != 20000:
            msg = (tasks[0].get("status_message") if tasks else body.get("status_message")) or "unknown error"
            raise DataUnavailable(f"DataForSEO: {msg}")
        result = tasks[0].get("result") or []
        await asyncio.to_thread(cache.put, "dataforseo", key, result, ttl)
        return result

    async def search_volume(self, keywords: list[str], country: str | None, lang: str | None) -> dict[str, dict]:
        loc, _ = location_name(country)
        res = await self._post("keywords_data/google_ads/search_volume/live",
                               {"keywords": keywords[:1000], "location_name": loc, "language_code": (lang or "en")[:2]})
        return {str(r["keyword"]).lower(): {"monthly_searches": r.get("search_volume"), "cpc": r.get("cpc"),
                                            "competition": r.get("competition")} for r in res if r.get("keyword")}

    async def difficulty(self, keywords: list[str], country: str | None, lang: str | None) -> dict[str, int]:
        loc, _ = location_name(country)
        res = await self._post("dataforseo_labs/google/bulk_keyword_difficulty/live",
                               {"keywords": keywords[:1000], "location_name": loc, "language_code": (lang or "en")[:2]})
        return {str(i["keyword"]).lower(): i.get("keyword_difficulty")
                for r in res for i in (r.get("items") or []) if i.get("keyword")}

    async def intent(self, keywords: list[str], lang: str | None) -> dict[str, str]:
        res = await self._post("dataforseo_labs/google/search_intent/live",
                               {"keywords": keywords[:1000], "language_code": (lang or "en")[:2]})
        return {str(i["keyword"]).lower(): (i.get("keyword_intent") or {}).get("label")
                for r in res for i in (r.get("items") or []) if i.get("keyword")}


# ============================================================================ Search Console
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
GSC_API = "https://www.googleapis.com/webmasters/v3"


@dataclass
class SearchConsoleData:
    property: str
    start: str
    end: str
    queries: dict[str, dict] = field(default_factory=dict)   # query -> clicks, impressions, ctr, position
    pages: dict[str, list[dict]] = field(default_factory=dict)  # page -> top queries
    source: str = "Google Search Console (last 90 days)"


def _jwt(sa: dict, now: int | None = None) -> str:
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    now = now or int(time.time())
    b64 = lambda d: base64.urlsafe_b64encode(json.dumps(d, separators=(",", ":")).encode()).rstrip(b"=").decode()
    head = b64({"alg": "RS256", "typ": "JWT"})
    claims = b64({"iss": sa["client_email"], "scope": GSC_SCOPE, "aud": sa.get("token_uri") or
                  "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600})
    key = serialization.load_pem_private_key(sa["private_key"].encode(), password=None)
    sig = key.sign(f"{head}.{claims}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{claims}.{base64.urlsafe_b64encode(sig).rstrip(b'=').decode()}"


def pick_property(sites: list[dict], host: str) -> str | None:
    """sc-domain:example.com wins, then a URL-prefix property for the same host (any scheme, www or not)."""
    bare = host.lower().removeprefix("www.")
    usable = [s["siteUrl"] for s in sites if s.get("permissionLevel") != "siteUnverifiedUser"]
    for u in usable:
        if u.lower() == f"sc-domain:{bare}":
            return u
    for u in usable:
        h = (urlsplit(u).hostname or "").lower().removeprefix("www.")
        if h == bare:
            return u
    return None


class SearchConsole:
    def __init__(self, service_account_json: str | None = None, transport: httpx.AsyncBaseTransport | None = None):
        raw = service_account_json or env().gsc_service_account_json
        if not raw:
            raise DataUnavailable("Search Console not connected (add GSC_SERVICE_ACCOUNT_JSON)")
        try:
            self.sa = json.loads(raw)
            self.sa["client_email"], self.sa["private_key"]
        except (ValueError, KeyError) as e:
            raise DataUnavailable("GSC_SERVICE_ACCOUNT_JSON is not a valid service-account key") from e
        self.transport = transport

    async def _client(self) -> httpx.AsyncClient:
        async with httpx.AsyncClient(verify=ssl_context(), timeout=30, transport=self.transport) as c:
            r = await c.post(self.sa.get("token_uri") or "https://oauth2.googleapis.com/token",
                             data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                                   "assertion": _jwt(self.sa)})
        if r.status_code != 200:
            raise DataUnavailable(f"Search Console sign-in failed (HTTP {r.status_code})")
        token = r.json()["access_token"]
        return httpx.AsyncClient(verify=ssl_context(), timeout=60, transport=self.transport,
                                 headers={"Authorization": f"Bearer {token}"})

    async def fetch(self, host: str, days: int = 90, rows: int = 5000) -> SearchConsoleData:
        end = date.today() - timedelta(days=3)  # GSC data lags ~2-3 days
        start = end - timedelta(days=days)
        prop = env().gsc_property
        async with await self._client() as c:
            if not prop:
                r = await c.get(f"{GSC_API}/sites")
                r.raise_for_status()
                prop = pick_property(r.json().get("siteEntry") or [], host)
                if not prop:
                    raise DataUnavailable(f"No Search Console property for {host} is shared with "
                                          f"{self.sa['client_email']} (add it as a user, or set GSC_PROPERTY)")
            key = cache.cache_key("gsc-v1", prop, str(start), str(end), rows)
            hit = await asyncio.to_thread(cache.get, "gsc", key)
            if hit is None:
                r = await c.post(f"{GSC_API}/sites/{quote(prop, safe='')}/searchAnalytics/query",
                                 json={"startDate": str(start), "endDate": str(end), "dimensions": ["query", "page"],
                                       "rowLimit": rows, "dataState": "final"})
                if r.status_code == 403:
                    raise DataUnavailable(f"The service account has no access to {prop} in Search Console")
                r.raise_for_status()
                hit = r.json().get("rows") or []
                await asyncio.to_thread(cache.put, "gsc", key, hit, timedelta(days=1))
        return aggregate(prop, str(start), str(end), hit)


def aggregate(prop: str, start: str, end: str, rows: list[dict]) -> SearchConsoleData:
    out = SearchConsoleData(property=prop, start=start, end=end)
    acc: dict[str, dict[str, float]] = {}
    for row in rows:
        q, page = (row.get("keys") or [None, None])[:2]
        if not q:
            continue
        clicks, imp, pos = row.get("clicks", 0), row.get("impressions", 0), row.get("position", 0)
        a = acc.setdefault(q.lower(), {"clicks": 0, "impressions": 0, "_pos": 0.0})
        a["clicks"] += clicks
        a["impressions"] += imp
        a["_pos"] += pos * imp
        if page:
            out.pages.setdefault(page, []).append({"query": q, "clicks": clicks, "impressions": imp,
                                                   "position": round(pos, 1)})
    for q, a in acc.items():
        out.queries[q] = {"clicks": int(a["clicks"]), "impressions": int(a["impressions"]),
                          "position": round(a["_pos"] / a["impressions"], 1) if a["impressions"] else None,
                          "ctr": round(a["clicks"] / a["impressions"], 3) if a["impressions"] else None}
    for page in out.pages:
        out.pages[page].sort(key=lambda x: (-x["clicks"], -x["impressions"]))
        out.pages[page] = out.pages[page][:10]
    return out


def keyword_row(url: str, row: dict[str, Any], vol: dict | None, diff: Any, diff_source: str | None,
                intent: str | None, gsc: SearchConsoleData | None) -> dict[str, Any]:
    """One keyword-table row with a source next to every number."""
    kw = (row.get("primary_keyword") or "").lower()
    out: dict[str, Any] = {"url": url, "keyword": row.get("primary_keyword"), "cluster": row.get("cluster")}
    out["intent"] = intent or row.get("intent")
    out["intent_source"] = "DataForSEO" if intent else "AI judgement"
    if vol and vol.get("monthly_searches") is not None:
        out["monthly_searches"], out["volume_source"] = vol["monthly_searches"], vol.get("source")
    elif vol and vol.get("relative_interest") is not None:
        out["relative_interest"], out["volume_source"] = vol["relative_interest"], vol.get("source")
    if diff is not None:
        out["difficulty"], out["difficulty_source"] = diff, diff_source
    if gsc is not None:
        q = gsc.queries.get(kw)
        if q:
            out.update({"gsc_clicks": q["clicks"], "gsc_impressions": q["impressions"], "gsc_position": q["position"]})
        top = (gsc.pages.get(url) or [])[:3]
        if top:
            out["gsc_top_queries"] = [t["query"] for t in top]
    measured = any(k in out for k in ("monthly_searches", "gsc_impressions", "gsc_top_queries"))
    out["data"] = "Measured" if measured else "AI estimate (no search data)"
    return out
