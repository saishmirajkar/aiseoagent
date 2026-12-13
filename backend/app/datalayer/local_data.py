"""Local search data: the business's Google Maps listing (Business Profile), who ranks on Google Maps for a search
near the business, and its Google reviews.

Two providers, used in this order when configured:

* DataForSEO (DATAFORSEO_LOGIN / DATAFORSEO_PASSWORD): Business Data API (listing details incl. claimed status,
  owner description, photo count, categories), Google Maps SERP (real Maps positions from the business's own
  coordinates) and Google Reviews (newest reviews with owner replies). Pay-as-you-go, about 5 cents per audit.
* Google Places API (New) (GOOGLE_PLACES_API_KEY): listing details, Text Search biased to the business's location
  (close to, but not exactly, the Maps order) and up to 5 reviews without owner replies. Free tier covers normal use.

Everything is mapped to the same Listing / Review shape, and each value keeps its source so the report says
where it came from and what the provider could not tell us.
"""
from __future__ import annotations

import asyncio
import base64
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app import cache
from app.config import env, ssl_context
from app.datalayer.keyword_data import DFS, DataForSEO, DataUnavailable, location_name

PLACES = "https://places.googleapis.com/v1/places:searchText"
PLACES_FIELDS = ",".join("places." + f for f in (
    "id", "displayName", "formattedAddress", "addressComponents", "nationalPhoneNumber", "internationalPhoneNumber",
    "websiteUri", "rating", "userRatingCount", "primaryType", "primaryTypeDisplayName", "types", "regularOpeningHours",
    "businessStatus", "photos", "location", "googleMapsUri", "reviews", "editorialSummary"))
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


@dataclass
class Review:
    rating: float | None
    text: str
    date: str | None = None  # ISO date
    author: str | None = None
    reply: str | None = None
    reply_date: str | None = None


@dataclass
class Listing:
    name: str
    source: str
    place_id: str | None = None
    cid: str | None = None
    address: str | None = None
    city: str | None = None
    phone: str | None = None
    website: str | None = None
    category: str | None = None
    categories: list[str] = field(default_factory=list)  # all categories, primary first
    rating: float | None = None
    reviews_count: int | None = None
    lat: float | None = None
    lng: float | None = None
    claimed: bool | None = None  # None = provider can't tell
    hours: dict[str, str] | None = None  # day -> "9:00-17:00"; {} = listing has no hours; None = unknown
    photos: int | None = None
    photos_capped: bool = False  # Places returns at most 10 photos, so 10 means "10 or more"
    description: str | None = None  # owner-written description (DataForSEO only)
    status: str | None = None  # OPERATIONAL / CLOSED_TEMPORARILY / CLOSED_PERMANENTLY
    maps_url: str | None = None
    rank: int | None = None  # position in a Maps search
    reviews: list[Review] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, d: dict) -> Listing:
        d = dict(d)
        d["reviews"] = [Review(**r) for r in d.get("reviews") or []]
        return cls(**d)


class LocalProvider:
    name = ""
    exact_ranks = False  # True when ranks are Google Maps positions, not a search-order approximation
    has_replies = False  # True when reviews include the owner's replies

    async def find(self, query: str, country: str | None, lang: str | None,
                   near: tuple[float, float] | None = None) -> list[Listing]:
        raise NotImplementedError

    async def maps_search(self, keyword: str, lat: float, lng: float, country: str | None,
                          lang: str | None) -> list[Listing]:
        raise NotImplementedError

    async def reviews(self, listing: Listing, lang: str | None, depth: int = 40) -> list[Review]:
        raise NotImplementedError


def make_local_provider(transport: httpx.AsyncBaseTransport | None = None) -> LocalProvider | None:
    e = env()
    if e.dataforseo_login and e.dataforseo_password:
        return DataForSEOLocal(transport=transport)
    if e.google_places_api_key:
        return PlacesLocal(e.google_places_api_key, transport=transport)
    return None


NO_LOCAL_DATA = ("Google Maps data not configured: add the DATAFORSEO_LOGIN and DATAFORSEO_PASSWORD secrets "
                 "(most complete) or a GOOGLE_PLACES_API_KEY")


# ============================================================================ helpers
def _num(x: Any) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def _int(x: Any) -> int | None:
    v = _num(x)
    return int(v) if v is not None else None


