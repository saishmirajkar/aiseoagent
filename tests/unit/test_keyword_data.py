"""DataForSEO and Search Console clients (mocked HTTP) and keyword-table rows."""
import asyncio
import json

import httpx
import pytest

from app.datalayer import keyword_data as kd


@pytest.fixture(autouse=True)
def no_cache(monkeypatch):
    monkeypatch.setattr(kd.cache, "get", lambda ns, k: None)
    monkeypatch.setattr(kd.cache, "put", lambda ns, k, v, ttl: None)


def _dfs_transport(seen):
    def handler(req: httpx.Request):
        seen.append((req.url.path, json.loads(req.content), req.headers.get("authorization")))
        path = req.url.path
        if path.endswith("search_volume/live"):
            result = [{"keyword": "custom shoes los angeles", "search_volume": 590, "cpc": 2.1, "competition": "LOW"}]
        elif path.endswith("bulk_keyword_difficulty/live"):
            result = [{"items": [{"keyword": "custom shoes los angeles", "keyword_difficulty": 31}]}]
        else:
            result = [{"items": [{"keyword": "custom shoes los angeles", "keyword_intent": {"label": "commercial"}}]}]
        return httpx.Response(200, json={"status_code": 20000, "tasks": [{"status_code": 20000, "result": result}]})
    return httpx.MockTransport(handler)


def test_dataforseo_volume_difficulty_intent():
    seen = []
    d = kd.DataForSEO("login", "pw", transport=_dfs_transport(seen))
    v = asyncio.run(d.search_volume(["Custom Shoes Los Angeles"], "US", "en"))
    assert v["custom shoes los angeles"]["monthly_searches"] == 590
    assert asyncio.run(d.difficulty(["custom shoes los angeles"], None, "en")) == {"custom shoes los angeles": 31}
    assert asyncio.run(d.intent(["custom shoes los angeles"], "en")) == {"custom shoes los angeles": "commercial"}
    path, body, auth = seen[0]
    assert body[0]["location_name"] == "United States" and auth.startswith("Basic ")


def test_dataforseo_error_is_reported():
    t = httpx.MockTransport(lambda r: httpx.Response(200, json={"status_code": 20000, "tasks": [
        {"status_code": 40200, "status_message": "Payment Required."}]}))
    with pytest.raises(kd.DataUnavailable, match="Payment Required"):
        asyncio.run(kd.DataForSEO("a", "b", transport=t).search_volume(["x"], "US", "en"))


def test_dataforseo_needs_credentials(monkeypatch):
    from app.config import env
    env.cache_clear()
    monkeypatch.delenv("DATAFORSEO_LOGIN", raising=False)
    with pytest.raises(kd.DataUnavailable):
        kd.DataForSEO()
    env.cache_clear()


def test_pick_gsc_property():
    sites = [{"siteUrl": "https://www.other.com/", "permissionLevel": "siteOwner"},
             {"siteUrl": "https://comunitymade.com/", "permissionLevel": "siteFullUser"},
             {"siteUrl": "sc-domain:comunitymade.com", "permissionLevel": "siteOwner"}]
    assert kd.pick_property(sites, "www.comunitymade.com") == "sc-domain:comunitymade.com"
    assert kd.pick_property(sites[:2], "www.comunitymade.com") == "https://comunitymade.com/"
    assert kd.pick_property([{"siteUrl": "sc-domain:x.com", "permissionLevel": "siteUnverifiedUser"}], "x.com") is None


