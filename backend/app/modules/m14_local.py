"""Module 14: Local SEO & directory listings.

* Where the business shows on Google Maps for its main searches, measured from the business's own location, and
  who takes the top 3 spots instead.
* Local signals on the website: a visible address, a tap-to-call number, a link to (or embed of) the Maps listing,
  and the town named where Google looks first.
* Directory listings (citations): whether the business is listed on the main directories for its country, and
  whether a directory shows a different phone number from the website.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.crawler.parser import MAP_HOST
from app.modules.base import (
    AuditContext, Category, CheckModule, CheckResult, CheckSpec, FindingItem, Integration, Level, Need, Status,
)
from app.modules.local_common import NOT_LOCAL, is_local, site_nap, snapshot
from app.modules.m10_backlinks import NO_SEARCH
from app.modules.m17_geo import STREET, _phone_key, _street_key
from app.providers.search import SearchError

H, M, L = Level.HIGH, Level.MED, Level.LOW
DIRECTORIES = {
    "US": ["yelp.com", "bbb.org", "facebook.com", "yellowpages.com", "mapquest.com", "nextdoor.com"],
    "GB": ["yell.com", "facebook.com", "yelp.co.uk", "thomsonlocal.com", "freeindex.co.uk", "scoot.co.uk"],
    "IN": ["justdial.com", "indiamart.com", "sulekha.com", "facebook.com", "tradeindia.com", "yellowpages.in"],
    "CA": ["yelp.ca", "yellowpages.ca", "facebook.com", "bbb.org", "canada411.ca", "foursquare.com"],
    "AU": ["yellowpages.com.au", "truelocal.com.au", "yelp.com.au", "facebook.com", "hotfrog.com.au", "startlocal.com.au"],
}
COUNTRY_ALIASES = {"USA": "US", "UNITED STATES": "US", "UK": "GB", "UNITED KINGDOM": "GB", "INDIA": "IN",
                   "CANADA": "CA", "AUSTRALIA": "AU"}
DEFAULT_DIRS = ["facebook.com", "yelp.com", "foursquare.com", "hotfrog.com", "cylex.net", "brownbook.net"]
PHONE_RE = re.compile(r"(?:\+?\d[\d\s().-]{8,16}\d)")


def directories_for(country: str | None) -> list[str]:
    c = (country or "US").strip().upper()
    return DIRECTORIES.get(COUNTRY_ALIASES.get(c, c), DEFAULT_DIRS)


def on_domain(url: str, d: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == d or host.endswith("." + d)


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if len(w) > 1}


def names_business(text: str, name: str) -> bool:
    want = _words(name) - {"the", "and", "inc", "llc", "ltd", "co"}
    return bool(want) and len(want & _words(text)) >= max(1, round(0.75 * len(want)))


_CC = {"us", "ca", "uk", "gb", "au", "nz", "ie", "in", "za"}


def is_listing_for(url: str, title: str, name: str, country: str | None) -> bool:
    """A search hit is this business's listing only if its title or address names the business (a match in
    the snippet alone is often a different firm) and it isn't filed under another country (bbb.org/us/...)."""
    parts = [x for x in urlsplit(url).path.lower().split("/") if x]
    if not (names_business(title, name) or names_business(" ".join(parts).replace("-", " "), name)):
        return False
    want = {"uk": "gb"}.get((country or "").lower(), (country or "").lower())
    cc = next((x for x in parts[:2] if x in _CC), None)
    return not (want and cc and {"uk": "gb"}.get(cc, cc) != want)


