"""Report each problem once: when two checks describe the same thing, the primary keeps it and the secondary
drops it with a pointer ("3 more covered by …"). A secondary left with nothing becomes N/A ("Covered by …"),
so the same problem isn't counted twice in the score either.

Runs once after all modules, before scoring. Pairs come from real audits:
  content.duplicates   → meta.title_duplicate, meta.description_duplicate (pages that are copies of each other
                          share a title as a symptom; a title group is dropped only when all of it is one copy group)
  tech.broken_internal_links → tech.status_4xx (same dead URLs; the primary lists the pages linking to them)
  meta.intent_alignment → meta.keyword_in_title (the AI rewrite already puts the keyword in the title)
  geo.faq               → geo.question_headings (adding the FAQ adds the question headings)
  perf.lcp / perf.cls / perf.tbt → perf.score (the score is the sum of those metrics for the same test)
  img.alt_generation    → merged into img.alt_missing / img.alt_empty as the ready-made fix
"""
from __future__ import annotations

from typing import Callable

from app.modules.base import CheckResult, FindingItem, Status


def _index(results: dict[str, list[CheckResult]]) -> dict[str, CheckResult]:
    return {r.spec.id: r for lst in results.values() for r in lst}


def _active(r: CheckResult | None) -> bool:
    return r is not None and r.status in (Status.FAIL, Status.WARNING) and bool(r.items)


def _hand_over(secondary: CheckResult, covered: Callable[[FindingItem], bool], primary: CheckResult) -> bool:
    """Drop the secondary's items the primary already reports; True when anything changed."""
    keep = [i for i in secondary.items if not covered(i)]
    gone = len(secondary.items) - len(keep)
    if not gone:
        return False
    label = f"“{primary.spec.title}”"
    if not keep:
        secondary.status, secondary.items, secondary.affected = Status.NOT_APPLICABLE, [], 0
        secondary.reason = f"Covered by {label}: the same {gone} item(s) are reported there"
        secondary.summary = secondary.reason
        return True
    secondary.items = keep
    secondary.affected = len({i.url for i in keep}) if secondary.spec.population == "pages" else len(keep)
    secondary.summary = f"{secondary.summary} ({gone} more covered by {label})"
    return True


def _urls(r: CheckResult) -> set:
    return {i.url for i in r.items if i.url}


def _ev(i: FindingItem) -> dict:
    return i.evidence if isinstance(i.evidence, dict) else {}


def _copy_groups(dups: CheckResult) -> list[set]:
    """Pages that are copies of each other: each copy plus the page it duplicates."""
    groups: dict[str, set] = {}
    for i in dups.items:
        orig = _ev(i).get("duplicate_of")
        if orig:
            groups.setdefault(orig, {orig}).add(i.url)
    return list(groups.values())


