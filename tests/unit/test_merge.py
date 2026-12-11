"""Overlapping checks report each problem once."""
from app.modules.base import CheckResult, CheckSpec, FindingItem, Level, Status
from app.modules.merge import merge_overlaps

B = "https://x.com"


def _r(cid, items, title=None, pop="pages"):
    return CheckResult(spec=CheckSpec(cid, title or cid, Level.MED, Level.LOW, "w", "f", population=pop),
                       status=Status.WARNING, summary="s", items=items, affected=len(items), total=10)


def test_duplicate_content_owns_duplicate_titles():
    dup = _r("content.duplicates", [FindingItem(B + "/b", {"duplicate_of": B + "/a"})], "Duplicate or near-duplicate pages")
    titles = _r("meta.title_duplicate", [FindingItem(B + "/a", {"shared_with": [B + "/b"]}),
                                         FindingItem(B + "/b", {"shared_with": [B + "/a"]}),
                                         FindingItem(B + "/c", {"shared_with": [B + "/a"]})])
    changed = merge_overlaps({"content": [dup], "meta": [titles]})
    assert titles in changed and [i.url for i in titles.items] == [B + "/c"]  # /c is a different page: still listed
    assert "2 more covered by \u201cDuplicate or near-duplicate pages\u201d" in titles.summary and titles.affected == 1


def test_secondary_fully_covered_becomes_na():
    broken = _r("tech.broken_internal_links", [FindingItem(B + "/care", {"broken_links": [{"link": B + "/gone"}]})],
                "Broken internal links")
    s4xx = _r("tech.status_4xx", [FindingItem(B + "/gone", {"status": 404})], pop="urls")
    merge_overlaps({"technical": [broken, s4xx]})
    assert s4xx.status == Status.NOT_APPLICABLE and "Covered by “Broken internal links”" in s4xx.reason


def test_perf_score_drops_tests_already_failing_metrics():
    lcp = _r("perf.lcp", [FindingItem(B + "/", {"device": "mobile", "value": "8 s"})], "LCP")
    score = _r("perf.score", [FindingItem(B + "/", {"strategy": "mobile", "score": 49}),
                              FindingItem(B + "/", {"strategy": "desktop", "score": 80})])
    merge_overlaps({"performance": [lcp, score]})
    assert [i.evidence["strategy"] for i in score.items] == ["desktop"]


def test_alt_drafts_become_the_fix_on_missing_alt():
    missing = _r("img.alt_missing", [FindingItem(B + "/", {"src": B + "/logo.png", "pages": 9})], pop="images")
    gen = _r("img.alt_generation", [FindingItem(B + "/", {"src": B + "/logo.png", "suggested_alt": "Acme logo"})], pop="images")
    changed = merge_overlaps({"images": [missing, gen]})
    assert missing.items[0].generated_fix["code"] == 'alt="Acme logo"'
    assert gen.status == Status.NOT_APPLICABLE and missing in changed and gen in changed


def test_nothing_changes_without_overlap():
    titles = _r("meta.title_duplicate", [FindingItem(B + "/c", {})])
    assert merge_overlaps({"meta": [titles]}) == [] and titles.status == Status.WARNING


def test_low_value_checks_become_notes_unless_layout_shift_measured():
    from app.modules.base import Level
    from app.modules.merge import reduce_noise
    dims = _r("img.missing_dimensions", [FindingItem(B + "/", {"src": B + "/a.jpg"})], pop="images")
    desc = _r("meta.description_length", [FindingItem(B + "/x", {"chars": 200})])
    desc.status = Status.FAIL
    reduce_noise({"images": [dims], "meta": [desc]})
    assert dims.impact == Level.LOW and dims.summary.startswith("Low priority unless layouts shift")
    assert desc.status == Status.WARNING and desc.impact == Level.LOW
    dims2 = _r("img.missing_dimensions", [FindingItem(B + "/", {"src": B + "/a.jpg"})], pop="images")
    cls = _r("perf.cls", [FindingItem(B + "/", {"device": "mobile", "value": "0.28"})])
    reduce_noise({"images": [dims2], "performance": [cls]})
    assert dims2.impact is None and "layout shift was measured" in dims2.summary
