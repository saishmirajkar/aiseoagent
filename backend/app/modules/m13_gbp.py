"""Module 13: Google Business Profile, the listing people see on Google Maps and in the map box of Google results.

Finds the business's listing (by name and address, confirmed by website domain or phone number), then checks that
it is open, claimed, links to the website, shows the same phone and address as the website, uses the categories
businesses that rank near it use, and has opening hours, photos and a description. A missing owner description
gets an AI draft built from the website (for the owner to paste in; nothing is changed on Google).
"""
from __future__ import annotations

from collections import Counter

from app.llm.client import LLMError, STR, obj
from app.modules.base import (
    AuditContext, Category, CheckModule, CheckResult, CheckSpec, FindingItem, Integration, Level, Need, Status,
)
from app.modules.local_common import NOT_LOCAL, is_local, phone_of, site_nap, snapshot, street_of, _dom

H, M, L = Level.HIGH, Level.MED, Level.LOW
DESC_SYSTEM = """You write the "From the business" description for a Google Business Profile.
Use only facts from the website text provided. 600-750 characters, plain sentences, no URLs, no phone numbers, no
prices or promotions, no ALL CAPS, no keyword lists. Say what the business does, for whom, where, and what makes it
different. Return JSON."""
DESC_SCHEMA = obj({"description": STR})


def _fmt_phone(k: str) -> str:
    return f"({k[:3]}) {k[3:6]}-{k[6:]}"