def test_gsc_aggregate_and_keyword_row():
    rows = [{"keys": ["custom shoes los angeles", "https://x.com/custom"], "clicks": 12, "impressions": 400, "position": 6.0},
            {"keys": ["custom shoes los angeles", "https://x.com/"], "clicks": 3, "impressions": 100, "position": 11.0},
            {"keys": ["handmade sneakers", "https://x.com/"], "clicks": 1, "impressions": 50, "position": 20.0}]
    g = kd.aggregate("sc-domain:x.com", "2026-08-01", "2026-10-30", rows)
    q = g.queries["custom shoes los angeles"]
    assert q == {"clicks": 15, "impressions": 500, "position": 7.0, "ctr": 0.03}
    r = kd.keyword_row("https://x.com/custom", {"primary_keyword": "custom shoes los angeles", "intent": "commercial"},
                       {"monthly_searches": 590, "source": "DataForSEO (Google Ads data)"}, 31, "DataForSEO", None, g)
    assert r["data"] == "Measured" and r["monthly_searches"] == 590 and r["difficulty_source"] == "DataForSEO"
    assert r["gsc_impressions"] == 500 and r["gsc_top_queries"] == ["custom shoes los angeles"]
    assert r["intent_source"] == "AI judgement"
    est = kd.keyword_row("https://x.com/a", {"primary_keyword": "leather slides"}, None, None, None, None, None)
    assert est["data"] == "AI estimate (no search data)" and "monthly_searches" not in est


def test_service_account_jwt_is_signed():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    import base64
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption()).decode()
    tok = kd._jwt({"client_email": "seo@proj.iam.gserviceaccount.com", "private_key": pem}, now=1000)
    head, claims, sig = tok.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)
    c = json.loads(base64.urlsafe_b64decode(pad(claims)))
    assert c["iss"].startswith("seo@") and c["scope"] == kd.GSC_SCOPE and c["exp"] == 4600
    key.public_key().verify(base64.urlsafe_b64decode(pad(sig)), f"{head}.{claims}".encode(), padding.PKCS1v15(),
                            hashes.SHA256())


def test_search_console_fetch_end_to_end(monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    sa = json.dumps({"client_email": "seo@p.iam.gserviceaccount.com", "private_key": pem})

    def handler(req: httpx.Request):
        if req.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "tok"})
        assert req.headers["authorization"] == "Bearer tok"
        if req.url.path.endswith("/sites"):
            return httpx.Response(200, json={"siteEntry": [{"siteUrl": "sc-domain:x.com", "permissionLevel": "siteOwner"}]})
        assert "sc-domain%3Ax.com" in str(req.url)
        return httpx.Response(200, json={"rows": [{"keys": ["a b", "https://x.com/"], "clicks": 2, "impressions": 10,
                                                   "position": 3.0}]})
    from app.config import env
    env.cache_clear()
    monkeypatch.delenv("GSC_PROPERTY", raising=False)
    g = asyncio.run(kd.SearchConsole(sa, transport=httpx.MockTransport(handler)).fetch("www.x.com"))
    assert g.property == "sc-domain:x.com" and g.queries["a b"]["clicks"] == 2
    env.cache_clear()


def test_report_keyword_table_puts_measured_rows_first():
    from app.reports.build import keyword_table
    rows = [{"url": "a", "keyword": "x", "data": "AI estimate (no search data)"},
            {"url": "b", "keyword": "y", "data": "Measured", "monthly_searches": 50},
            {"url": "c", "keyword": "z", "data": "Measured", "monthly_searches": 900}]
    t = keyword_table([{"module": "keywords", "key": "keyword_table", "value": {"rows": rows, "notes": ["n"]}}])
    assert [r["url"] for r in t["rows"]] == ["c", "b", "a"] and t["measured"] == 2 and t["notes"] == ["n"]
    assert keyword_table([]) is None


def test_confidence_follows_the_data_source():
    from app.reports.plain import confidence
    assert confidence("kw.search_volume", "PASS", None, ["Google Trends (relative)"])["level"] == "Medium"
    assert confidence("kw.search_volume", "PASS", None, ["DataForSEO (Google Ads data)"])["level"] == "High"
    assert confidence("kw.difficulty", "PASS", None, ["DataForSEO keyword difficulty"])["level"] == "High"