def merge_overlaps(results: dict[str, list[CheckResult]]) -> list[CheckResult]:
    """Apply the overlap rules in place; returns the results that changed (to be re-saved)."""
    by = _index(results)
    changed: list[CheckResult] = []

    def apply(primary_id: str, secondary_id: str, covered_by: Callable[[CheckResult], Callable[[FindingItem], bool]]):
        prim, sec = by.get(primary_id), by.get(secondary_id)
        if _active(prim) and _active(sec) and _hand_over(sec, covered_by(prim), prim) and sec not in changed:
            changed.append(sec)

    def same_copy_group(prim: CheckResult):
        groups = _copy_groups(prim)
        return lambda i: any({i.url, *(_ev(i).get("shared_with") or [])} <= g for g in groups)
    apply("content.duplicates", "meta.title_duplicate", same_copy_group)
    apply("content.duplicates", "meta.description_duplicate", same_copy_group)

    def dead_links(prim: CheckResult):
        dead = {b.get("link") for i in prim.items for b in (_ev(i).get("broken_links") or []) if isinstance(b, dict)}
        return lambda i: i.url in dead
    apply("tech.broken_internal_links", "tech.status_4xx", dead_links)

    def same_page(prim: CheckResult):
        urls = _urls(prim)
        return lambda i: i.url in urls
    apply("meta.intent_alignment", "meta.keyword_in_title", same_page)
    apply("geo.faq", "geo.question_headings", same_page)

    def same_test(prim: CheckResult):
        tests = {(i.url, _ev(i).get("device") or _ev(i).get("strategy")) for i in prim.items}
        return lambda i: (i.url, _ev(i).get("strategy") or _ev(i).get("device")) in tests
    for metric in ("perf.lcp", "perf.cls", "perf.tbt"):
        apply(metric, "perf.score", same_test)

    gen = by.get("img.alt_generation")
    if _active(gen):
        drafts = {_ev(i).get("src"): _ev(i).get("suggested_alt") for i in gen.items if _ev(i).get("suggested_alt")}
        used = set()
        for cid in ("img.alt_missing", "img.alt_empty"):
            target = by.get(cid)
            if not _active(target):
                continue
            touched = False
            for it in target.items:
                src = _ev(it).get("src")
                if src in drafts and it.generated_fix is None:
                    it.generated_fix = {"type": "alt_text", "suggested_alt": drafts[src],
                                        "code": f'alt="{drafts[src]}"', "note": "AI draft: check it describes the image"}
                    used.add(src)
                    touched = True
            if touched and target not in changed:
                changed.append(target)
        if used and used >= set(drafts):
            gen.status, gen.items, gen.affected = Status.NOT_APPLICABLE, [], 0
            gen.reason = gen.summary = (f"Covered by “Images missing alt attribute”: the {len(used)} AI-drafted "
                                        "alt texts are attached there as ready-made fixes")
            changed.append(gen)

    # Real Google reviews read directly replace the review sentiment guessed from web snippets.
    themes, snippets = by.get("reviews.themes"), by.get("mentions.reviews")
    measured = (Status.PASS, Status.WARNING, Status.FAIL)
    if themes is not None and snippets is not None and themes.status in measured and snippets.status in measured:
        snippets.status, snippets.items, snippets.affected = Status.NOT_APPLICABLE, [], 0
        snippets.reason = snippets.summary = (f"Covered by “{themes.spec.title}”: your Google reviews were read "
                                              "directly, which is more reliable than search snippets")
        changed.append(snippets)
    return changed


# Checks that matter little on their own: shown as low-priority notes, unless there is evidence of harm.
LOW_VALUE = {
    "img.missing_dimensions": "Low priority unless layouts shift; no layout shift was measured",
    "img.lazy_missing": "Low priority: browsers and most themes handle this reasonably",
    "img.filename": "Low priority: file names are a minor image-search signal",
    "img.legacy_format": "Low priority: worth doing when images are next re-exported",
    "meta.description_length": "Low priority: Google often rewrites descriptions anyway",
    "content.readability": "Low priority: technical or B2B audiences read harder text",
    "content.heading_order": "Low priority: an accessibility nicety rather than a ranking factor",
}


def reduce_noise(results: dict[str, list[CheckResult]]) -> list[CheckResult]:
    """Downgrade low-value checks to low-impact notes; keep image dimensions when layout shift was measured."""
    from app.modules.base import Level
    by = _index(results)
    cls_pages = set()
    for cid in ("perf.cls", "perf.field_cwv"):
        r = by.get(cid)
        if _active(r):
            for i in r.items:
                ev = _ev(i)
                if cid == "perf.cls" or "needs improvement" in str(ev.get("CLS", "")) or "poor" in str(ev.get("CLS", "")):
                    cls_pages.add(i.url)
    changed = []
    for cid, note in LOW_VALUE.items():
        r = by.get(cid)
        if not _active(r):
            continue
        if cid == "img.missing_dimensions" and cls_pages:
            hit = [i for i in r.items if i.url in cls_pages or any(u in cls_pages for u in (i.also_on or []))]
            if hit:
                r.summary = (f"{r.summary} — layout shift was measured on {len(cls_pages)} tested page(s); "
                             "set width and height on these images first")
                r.items = hit + [i for i in r.items if i not in hit]
                changed.append(r)
                continue
        r.status, r.impact = Status.WARNING, Level.LOW
        r.summary = f"{note}. {r.summary}" if r.summary else note
        changed.append(r)
    return changed