class LocalSEO(CheckModule):
    key = "local_seo"
    number = 14
    name = "Local SEO & Directory Listings"
    category = Category.LOCAL
    needs = frozenset({Need.PAGES, Need.LINKS, Need.SITE_FACTS})
    integrations = frozenset({Integration.GBP, Integration.SEARCH})
    depends_on = ("gbp",)
    checks = (
        CheckSpec("local.map_rank", "Position on Google Maps for your main searches", H, H,
                  "Most local customers pick from the top 3 businesses Google shows on the map.",
                  "Strengthen the listing (categories, reviews, photos), match it to the website, and build local "
                  "links and directory listings."),
        CheckSpec("local.on_site", "Local signals on your website", M, L,
                  "A visible address, tap-to-call number and map link help customers and confirm your location "
                  "to Google.",
                  "Add the missing items to the footer or contact page."),
        CheckSpec("local.citations", "Directory listings", M, M,
                  "Consistent listings on the main directories back up your Google listing and bring customers.",
                  "Create the missing listings with the same name, address and phone as your website."),
    )

    async def run(self, ctx: AuditContext) -> list[CheckResult]:
        nap = site_nap(ctx)
        if not is_local(ctx, nap):
            return [self.not_applicable(c.id, NOT_LOCAL) for c in self.checks]
        snap = await snapshot(ctx)
        return [self._map_rank(snap), self._on_site(ctx, nap, snap), await self._citations(ctx, nap)]

    # ------------------------------------------------------------------ Maps positions
    def _map_rank(self, snap) -> CheckResult:
        if snap.error:
            return self.not_checked("local.map_rank", snap.error)
        if not snap.listing:
            return self.not_applicable("local.map_rank", "No Google Maps listing found (see Google Business Profile)")
        if snap.listing.lat is None:
            return self.not_checked("local.map_rank", "The listing has no map location to search from")
        if not snap.maps:
            return self.not_checked("local.map_rank", snap.maps_error or "No searches to check (add keywords to the "
                                                                         "audit form)")
        how = ("Google Maps positions from the business's location" if snap.exact_ranks else
               "Google Places search order around the business's location (close to, but not exactly, Maps order)")
        items, ranks = [], []
        for kw, rows in snap.maps.items():
            r = snap.my_rank(kw)
            ranks.append(r)
            items.append(FindingItem(None, {
                "search": kw, "your_position": r if r else f"not in the top {len(rows) or 20}",
                "top_3": [f"{x.rank}. {x.name}" + (f" ({x.rating:.1f}★, {x.reviews_count} reviews)"
                                                   if x.rating is not None else "") for x in rows[:3]]}))
        top3 = [r for r in ranks if r and r <= 3]
        listed = [r for r in ranks if r]
        if len(top3) == len(ranks):
            status, summary = Status.PASS, f"In the top 3 on Maps for all {len(ranks)} searches checked"
        elif listed:
            status = Status.WARNING
            summary = (f"In the top 3 for {len(top3)} of {len(ranks)} searches; "
                       + ", ".join(f"“{i.evidence['search']}”: {i.evidence['your_position']}" for i in items
                                   if not (isinstance(i.evidence['your_position'], int) and i.evidence['your_position'] <= 3)))
        else:
            status, summary = Status.FAIL, f"Not in the top {max(len(v) for v in snap.maps.values()) or 20} on Maps for any of {len(ranks)} searches"
        return CheckResult(spec=self.spec("local.map_rank"), status=status, summary=summary, items=items,
                           affected=len(ranks) - len(top3), total=len(ranks), sources=[f"{snap.provider}: {how}"])

    # ------------------------------------------------------------------ on-site signals
    def _on_site(self, ctx, nap, snap) -> CheckResult:
        pages = [p for p in ctx.site.html_pages() if p.is_ok]
        home = ctx.site.homepage
        contact = [p for p in pages if re.search(r"contact|location|visit|find-us|directions", urlsplit(p.url).path, re.I)]
        key_pages = [p for p in [home, *contact] if p]
        missing = []
        if not any(p.nap.get("address_element") or p.nap.get("text_streets")
                   or any(p.url in u for u in nap.streets.values()) for p in key_pages):
            missing.append({"label": "street address", "signal": "Street address on the homepage or contact page",
                            "fix": "Show the full address in the footer (it then appears on every page)."})
        if not any(p.nap.get("tel_links") for p in key_pages):
            missing.append({"label": "tap-to-call link", "signal": "Tap-to-call phone link",
                            "fix": 'Make the phone number a link: <a href="tel:+15551234567">(555) 123-4567</a>.'})
        maps_link = any(MAP_HOST.search(l.target) for p in key_pages for l in p.links if not l.internal)
        if not maps_link and not any(p.map_embeds for p in key_pages):
            missing.append({"label": "map link", "signal": "Link to your Google Maps listing or an embedded map",
                            "fix": "Add a 'Get directions' link to your Google Maps listing"
                                   + (f" ({snap.listing.maps_url})" if snap.listing and snap.listing.maps_url else "")
                                   + " or embed the map on the contact page."})
        city = (snap.listing.city if snap.listing else None) or nap.city
        if city and home:
            where = " ".join([home.title or "", home.meta_description or "",
                              " ".join(t for lvl, t in home.headings if lvl == 1)]).lower()
            if city.lower() not in where:
                missing.append({"label": f"{city} on the homepage",
                                "signal": f"Your town ({city}) in the homepage title, description or main heading",
                                "fix": f"Mention {city} where Google looks first, e.g. “… in {city}” in the page title."})
        checked = 4 if city and home else 3
        if not missing:
            return self.result("local.on_site", Status.PASS,
                               "Address, tap-to-call number, map link" + (" and town name" if checked == 4 else "")
                               + " are all on the site", sources=["Crawl"])
        url = (contact[0].url if contact else home.url if home else None)
        return CheckResult(spec=self.spec("local.on_site"), status=Status.WARNING,
                           summary=f"{len(missing)} of {checked} local signals missing: "
                                   + ", ".join(m["label"] for m in missing),
                           items=[FindingItem(url, {k: v for k, v in m.items() if k != "label"}) for m in missing], affected=len(missing), total=checked,
                           sources=["Crawl"])

    # ------------------------------------------------------------------ directories
    async def _citations(self, ctx, nap) -> CheckResult:
        if ctx.search is None:
            return self.not_checked("local.citations", NO_SEARCH)
        if not nap.name:
            return self.not_checked("local.citations", "No business name provided or detected")
        dirs = directories_for(ctx.inputs.country)
        site_phones = set(nap.phones)
        found, missing, wrong = [], [], []
        for d in dirs:
            try:
                resp = await ctx.search.search(f'"{nap.name}" site:{d}', count=5, country=ctx.inputs.country)
            except SearchError as e:
                return self.not_checked("local.citations", str(e))
            hit = next((r for r in resp.results if on_domain(r.url, d)
                        and is_listing_for(r.url, r.title or "", nap.name, ctx.inputs.country)), None)
            if not hit:
                missing.append(d)
                continue
            text = f"{hit.title} {hit.snippet or ''}"
            phones = {k for m in PHONE_RE.finditer(text) if (k := _phone_key(m.group(0)))}
            streets = {_street_key(m): m.group(0) for m in STREET.finditer(text)}
            row = {"directory": d, "listing": hit.url, "title": hit.title}
            problems = []
            if site_phones and phones and not (phones & site_phones):
                row["phone_shown"] = [f"({k[:3]}) {k[3:6]}-{k[6:]}" for k in sorted(phones)]
                problems.append("different phone number")
            if nap.streets and streets and not (set(streets) & set(nap.streets)):
                row["address_shown"] = sorted(streets.values())
                row["website_shows"] = [k.title() for k, _ in sorted(nap.streets.items(), key=lambda kv: -len(kv[1]))[:2]]
                problems.append("different address")
            if problems:
                row["problem"] = " and ".join(problems)
                row["fix"] = ("Update this listing to the " + " and ".join(p.split(" ", 1)[1] for p in problems)
                              + " on your website (or correct the website if the listing is right). If this "
                                "listing belongs to a different business with a similar name, ignore it.")
                wrong.append(row)
            else:
                found.append(row)
        items = ([FindingItem(r["listing"], r) for r in wrong]
                 + [FindingItem(None, {"directory": d, "problem": "no listing found",
                                       "fix": f"Create a listing on {d} with the same name, address and phone as "
                                              f"your website."}) for d in missing]
                 + [FindingItem(r["listing"], {**r, "problem": None}) for r in found])
        n = len(dirs)
        if wrong:
            status = Status.FAIL
        elif len(missing) >= n / 2:
            status = Status.WARNING
        else:
            status = Status.PASS if not missing else Status.WARNING
        summary = (f"Listed on {len(found) + len(wrong)} of {n} main directories"
                   + (f"; {len(wrong)} show a different phone number or address" if wrong else "")
                   + (f"; not found on {', '.join(missing)}" if missing else ""))
        return CheckResult(spec=self.spec("local.citations"), status=status, summary=summary, items=items,
                           affected=len(missing) + len(wrong), total=n,
                           sources=["Brave Search (directory pages found by name; phone and address read from the "
                                    "result snippet)"])