def _date(s: Any) -> str | None:
    """'2024-03-01 10:22:11 +00:00' or '2024-03-01T10:22:11Z' -> '2024-03-01'."""
    if not isinstance(s, str):
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s)
    return m.group(1) if m else None


def _hm(t: dict | None) -> str:
    t = t or {}
    return f"{int(t.get('hour') or 0)}:{int(t.get('minute') or 0):02d}"


# ============================================================================ DataForSEO
class DataForSEOLocal(DataForSEO, LocalProvider):
    name = "DataForSEO (Google Maps data)"
    exact_ranks = True
    has_replies = True

    async def find(self, query, country, lang, near=None):
        loc, _ = location_name(country)
        task: dict[str, Any] = {"keyword": query[:700], "language_code": (lang or "en")[:2]}
        if near:
            task["location_coordinate"] = f"{near[0]:.6f},{near[1]:.6f}"
        else:
            task["location_name"] = loc
        res = await self._post("business_data/google/my_business_info/live", task, ttl=timedelta(days=3))
        out = []
        for block in res:
            for it in block.get("items") or []:
                out.append(dfs_listing(it, self.name))
        return out

    async def maps_search(self, keyword, lat, lng, country, lang):
        res = await self._post("serp/google/maps/live/advanced",
                               {"keyword": keyword[:700], "location_coordinate": f"{lat:.6f},{lng:.6f},14z",
                                "language_code": (lang or "en")[:2], "depth": 20}, ttl=timedelta(days=3))
        out = []
        for block in res:
            for it in block.get("items") or []:
                if it.get("type") in (None, "maps_search"):  # skip ads (maps_paid_item)
                    out.append(dfs_listing(it, self.name))
        return out

    async def reviews(self, listing, lang, depth=40):
        """Async task: post, then poll until ready (usually under a minute)."""
        ident = ({"place_id": listing.place_id} if listing.place_id else
                 {"cid": listing.cid} if listing.cid else {"keyword": listing.name})
        task = {**ident, "language_code": (lang or "en")[:2], "depth": depth, "sort_by": "newest"}
        if "keyword" in task:
            task["location_name"] = location_name(None)[0]
        key = cache.cache_key("dfs-reviews-v1", task)
        hit = await asyncio.to_thread(cache.get, "dataforseo", key)
        if hit is not None:
            return [Review(**r) for r in hit]
        auth = base64.b64encode(f"{self.login}:{self.password}".encode()).decode()
        async with httpx.AsyncClient(verify=ssl_context(), timeout=60, transport=self.transport,
                                     headers={"Authorization": f"Basic {auth}"}) as c:
            r = await c.post(f"{DFS}/business_data/google/reviews/task_post", json=[task])
            if r.status_code in (401, 403):
                raise DataUnavailable("DataForSEO rejected the credentials")
            r.raise_for_status()
            t = (r.json().get("tasks") or [{}])[0]
            if t.get("status_code") not in (20000, 20100) or not t.get("id"):
                raise DataUnavailable(f"DataForSEO: {t.get('status_message') or 'could not start the reviews task'}")
            tid = t["id"]
            for attempt in range(36):  # up to ~3 minutes
                await asyncio.sleep(2 if attempt < 5 else 5)
                g = await c.get(f"{DFS}/business_data/google/reviews/task_get/{tid}")
                g.raise_for_status()
                gt = (g.json().get("tasks") or [{}])[0]
                if gt.get("status_code") == 20000:
                    items = []
                    for block in gt.get("result") or []:
                        items += block.get("items") or []
                    out = [dfs_review(i) for i in items]
                    await asyncio.to_thread(cache.put, "dataforseo", key, [asdict(x) for x in out], timedelta(days=3))
                    return out
                if gt.get("status_code") not in (40601, 40602, 20100):  # in queue / handed over / created
                    raise DataUnavailable(f"DataForSEO: {gt.get('status_message') or 'reviews task failed'}")
        raise DataUnavailable("DataForSEO: the reviews task did not finish in time")