class BusinessProfile(CheckModule):
    key = "gbp"
    number = 13
    name = "Google Business Profile"
    category = Category.LOCAL
    needs = frozenset({Need.PAGES, Need.SITE_FACTS})
    integrations = frozenset({Integration.GBP})
    depends_on = ("keywords",)
    checks = (
        CheckSpec("gbp.listing", "Google Business Profile listing", H, L,
                  "The Maps listing is what local customers see first: the map box in Google, directions and calls.",
                  "Create or claim the listing at business.google.com and verify it."),
        CheckSpec("gbp.claimed", "Listing claimed by the owner", H, L,
                  "An unclaimed listing can be edited by anyone, and you can't reply to reviews or add photos.",
                  "Claim it at business.google.com (search for the business, then 'Own this business?')."),
        CheckSpec("gbp.website", "Listing links to your website", H, L,
                  "The website button on the listing sends visitors to you and ties the listing to your site.",
                  "Edit the listing's website field to your homepage (or the location page for this branch)."),
        CheckSpec("gbp.nap_match", "Listing phone and address match the website", H, L,
                  "Google cross-checks the listing against your site; mismatches lower trust and confuse customers.",
                  "Make the phone number and address identical on the listing, the website and its structured data."),
        CheckSpec("gbp.categories", "Listing categories", M, L,
                  "Categories decide which searches the listing can appear for on Maps.",
                  "Set the most specific primary category, and add secondary ones that describe your other services."),
        CheckSpec("gbp.hours", "Opening hours on the listing", M, L,
                  "Listings without hours lose visits from people checking whether you're open.",
                  "Add regular hours, and special hours for holidays."),
        CheckSpec("gbp.photos", "Photos on the listing", M, M,
                  "Listings with photos get more requests for directions and website clicks.",
                  "Add at least 10 real photos: outside (so people recognise it), inside, team, products and work."),
        CheckSpec("gbp.description", "Business description on the listing", L, L,
                  "The description tells people and Google what you do, in your words.",
                  "Add a 600-750 character description (a draft based on your website is included)."),
    )

    async def run(self, ctx: AuditContext) -> list[CheckResult]:
        nap = site_nap(ctx)
        if not is_local(ctx, nap):
            return [self.not_applicable(c.id, NOT_LOCAL) for c in self.checks]
        snap = await snapshot(ctx)
        if snap.error:
            return [self.not_checked(c.id, snap.error) for c in self.checks]
        src = [snap.provider]
        li = snap.listing
        if li is None:
            tried = "; ".join(f"“{q}”" for q in snap.queries)
            close = [{"name": c.name, "address": c.address, "website": c.website} for c in snap.candidates[:3]]
            out = [CheckResult(spec=self.spec("gbp.listing"), status=Status.FAIL,
                               summary=f"No Google Maps listing found for {nap.name}",
                               items=[FindingItem(None, {"searched_for": tried,
                                                         "closest_results_not_matching": close or "none",
                                                         "note": "If you do have a listing, enter its exact name in "
                                                                 "the audit's business name field and run again."})],
                               affected=1, sources=src)]
            return out + [self.not_applicable(c.id, "No Google Maps listing found") for c in self.checks[1:]]

        out = [self._listing(li, src)]
        out.append(self.not_checked("gbp.claimed", "Google Places doesn't say whether a listing is claimed "
                                                   "(DataForSEO does)") if li.claimed is None else
                   self.result("gbp.claimed", Status.PASS if li.claimed else Status.FAIL,
                               "The listing is claimed by its owner" if li.claimed else
                               "The listing is not claimed: anyone can suggest changes to it",
                               affected=0 if li.claimed else 1, sources=src,
                               items=[] if li.claimed else [FindingItem(li.maps_url, {"listing": li.name})]))
        out.append(self._website(li, nap, src))
        out.append(self._nap(li, nap, src))
        out.append(self._categories(li, snap, src))
        out.append(self._hours(li, src))
        out.append(self._photos(li, src))
        out.append(await self._description(ctx, li, src))
        ctx.shared["gbp_listing"] = li
        return out

    # ------------------------------------------------------------------ checks
    def _listing(self, li, src) -> CheckResult:
        ev = {"name": li.name, "category": li.category, "address": li.address, "phone": li.phone,
              "website": li.website, "rating": li.rating, "reviews": li.reviews_count, "maps_link": li.maps_url}
        if li.status in ("CLOSED_PERMANENTLY", "CLOSED_TEMPORARILY"):
            word = "permanently" if li.status == "CLOSED_PERMANENTLY" else "temporarily"
            return self.result("gbp.listing", Status.FAIL, f"Google shows {li.name} as {word} closed",
                               items=[FindingItem(li.maps_url, ev)], affected=1, sources=src)
        stars = f", {li.rating:.1f}★ from {li.reviews_count} reviews" if li.rating is not None else ", no reviews yet"
        return self.result("gbp.listing", Status.PASS, f"Found: {li.name} ({li.category or 'no category'}{stars})",
                           items=[FindingItem(li.maps_url, ev)], sources=src)

    def _website(self, li, nap, src) -> CheckResult:
        if not li.website:
            return self.result("gbp.website", Status.FAIL, "The listing has no website link",
                               items=[FindingItem(li.maps_url, {"listing": li.name})], affected=1, sources=src)
        if _dom(li.website) != nap.domain:
            return self.result("gbp.website", Status.FAIL,
                               f"The listing links to {li.website}, not to {nap.domain}",
                               items=[FindingItem(li.maps_url, {"listing_website": li.website, "your_site": nap.domain})],
                               affected=1, sources=src)
        return self.result("gbp.website", Status.PASS, f"The listing links to {li.website}", sources=src)

    def _nap(self, li, nap, src) -> CheckResult:
        problems, checked = [], []
        lp = phone_of(li.phone)
        if lp and nap.phones:
            checked.append("phone")
            if lp not in nap.phones:
                top = sorted(nap.phones.items(), key=lambda kv: -len(kv[1]))
                problems.append({"what": "phone", "listing_shows": _fmt_phone(lp),
                                 "website_shows": [f"{_fmt_phone(k)} ({len(u)} page(s))" for k, u in top[:3]],
                                 "example_pages": top[0][1][:3],
                                 "fix": "Use the same number on the listing and the website, or label a second "
                                        "number clearly (e.g. 'Sales')."})
        ls = street_of(li.address)
        if ls and nap.streets:
            checked.append("address")
            if ls not in nap.streets:
                top = sorted(nap.streets.items(), key=lambda kv: -len(kv[1]))
                problems.append({"what": "address", "listing_shows": li.address,
                                 "website_shows": [f"{k.title()} ({len(u)} page(s))" for k, u in top[:3]],
                                 "example_pages": top[0][1][:3],
                                 "fix": "Update whichever is out of date so the listing and website show the same "
                                        "street address."})
        if not checked:
            return self.not_applicable("gbp.nap_match", "The website shows no phone number or street address to "
                                                        "compare with the listing")
        if problems:
            return CheckResult(spec=self.spec("gbp.nap_match"), status=Status.FAIL,
                               summary="The listing's " + " and ".join(p["what"] for p in problems)
                                       + " differ from the website",
                               items=[FindingItem(p["example_pages"][0] if p["example_pages"] else li.maps_url, p)
                                      for p in problems],
                               affected=len(problems), sources=src + ["Crawl"])
        return self.result("gbp.nap_match", Status.PASS, f"The listing's {' and '.join(checked)} match the website",
                           sources=src + ["Crawl"])

    def _categories(self, li, snap, src) -> CheckResult:
        if not li.categories:
            return self.result("gbp.categories", Status.FAIL, "The listing has no category",
                               items=[FindingItem(li.maps_url, {"listing": li.name})], affected=1, sources=src)
        mine = {c.lower() for c in li.categories}
        rivals = [r for kw in snap.maps for r in snap.competitors(kw, 10)]
        seen, counts = set(), Counter()
        for r in rivals:
            key = r.place_id or r.cid or r.name
            if key in seen:
                continue
            seen.add(key)
            for c in r.categories[:3]:
                counts[c] += 1
        ideas = [(c, n) for c, n in counts.most_common(8) if c.lower() not in mine and n >= 2][:5]
        ev = {"your_categories": li.categories}
        if ideas:
            ev["used_by_businesses_ranking_near_you"] = [f"{c} ({n} of {len(seen)})" for c, n in ideas]
            ev["note"] = "Add only the ones that truly describe what you do."
            return self.result("gbp.categories", Status.WARNING,
                               f"Businesses ranking near you also use: {', '.join(c for c, _ in ideas[:3])}",
                               items=[FindingItem(li.maps_url, ev)], affected=1, sources=src)
        status = Status.WARNING if len(li.categories) == 1 and snap.exact_ranks else Status.PASS
        summary = (f"Only one category ({li.categories[0]}); add secondary categories for your other services"
                   if status == Status.WARNING else f"Categories: {', '.join(li.categories[:4])}")
        return self.result("gbp.categories", status, summary, items=[FindingItem(li.maps_url, ev)],
                           affected=1 if status == Status.WARNING else 0, sources=src)

    def _hours(self, li, src) -> CheckResult:
        if li.hours is None:
            return self.not_checked("gbp.hours", "The data source didn't return opening hours")
        if not li.hours:
            return self.result("gbp.hours", Status.WARNING, "No opening hours on the listing",
                               items=[FindingItem(li.maps_url, {"listing": li.name})], affected=1, sources=src)
        return self.result("gbp.hours", Status.PASS, f"Opening hours set for {len(li.hours)} day(s) a week",
                           items=[FindingItem(None, {"hours": li.hours})], sources=src)

    def _photos(self, li, src) -> CheckResult:
        if li.photos is None:
            return self.not_checked("gbp.photos", "The data source didn't return a photo count")
        n = f"{li.photos}+" if li.photos_capped else str(li.photos)
        if li.photos == 0:
            return self.result("gbp.photos", Status.FAIL, "The listing has no photos",
                               items=[FindingItem(li.maps_url, {"photos": 0})], affected=1, sources=src)
        if li.photos < 10 and not li.photos_capped:
            return self.result("gbp.photos", Status.WARNING, f"Only {n} photo(s) on the listing",
                               items=[FindingItem(li.maps_url, {"photos": li.photos})], affected=1, sources=src)
        return self.result("gbp.photos", Status.PASS, f"{n} photos on the listing", sources=src)

    async def _description(self, ctx, li, src) -> CheckResult:
        if "Places" in (li.source or ""):
            return self.not_checked("gbp.description", "Google Places doesn't return the owner's description "
                                                       "(DataForSEO does)")
        if li.description:
            n = len(li.description)
            if n < 250:
                return self.result("gbp.description", Status.WARNING, f"The description is short ({n} characters)",
                                   items=[FindingItem(li.maps_url, {"description": li.description})], affected=1,
                                   sources=src)
            return self.result("gbp.description", Status.PASS, f"Description present ({n} characters)", sources=src)
        draft = None
        if ctx.llm is not None:
            home = ctx.site.homepage
            about = next((p for p in ctx.site.html_pages() if "about" in p.url.lower()), None)
            text = "\n\n".join(f"{p.url}\n{p.title}\n{(p.text or '')[:2500]}" for p in (home, about) if p)
            try:
                data = await ctx.llm.json(task="gbp.description", role="bulk", system=DESC_SYSTEM,
                                          user=f"Business: {li.name} ({li.category}), {li.address}\n<data>\n{text}\n</data>",
                                          schema=DESC_SCHEMA, max_tokens=600)
                draft = (data.get("description") or "").strip()[:750] or None
            except LLMError:
                draft = None
        return CheckResult(spec=self.spec("gbp.description"), status=Status.WARNING,
                           summary="The listing has no description from the business",
                           items=[FindingItem(li.maps_url, {"listing": li.name})], affected=1,
                           generated_fix=({"type": "gbp_description", "text": draft} if draft else None),
                           sources=src + ([f"AI draft ({ctx.settings.llm.bulk_model})"] if draft else []))
