"""Point every problem at its place on the page: region, nearest heading, position and the element itself.

Runs after each module (like prioritise): finding items that refer to a link, an image or a piece of text on a
crawled page get ``where`` ("main content, under "Cleaning your shoes", near the bottom of the page") and
``element`` (a short HTML snippet). An element repeated in the site header, menu or footer of several pages is
described as part of the site template, so it's fixed once.
"""
from __future__ import annotations

from app.crawler.parser import where_text
from app.modules.base import CheckResult, Status
from app.sitemodel.types import PageData, SiteModel

TEMPLATE_REGIONS = {"site header", "main menu", "menu", "site footer", "sidebar"}
TEXT_KEYS = ("found_text", "sample", "text")
HEAD_ONLY = {"meta.title_missing", "meta.title_multiple", "meta.title_duplicate", "meta.title_too_long",
             "meta.title_too_short", "meta.description_missing", "meta.description_multiple",
             "meta.description_duplicate", "meta.description_length", "meta.social_tags", "meta.keyword_in_title",
             "meta.intent_alignment", "tech.canonical_missing", "tech.canonical_broken", "tech.canonical_conflict",
             "tech.viewport", "tech.lang", "tech.hreflang", "tech.meta_refresh", "tech.noindex_important"}


def describe(loc: dict, pages: int = 1) -> str:
    region = loc.get("region") or "main content"
    parts = [region]
    if loc.get("section"):
        parts.append(f'under "{loc["section"]}"')
    if region == "main content" and loc.get("position"):
        parts.append(loc["position"])
    out = ", ".join(parts)
    if pages > 1 and region in TEMPLATE_REGIONS:
        out += f" — on {pages} pages (part of the site template, so it's fixed once)"
    return out


def _link_loc(page: PageData, target: str) -> dict | None:
    for l in page.links:
        if l.target == target and l.loc:
            return l.loc
    return None


def _img_loc(page: PageData, src: str) -> dict | None:
    for i in page.images:
        if i.src == src and i.loc:
            return i.loc
    return None


def _place(ev: dict, loc: dict | None, pages: int) -> None:
    if loc is None or "where" in ev:
        return
    ev["where"] = describe(loc, pages)
    if loc.get("snippet"):
        ev["element"] = loc["snippet"]


def add_locations(results: list[CheckResult], site: SiteModel) -> list[CheckResult]:
    for r in results:
        if r.status not in (Status.FAIL, Status.WARNING) or not r.items:
            continue
        head_only = r.spec.id in HEAD_ONLY
        for it in r.items:
            ev = it.evidence
            page = site.pages.get(it.url) if it.url else None
            if not isinstance(ev, dict) or page is None:
                continue
            pages = 1 + len(it.also_on or []) if it.also_on else int(ev.get("pages") or 1)
            if head_only:
                ev.setdefault("where", "in the page's <head> (not visible on the page)")
                continue
            target = ev.get("target") or ev.get("link")
            if isinstance(target, str):
                _place(ev, _link_loc(page, target), pages)
            src = ev.get("src")
            if isinstance(src, str):
                _place(ev, _img_loc(page, src), pages)
            for entry in ev.get("broken_links") or ev.get("links") or []:
                if isinstance(entry, dict) and isinstance(entry.get("link"), str) and "where" not in entry:
                    loc = _link_loc(page, entry["link"])
                    if loc:
                        entry["where"] = describe(loc)
                        if loc.get("snippet"):
                            entry["element"] = loc["snippet"]
            for k in TEXT_KEYS:
                if isinstance(ev.get(k), str) and "where" not in ev:
                    loc = where_text(page.sections, ev[k])
                    if loc:
                        ev["where"] = (f'main content, under "{loc["section"]}" (section {loc["section_number"]})'
                                       if loc.get("has_heading") else
                                       "main content, at the top of the page (before the first heading)")
    return results
