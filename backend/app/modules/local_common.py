"""Shared by the Google Business Profile, Local SEO and Reviews agents: what the website says about the business
(name, phone numbers, street addresses, city) and one Google Maps snapshot per audit (the business's listing and
who shows on Maps for its main searches near it), fetched once and reused by all three agents."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.datalayer.keyword_data import DataUnavailable
from app.datalayer.local_data import NO_LOCAL_DATA, Listing, is_same, match_score, pick_listing
from app.modules.base import AuditContext
from app.modules.m17_geo import STREET, _phone_key, _street_key, nap_values

log = logging.getLogger(__name__)
NOT_LOCAL = ("No street address or phone number found on the site or in the audit details, so this looks like an "
             "online-only business (add the address in the audit form if it serves customers locally)")
MAPS_KEYWORDS = 3


@dataclass
class SiteNap:
    name: str | None
    domain: str
    phones: dict[str, list[str]]  # 10-digit key -> pages
    streets: dict[str, list[str]]  # normalised street -> pages
    address_text: str | None  # best full address string for search queries
    city: str | None


@dataclass
class LocalSnapshot:
    provider: str | None = None
    exact_ranks: bool = False
    has_replies: bool = False
    listing: Listing | None = None
    queries: list[str] = field(default_factory=list)
    candidates: list[Listing] = field(default_factory=list)
    error: str | None = None
    maps: dict[str, list[Listing]] = field(default_factory=dict)  # keyword -> results in order
    maps_error: str | None = None

    def my_rank(self, keyword: str) -> int | None:
        if not self.listing:
            return None
        for li in self.maps.get(keyword, []):
            if is_same(li, self.listing) or match_score(li, domain=_dom(self.listing.website), name=self.listing.name,
                                                       phones=set()) >= 1.4:
                return li.rank
        return None

    def competitors(self, keyword: str | None = None, n: int = 5) -> list[Listing]:
        """Top Maps results other than the business, for one keyword or the first that has results."""
        kws = [keyword] if keyword else list(self.maps)
        for kw in kws:
            rows = [li for li in self.maps.get(kw, []) if not (self.listing and is_same(li, self.listing))]
            if rows:
                return rows[:n]
        return []


def _dom(u: str | None) -> str:
    from app.datalayer.local_data import _domain
    return _domain(u)


def site_nap(ctx: AuditContext) -> SiteNap:
    from app.datalayer.backlinks import registered
    from app.modules.m09_schema import site_name
    vals = nap_values(ctx.site.html_pages())
    phones, streets = dict(vals["phone"]), dict(vals["address"])
    if ctx.inputs.phone and (k := _phone_key(ctx.inputs.phone)):
        phones.setdefault(k, [])
    addr_text = ctx.inputs.address
    if addr_text:
        for m in STREET.finditer(addr_text):
            streets.setdefault(_street_key(m), [])
    city = None
    for p in ctx.site.html_pages():
        sch = (p.nap or {}).get("schema") or {}
        a = sch.get("address")
        if isinstance(a, dict):
            city = city or (a.get("addressLocality") if isinstance(a.get("addressLocality"), str) else None)
            if not addr_text:
                addr_text = ", ".join(str(a.get(k)) for k in ("streetAddress", "addressLocality", "addressRegion",
                                                              "postalCode") if a.get(k)) or None
        elif isinstance(a, str) and not addr_text:
            addr_text = a
        if not addr_text and (p.nap or {}).get("address_element"):
            addr_text = p.nap["address_element"][:160]
    if not addr_text and streets:
        addr_text = max(streets.items(), key=lambda kv: len(kv[1]))[0].title()
    name = ctx.inputs.business_name or _schema_name(ctx) or site_name(ctx.site, ctx)
    return SiteNap(name=name, domain=registered(ctx.site.facts.host), phones=phones, streets=streets,
                   address_text=addr_text, city=city)


def _schema_name(ctx: AuditContext) -> str | None:
    home = ctx.site.homepage
    n = ((home.nap if home else {}) or {}).get("schema", {}).get("name") if home else None
    return n if isinstance(n, str) and n.strip() else None


def is_local(ctx: AuditContext, nap: SiteNap | None = None) -> bool:
    from app.modules.m09_schema import looks_local
    nap = nap or site_nap(ctx)
    return looks_local(ctx.site, ctx) or bool(nap.streets)


def street_of(address: str | None) -> str | None:
    m = STREET.search(address or "")
    return _street_key(m) if m else None


def phone_of(phone: str | None) -> str | None:
    return _phone_key(phone or "")


def maps_keywords(ctx: AuditContext, listing: Listing | None) -> list[str]:
    out: list[str] = []
    if listing and listing.category:
        out.append(listing.category.lower())
    out += [k.lower() for k in ctx.inputs.keywords]
    kmap = ctx.shared.get("keyword_map") or {}
    home = ctx.site.homepage
    rows = sorted(kmap.values(), key=lambda r: (r.get("url") != (home.url if home else None)))
    out += [str(r.get("primary_keyword")).lower() for r in rows if r.get("primary_keyword")]
    seen, uniq = set(), []
    for k in out:
        k = re.sub(r"\s+", " ", k).strip()
        if k and k not in seen:
            seen.add(k)
            uniq.append(k)
    return uniq[:MAPS_KEYWORDS]


async def snapshot(ctx: AuditContext) -> LocalSnapshot:
    """Find the business's Maps listing and run the Maps searches, once per audit."""
    if "local" in ctx.shared:
        return ctx.shared["local"]
    snap = LocalSnapshot()
    ctx.shared["local"] = snap
    if ctx.local is None:
        snap.error = NO_LOCAL_DATA
        return snap
    snap.provider, snap.exact_ranks, snap.has_replies = ctx.local.name, ctx.local.exact_ranks, ctx.local.has_replies
    nap = site_nap(ctx)
    if not nap.name:
        snap.error = "No business name provided or detected (add it in the audit form)"
        return snap
    queries = [f"{nap.name} {nap.address_text}" if nap.address_text else None, nap.name]
    if nap.city and nap.city.lower() not in nap.name.lower():
        queries.append(f"{nap.name} {nap.city}")
    try:
        for q in [q for q in queries if q]:
            snap.queries.append(q)
            found = await ctx.local.find(q, ctx.inputs.country, ctx.inputs.language)
            snap.candidates += found
            snap.listing = pick_listing(found, domain=nap.domain, name=nap.name, phones=set(nap.phones))
            if snap.listing:
                break
    except DataUnavailable as e:
        snap.error = str(e)
        return snap
    except Exception as e:  # network or provider error: report, don't fail the audit
        log.warning("Local listing lookup failed: %s", e)
        snap.error = f"Google Maps lookup failed: {type(e).__name__}: {e}"[:300]
        return snap
    li = snap.listing
    if li and li.lat is not None and li.lng is not None:
        try:
            for kw in maps_keywords(ctx, li):
                snap.maps[kw] = await ctx.local.maps_search(kw, li.lat, li.lng, ctx.inputs.country, ctx.inputs.language)
        except Exception as e:
            log.warning("Maps search failed: %s", e)
            snap.maps_error = str(e)[:300]
    return snap