def dfs_listing(it: dict, source: str) -> Listing:
    addr = it.get("address_info") or {}
    rating = it.get("rating") or {}
    cats = [c for c in [it.get("category")] + list(it.get("additional_categories") or []) if c]
    hours = None  # unknown (Maps search results don't carry hours)
    if "work_time" in it:
        hours = {}
        wt = (it.get("work_time") or {}).get("work_hours") or {}
        for day, spans in (wt.get("timetable") or {}).items():
            if spans:
                hours[day] = ", ".join(f"{_hm(s.get('open'))}-{_hm(s.get('close'))}" for s in spans)
    phone = it.get("phone")
    if not phone:
        for ci in it.get("contact_info") or []:
            if ci.get("type") == "telephone" and ci.get("value"):
                phone = ci["value"]
                break
    status = None
    cur = ((it.get("work_time") or {}).get("work_hours") or {}).get("current_status")
    if cur in ("closed_forever", "permanently_closed"):
        status = "CLOSED_PERMANENTLY"
    elif cur == "temporarily_closed":
        status = "CLOSED_TEMPORARILY"
    elif it.get("title"):
        status = "OPERATIONAL"
    return Listing(
        name=it.get("title") or "", source=source, place_id=it.get("place_id"), cid=str(it["cid"]) if it.get("cid") else None,
        address=it.get("address"), city=addr.get("city"), phone=phone, website=it.get("url") or it.get("domain"),
        category=it.get("category"), categories=cats, rating=_num(rating.get("value")),
        reviews_count=_int(rating.get("votes_count")), lat=_num(it.get("latitude")), lng=_num(it.get("longitude")),
        claimed=it.get("is_claimed") if isinstance(it.get("is_claimed"), bool) else None, hours=hours,
        photos=_int(it.get("total_photos")), description=it.get("description") or None, status=status,
        maps_url=it.get("check_url") or (f"https://maps.google.com/?cid={it['cid']}" if it.get("cid") else None),
        rank=_int(it.get("rank_group")))


def dfs_review(i: dict) -> Review:
    return Review(rating=_num((i.get("rating") or {}).get("value")),
                  text=(i.get("review_text") or i.get("original_review_text") or "").strip(),
                  date=_date(i.get("timestamp")), author=i.get("profile_name"),
                  reply=(i.get("owner_answer") or None), reply_date=_date(i.get("owner_timestamp")))


# ============================================================================ Google Places (New)
class PlacesLocal(LocalProvider):
    name = "Google Places API"
    exact_ranks = False
    has_replies = False

    def __init__(self, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key, self.transport = api_key, transport

    async def _search(self, body: dict) -> list[dict]:
        key = cache.cache_key("places-v1", body)
        hit = await asyncio.to_thread(cache.get, "places", key)
        if hit is not None:
            return hit
        async with httpx.AsyncClient(verify=ssl_context(), timeout=30, transport=self.transport) as c:
            r = await c.post(PLACES, json=body, headers={"X-Goog-Api-Key": self.api_key,
                                                         "X-Goog-FieldMask": PLACES_FIELDS})
        if r.status_code in (400, 401, 403):
            msg = ""
            try:
                msg = (r.json().get("error") or {}).get("message", "")
            except ValueError:
                pass
            hint = (" (check the GOOGLE_PLACES_API_KEY value)" if "not valid" in msg.lower() else
                    " (enable 'Places API (New)' for this key in Google Cloud)")
            raise DataUnavailable("Google Places API refused the request" + (f": {msg[:200]}" if msg else "") + hint)
        r.raise_for_status()
        places = r.json().get("places") or []
        await asyncio.to_thread(cache.put, "places", key, places, timedelta(days=3))
        return places

    async def find(self, query, country, lang, near=None):
        body: dict[str, Any] = {"textQuery": query[:300], "languageCode": (lang or "en")[:2], "pageSize": 5}
        if country and len(country.strip()) == 2:
            body["regionCode"] = country.strip().upper()
        if near:
            body["locationBias"] = {"circle": {"center": {"latitude": near[0], "longitude": near[1]}, "radius": 20000.0}}
        return [places_listing(p, self.name) for p in await self._search(body)]

    async def maps_search(self, keyword, lat, lng, country, lang):
        body = {"textQuery": keyword[:300], "languageCode": (lang or "en")[:2], "pageSize": 20,
                "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": 15000.0}}}
        out = [places_listing(p, self.name) for p in await self._search(body)]
        for i, li in enumerate(out, 1):
            li.rank = i
        return out

    async def reviews(self, listing, lang, depth=40):
        return listing.reviews  # Places returns up to 5 with the listing itself


