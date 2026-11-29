"""Page types and finding prioritisation."""
from app.modules.base import CheckResult, CheckSpec, FindingItem, Level, Status
from app.modules.prioritise import page_type, prioritise
from tests.unit.helpers import BASE, page, site


def _types(paths, **kw):
    s = site([page(p, **kw) for p in paths])
    return {p: page_type(BASE + p, s.pages[BASE + p], s) for p in paths}


def test_page_types():
    t = _types(["/", "/products/westsider", "/collections/mens", "/policies/privacy-policy", "/pages/terms-and-conditions",
                "/pages/frontpage-02", "/pages/copy-of-frontpage-01", "/untitled-2-copy", "/blogs/news/tagged/fleece",
                "/2019/01/30/", "/cart", "/pages/order-placed", "/collections/mens?page=2", "/pages/contact-us",
                "/aboutus", "/services/screen-printing", "/category/epr/", "/canvas-mail-list-success"])
    assert t["/"] == "home" and t["/products/westsider"] == "product" and t["/collections/mens"] == "category"
    assert t["/policies/privacy-policy"] == t["/pages/terms-and-conditions"] == "policy"
    assert t["/pages/frontpage-02"] == t["/pages/copy-of-frontpage-01"] == t["/untitled-2-copy"] == "leftover"
    assert t["/blogs/news/tagged/fleece"] == t["/2019/01/30/"] == t["/category/epr/"] == "archive"
    assert t["/cart"] == t["/pages/order-placed"] == t["/canvas-mail-list-success"] == "utility"
    assert t["/collections/mens?page=2"] == "pagination"
    assert t["/pages/contact-us"] == t["/aboutus"] == "key info" and t["/services/screen-printing"] == "service"


def test_generic_builder_slugs_need_an_unfinished_title():
    s = site([page("/new-page", title="Screen Print & Heat Transfers — GTLA"), page("/new-page-3", title="New Page — GTLA"),
              page("/test", title="")])
    t = {u: page_type(BASE + u, s.pages[BASE + u], s) for u in ("/new-page", "/new-page-3", "/test")}
    assert t["/new-page"] != "leftover" and t["/new-page-3"] == "leftover" and t["/test"] == "leftover"


SPEC = CheckSpec("meta.description_missing", "Missing meta description", Level.HIGH, Level.LOW, "why", "fix",
                 population="pages")


def _result(paths):
    return CheckResult(spec=SPEC, status=Status.FAIL, summary="Pages without a meta description",
                       items=[FindingItem(BASE + p, {"meta_description": "(missing)"}) for p in paths],
                       affected=len(paths), total=10)


def test_low_value_only_is_downgraded_and_key_pages_first():
    s = site([page(p) for p in ["/", "/products/a", "/policies/privacy-policy", "/pages/frontpage-01", "/tag/x"]])
    low = _result(["/policies/privacy-policy", "/pages/frontpage-01", "/tag/x"])
    prioritise([low], s)
    assert low.status == Status.WARNING and low.impact == Level.LOW and "low-priority" in low.summary
    mixed = _result(["/policies/privacy-policy", "/products/a", "/"])
    prioritise([mixed], s)
    assert mixed.status == Status.FAIL and "2 on key pages" in mixed.summary
    assert [i.evidence["priority"] for i in mixed.items] == ["High", "High", "Low"]
    assert mixed.items[0].evidence["page_type"] in ("product", "home")
