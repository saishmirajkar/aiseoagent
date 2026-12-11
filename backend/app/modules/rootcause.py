"""One cause, one fix: spot when many finding items share a single root cause and say so.

Runs after each module (with locate and prioritise). Rules, each from real audits:
  - site template: a per-page problem on ≥90% of the pages (or of one page template with ≥5 pages) comes from the
    theme or template, so it's one change, not one per page;
  - title suffix: titles too long because the platform appends the same brand suffix to every title;
  - sitemap host: sitemap URLs that only redirect to the same path on the canonical host or scheme;
  - template links: the same link to a redirecting URL on most pages is a menu or footer link to update once.
"""
from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from app.modules.base import CheckResult, Status
from app.sitemodel.types import SiteModel

# checks a theme or page template controls (head tags, markup patterns), where "most pages" means "the template"
TEMPLATE_CHECKS = {"tech.canonical_missing", "tech.lang", "tech.viewport", "tech.hreflang", "tech.mixed_content",
                   "meta.social_tags", "meta.title_too_short", "meta.description_missing", "content.h1_missing",
                   "content.h1_multiple", "content.heading_order", "schema.missing_types", "schema.recommended",
                   "schema.conflicts", "schema.syntax", "geo.authorship"}
SITE_WIDE = 0.9
MIN_PAGES = 5
_SEP = re.compile(r"\s+[|–—-]\s+")


def _set(r: CheckResult, cause: str) -> None:
    r.root_cause = cause
    r.summary = f"{r.summary} — root cause: {cause}" if r.summary else f"Root cause: {cause}"


def _brand_core(text: str) -> str:
    """Lower-case words without punctuation or legal endings ("GTLA Apparel Development, Inc." → "gtla apparel development")."""
    words = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in ("inc", "llc", "ltd", "co", "corp", "gmbh")]
    return " ".join(words)


def title_suffix(titles: list[str]) -> str | None:
    """The separator-plus-brand ending shared by most titles (" – COMUNITYmade", " | Landbell USA")."""
    ends = Counter()
    for t in titles:
        parts = _SEP.split(t)
        if len(parts) > 1:
            sep = _SEP.findall(t)[-1]
            ends[sep + parts[-1]] += 1
    if not ends:
        return None
    suffix, n = ends.most_common(1)[0]
    return suffix if n >= max(3, 0.6 * len(titles)) else None


def _site_wide(r: CheckResult, site: SiteModel) -> None:
    if r.spec.id not in TEMPLATE_CHECKS or not r.total or r.total < MIN_PAGES:
        return
    urls = {i.url for i in r.items if i.url}
    if len(urls) >= SITE_WIDE * r.total:
        _set(r, f"site-wide: {len(urls)} of {r.total} pages have it, so it comes from your theme or page template; "
                "fixing the template fixes every page at once")
        return
    by_tpl: dict[str, list[str]] = defaultdict(list)
    for p in site.html_pages():
        by_tpl[p.template_key or "/"].append(p.url)
    hit = []
    for tpl, pages in by_tpl.items():
        if len(pages) >= MIN_PAGES and len(urls & set(pages)) >= SITE_WIDE * len(pages):
            hit.append(f"all {len(pages)} pages under {tpl}")
    if hit:
        _set(r, "page template: " + "; ".join(hit[:3]) + " have it, so one change to that template fixes them")


def _titles(r: CheckResult, site: SiteModel) -> None:
    titles = [p.title for p in site.html_pages() if p.title]
    suffix = title_suffix(titles)
    if not suffix:
        return
    over = [i for i in r.items if isinstance(i.evidence, dict) and isinstance(i.evidence.get("title"), str)
            and i.evidence["title"].endswith(suffix)]
    fit = [i for i in over if len(i.evidence["title"]) - len(suffix) <= 60]
    if len(fit) >= max(3, 0.5 * len(r.items)):
        brand = _brand_core(_SEP.split(suffix.strip())[-1])
        doubled = sum(1 for i in over if brand and brand in _brand_core(i.evidence["title"][:-len(suffix)]))
        cause = (f'your platform adds "{suffix.strip()}" ({len(suffix)} characters) to every title; without it '
                 f"{len(fit)} of these {len(r.items)} titles would fit. Shorten the site-wide title suffix in your "
                 "platform's SEO settings, or drop it")
        if doubled:
            cause += f"; {doubled} title(s) also already contain the brand, so it appears twice"
        _set(r, cause)


def _sitemap_host(r: CheckResult, site: SiteModel) -> None:
    moved = []
    for i in r.items:
        ev = i.evidence if isinstance(i.evidence, dict) else {}
        dest = ev.get("redirects_to")
        if not (i.url and dest):
            continue
        a, b = urlsplit(i.url), urlsplit(dest)
        if (a.path.rstrip("/") == b.path.rstrip("/")) and (a.netloc != b.netloc or a.scheme != b.scheme):
            moved.append((f"{a.scheme}://{a.netloc}", f"{b.scheme}://{b.netloc}"))
    if moved and len(moved) >= 0.8 * len(r.items):
        (src, dst), _ = Counter(moved).most_common(1)[0]
        _set(r, f"the sitemap lists addresses on {src} but the site lives on {dst}; regenerate the sitemap "
                f"(or set the site's main domain in your platform) so it lists {dst} addresses")


def _template_links(r: CheckResult, site: SiteModel) -> None:
    pages = len(site.html_pages())
    if pages < MIN_PAGES:
        return
    seen: Counter[tuple[str, str]] = Counter()
    for i in r.items:
        for e in (i.evidence.get("links") or []) if isinstance(i.evidence, dict) else []:
            if isinstance(e, dict) and e.get("link"):
                seen[(e["link"], e.get("redirects_to") or "")] += 1
    common = [(l, d) for (l, d), n in seen.items() if n >= 0.8 * pages]
    if common:
        shown = "; ".join(f"{urlsplit(l).path or '/'} → {urlsplit(d).path or d}" for l, d in common[:4])
        _set(r, f"{len(common)} link(s) sit in the site menu or footer on almost every page ({shown}); point them "
                "at the final address once in the template")


RULES = {"meta.title_too_long": [_titles], "crawl.sitemap_bad_urls": [_sitemap_host],
         "tech.links_to_redirects": [_template_links]}


def find_root_causes(results: list[CheckResult], site: SiteModel) -> list[CheckResult]:
    if os.environ.get("ROOT_CAUSE_OFF") == "1":
        return results
    for r in results:
        if r.status not in (Status.FAIL, Status.WARNING) or not r.items or r.root_cause:
            continue
        for rule in RULES.get(r.spec.id, []):
            rule(r, site)
            if r.root_cause:
                break
        if not r.root_cause:
            _site_wide(r, site)
    return results