def places_listing(p: dict, source: str) -> Listing:
    city = None
    for comp in p.get("addressComponents") or []:
        if "locality" in (comp.get("types") or []):
            city = comp.get("longText")
    hours = None
    if "regularOpeningHours" in p:
        hours = {}
        for per in (p.get("regularOpeningHours") or {}).get("periods") or []:
            o, c = per.get("open") or {}, per.get("close") or {}
            day = DAYS[(int(o.get("day", 0)) - 1) % 7]  # Places: 0 = Sunday
            span = f"{_hm(o)}-{_hm(c) if c else '24h'}"
            hours[day] = f"{hours[day]}, {span}" if day in hours else span
    elif p.get("businessStatus"):
        hours = {}
    photos = p.get("photos")
    loc = p.get("location") or {}
    reviews = []
    for r in p.get("reviews") or []:
        reviews.append(Review(rating=_num(r.get("rating")),
                              text=((r.get("originalText") or r.get("text") or {}).get("text") or "").strip(),
                              date=_date(r.get("publishTime")),
                              author=(r.get("authorAttribution") or {}).get("displayName")))
    prim = (p.get("primaryTypeDisplayName") or {}).get("text")
    return Listing(
        name=(p.get("displayName") or {}).get("text") or "", source=source, place_id=p.get("id"),
        address=p.get("formattedAddress"), city=city,
        phone=p.get("nationalPhoneNumber") or p.get("internationalPhoneNumber"), website=p.get("websiteUri"),
        category=prim, categories=[prim] if prim else [], rating=_num(p.get("rating")),
        reviews_count=_int(p.get("userRatingCount")) if p.get("userRatingCount") is not None else (0 if p.get("id") else None),
        lat=_num(loc.get("latitude")), lng=_num(loc.get("longitude")), hours=hours,
        photos=len(photos) if photos is not None else 0, photos_capped=bool(photos) and len(photos) >= 10,
        status=p.get("businessStatus"), maps_url=p.get("googleMapsUri"), reviews=reviews)


# ============================================================================ matching
_STOP = {"the", "and", "of", "llc", "inc", "ltd", "co", "company", "corp", "corporation", "pvt", "private", "limited",
         "group", "&"}


def _tokens(s: str | None) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in _STOP}


def _domain(u: str | None) -> str:
    from app.crawler.urls import host_of
    from app.datalayer.backlinks import registered
    if not u:
        return ""
    if "://" not in u:
        u = "https://" + u
    return registered(host_of(u) or "")


def _phone_digits(s: str | None) -> str:
    d = re.sub(r"\D", "", s or "")
    return d[-10:] if len(d) >= 10 else ""


def match_score(li: Listing, *, domain: str, name: str | None, phones: set[str]) -> float:
    """How sure we are a listing is this business: website domain or phone match is decisive, a name match alone
    needs most of the name's words."""
    score = 0.0
    if domain and _domain(li.website) == domain:
        score += 1.0
    if phones and _phone_digits(li.phone) in phones:
        score += 0.8
    a, b = _tokens(name), _tokens(li.name)
    if a and b:
        score += 0.6 * len(a & b) / len(a)
    return score


def pick_listing(listings: list[Listing], *, domain: str, name: str | None, phones: set[str]) -> Listing | None:
    best, best_s = None, 0.0
    for li in listings:
        s = match_score(li, domain=domain, name=name, phones=phones)
        if s > best_s:
            best, best_s = li, s
    return best if best_s >= 0.45 else None


def is_same(li: Listing, me: Listing) -> bool:
    if me.place_id and li.place_id:
        return me.place_id == li.place_id
    if me.cid and li.cid:
        return me.cid == li.cid
    return bool(_tokens(li.name) == _tokens(me.name) and (_phone_digits(li.phone) == _phone_digits(me.phone)))


def review_age_days(r: Review, today: datetime | None = None) -> int | None:
    if not r.date:
        return None
    today = today or datetime.now(timezone.utc)
    try:
        d = datetime.fromisoformat(r.date).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return max(0, (today - d).days)
