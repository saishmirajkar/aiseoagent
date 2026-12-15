"""Page types and priorities, so a missing H1 on a product page outranks the same issue on a policy page.

Every per-page finding item gets ``page_type`` and ``priority`` (High / Medium / Low) in its evidence, items are
listed key pages first, and a per-page check that only affects low-value pages (policies, archives, utility and
leftover pages) is downgraded to a low-impact warning instead of a site-wide failure.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.crawler.urls import is_action_url, is_first_page_param, is_pagination
from app.modules.base import CheckResult, Level, Status
from app.modules.common import is_utility
from app.sitemodel.types import PageData, SiteModel

POLICY = re.compile(r"/(policies|legal)(/|$)|(privacy|terms|cookie|refund|return|shipping|gdpr|ccpa|"
                    r"accessibility|disclaimer|do-not-sell|lgpd|pipeda|appi|pdpa|popia|imprint|impressum|"
                    r"withdraw|data-sharing|personal-data|privacy-rights|us-laws)", re.I)
UTILITY_EXTRA = re.compile(r"/(order-[a-z]+|404|not-found|subscribe|newsletter|unsubscribe|thank|confirmation|"
                           r"success|error)([-/]|$)|-(success|error)/?$", re.I)
ARCHIVE = re.compile(r"/(tag|tags|tagged|author|category|categories|portfolio-category|archive|archives)/|"
                     r"/(19|20)\d{2}(/\d{2})?/?$|/(19|20)\d{2}/\d{2}/\d{2}/?$", re.I)
LEFTOVER = re.compile(r"(^|/)(copy-of-[^/]*|[^/]*-copy(-\d+)?|untitled[^/]*|frontpage-\d+|home\d+(-\d+)?|"
                      r"sample-page|hello-world)/?$", re.I)
# generic names a site builder gives new pages: leftovers only when the title looks unfinished too
GENERIC_SLUG = re.compile(r"(^|/)(new-page(-\d+)*|page-\d+|test(-page)?|demo[^/]*|draft[^/]*)/?$", re.I)
UNFINISHED_TITLE = re.compile(r"^\s*(copy of|untitled|new page|test|demo|draft|sample|home\d)\b|^\s*$", re.I)
PRODUCT = re.compile(r"/(products?|item|p)/[^/]+/?$", re.I)
CATEGORY = re.compile(r"/(collections|product-category|shop|store|catalog|catalogue)(/[^/]+)?/?$", re.I)
SERVICE = re.compile(r"/(services?|solutions|what-we-do|capabilities|offerings|pricing|packages|"
                     r"manufacturing|development|production)(/|$|-)", re.I)
KEY_INFO = re.compile(r"/(about|about-us|aboutus|contact|contact-us|contactus|faq|faqs|our-story|locations?|"
                      r"get-in-touch|book|appointment|quote)([-/]|$)", re.I)

HIGH, MEDIUM, LOW = "High", "Medium", "Low"
TYPE_PRIORITY = {"home": HIGH, "product": HIGH, "category": HIGH, "service": HIGH, "key info": HIGH,
                 "article": MEDIUM, "page": MEDIUM,
                 "policy": LOW, "utility": LOW, "archive": LOW, "pagination": LOW, "leftover": LOW}
_RANK = {HIGH: 0, MEDIUM: 1, LOW: 2}


def page_type(url: str, page: PageData | None, site: SiteModel) -> str:
    path = urlsplit(url).path or "/"
    if url == site.facts.start_url or path in ("", "/"):
        return "home"
    if is_pagination(url) or is_first_page_param(url):
        return "pagination"
    if is_action_url(url) or is_utility(url) or UTILITY_EXTRA.search(path):
        return "utility"
    if POLICY.search(path):
        return "policy"
    if LEFTOVER.search(path):
        return "leftover"
    if GENERIC_SLUG.search(path) and (page is None or UNFINISHED_TITLE.search(_bare_title(page.title))):
        return "leftover"
    types = set(((page.structured_data or {}).get("types") or []) if page else [])
    og = ((page.og or {}).get("type") or "").lower() if page else ""
    if PRODUCT.search(path) or og == "product" or types & {"Product", "ProductGroup"}:
        return "product"
    if CATEGORY.search(path) or "CollectionPage" in types:
        return "category"
    if ARCHIVE.search(path):
        return "archive"
    if page is not None:
        from app.modules.m09_schema import is_article
        if is_article(page):
            return "article"
    if KEY_INFO.search(path):
        return "key info"
    if SERVICE.search(path):
        return "service"
    if page is not None and page.depth is not None and page.depth <= 1 and page.word_count >= 150:
        return "service"  # linked from the homepage and substantial: a main offer page
    return "page"


def _bare_title(title: str | None) -> str:
    """The page's own part of the title ("New Page — Brand" → "New Page")."""
    return re.split(r"\s+[|–—-]\s+", title or "")[0]


def priority_of(url: str, page: PageData | None, site: SiteModel) -> tuple[str, str]:
    t = page_type(url, page, site)
    return t, TYPE_PRIORITY[t]


def prioritise(results: list[CheckResult], site: SiteModel) -> list[CheckResult]:
    """Annotate, sort and (for low-value-only issues) downgrade per-page findings in place."""
    cache: dict[str, tuple[str, str]] = {}
    for r in results:
        if r.status not in (Status.FAIL, Status.WARNING) or not r.items:
            continue
        per_page = []
        for it in r.items:
            if not it.url or it.url not in site.pages or not isinstance(it.evidence, dict):
                continue
            if it.url not in cache:
                cache[it.url] = priority_of(it.url, site.pages[it.url], site)
            t, pr = cache[it.url]
            it.evidence.setdefault("page_type", t)
            it.evidence.setdefault("priority", pr)
            per_page.append(it)
        if not per_page:
            continue
        r.items.sort(key=lambda i: _RANK.get(i.evidence.get("priority") if isinstance(i.evidence, dict) else None, 1))
        if r.spec.population != "pages":
            continue
        pages = {i.url: i.evidence["priority"] for i in per_page}
        key = sum(1 for p in pages.values() if p == HIGH)
        low = sum(1 for p in pages.values() if p == LOW)
        if key == 0 and low == len(pages) and len(per_page) == len(r.items):
            r.status = Status.WARNING
            r.impact = Level.LOW
            r.summary = f"{r.summary} (only on low-priority pages: policies, archives, utility or leftover pages)"
        elif key:
            r.summary = f"{r.summary} ({key} on key pages: home, product, category, service or contact pages)"
    return results
