"""Engineer and owner roles, owner portal access and the updates/fix-status tools."""
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from tests.unit.test_db_queue_api import client  # noqa: F401  (fixture)


def _seed_site(domain: str, score: float = 72.0) -> int:
    from app.db.models import Audit, Finding, Site, SiteFacts
    from app.db.session import session_scope
    with session_scope() as db:
        s = Site(domain=domain)
        db.add(s)
        db.flush()
        a = Audit(site_id=s.id, status="completed", input={"url": f"https://{domain}/"},
                  scores={"overall": score, "categories": {"technical": {"score": 80.0}}},
                  finished_at=datetime.now(timezone.utc))
        db.add(a)
        db.flush()
        db.add(SiteFacts(audit_id=a.id, data={"crawl": {"pages_fetched": 12, "analysed": 10}}))
        common = dict(audit_id=a.id, module="technical", module_number=6, category="technical", effort="Low",
                      weight=3.0)
        db.add(Finding(check_id="tech.broken_internal_links", status="FAIL", title="Broken internal links", impact="High",
                       priority=3.0, items=[{"url": f"https://{domain}/", "evidence": {}}], affected=1, total=10, **common))
        db.add(Finding(check_id="tech.lang", status="WARNING", title="Missing lang", impact="Low", priority=1.0,
                       items=[], affected=2, total=10, **common))
        db.add(Finding(check_id="tech.https", status="PASS", title="HTTPS", impact="High", priority=3.0, items=[],
                       affected=0, total=1, **common))
        return s.id


def _login_owner(app_client: TestClient, email: str, password: str) -> None:
    app_client.post("/api/auth/logout")
    r = app_client.post("/api/auth/login", json={"email": email, "password": password})
    assert r.status_code == 200 and r.json()["role"] == "owner", r.text


def test_owner_sees_only_their_site_and_no_engineer_tools(client):  # noqa: F811
    mine, other = _seed_site("owner-site.example"), _seed_site("someone-else.example")
    client.post("/api/auth/login", json={"password": "s3cret"})
    acc = client.post("/api/accounts", json={"email": "Owner@Example.com", "name": "Olive", "site_ids": [mine]}).json()
    assert acc["role"] == "owner" and acc["sites"] == [{"id": mine, "domain": "owner-site.example"}] and acc["password"]
    assert client.post("/api/accounts", json={"email": "owner@example.com"}).status_code == 409

    _login_owner(client, "owner@example.com", acc["password"])
    me = client.get("/api/auth/me").json()
    assert me["role"] == "owner" and me["name"] == "Olive"
    assert [s["domain"] for s in client.get("/api/portal/sites").json()] == ["owner-site.example"]
    d = client.get(f"/api/portal/sites/{mine}").json()
    assert d["ready"] and d["health"]["score"] == 72.0 and d["health"]["pages_checked"] == 10
    assert [f["check_id"] for f in d["results"]["fix"]] == ["tech.broken_internal_links"]
    assert d["results"]["better"][0]["low_priority"] is True and d["results"]["good"]["count"] == 1
    assert d["top_fixes"][0]["status"] == "todo" and d["top_fixes"][0]["status_label"] == "To do"
    assert d["beta"]["label"] == "Beta" and "not a Google ranking" in d["score_note"]
    assert d["checks"]["completed"] == 3 and d["checks"]["pending"] == 0
    assert all("done" in t and "pending" in t for t in d["team"])
    assert client.get(f"/api/portal/sites/{other}").status_code == 404  # someone else's site
    for url in ("/api/audits", "/api/accounts", "/api/settings"):
        assert client.get(url).status_code == 403, url
    assert client.post(f"/api/sites/{mine}/updates", json={"title": "hi"}).status_code == 403


def test_engineer_updates_and_fix_status_reach_the_owner(client):  # noqa: F811
    sid = _seed_site("tracked.example")
    client.post("/api/auth/login", json={"password": "s3cret"})
    acc = client.post("/api/accounts", json={"email": "o2@example.com", "password": "longenough1", "site_ids": [sid]}).json()
    assert acc["password"] is None  # chosen by the engineer, never echoed back
    assert client.post(f"/api/sites/{sid}/updates", json={"title": "Homepage images compressed", "body": "Loads 3 s faster"}).status_code == 201
    assert client.post(f"/api/sites/{sid}/updates", json={"kind": "request", "title": "Please share Search Console access"}).status_code == 201
    r = client.put(f"/api/sites/{sid}/fixes/tech.broken_internal_links", json={"status": "waiting", "note": "Which page should /old link to?"})
    assert r.json() == {"status": "waiting", "label": "Waiting for you"}
    assert client.put(f"/api/sites/{sid}/fixes/tech.broken_internal_links", json={"status": "bogus"}).status_code == 422

    _login_owner(client, "o2@example.com", "longenough1")
    d = client.get(f"/api/portal/sites/{sid}").json()
    titles = [u["title"] for u in d["updates"]]
    assert "Homepage images compressed" in titles and any(t.startswith("We need your input") for t in titles)
    fix = next(f for f in d["top_fixes"] if f["check_id"] == "tech.broken_internal_links")
    assert fix["status_label"] == "Waiting for you" and fix["note"] == "Which page should /old link to?"
    needs = " ".join(n["what"] for n in d["needs"])
    assert "Which page should /old link to?" in needs and "Search Console access" in needs
    assert d["history"][-1]["score"] == 72.0


def test_inactive_and_wrong_passwords_are_refused(client):  # noqa: F811
    client.post("/api/auth/login", json={"password": "s3cret"})
    acc = client.post("/api/accounts", json={"email": "gone@example.com", "password": "longenough1"}).json()
    client.patch(f"/api/accounts/{acc['id']}", json={"active": False})
    client.post("/api/auth/logout")
    assert client.post("/api/auth/login", json={"email": "gone@example.com", "password": "longenough1"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": "nobody@example.com", "password": "x"}).status_code == 401


def test_password_hashing():
    from app.auth import check_password, hash_password
    h = hash_password("correct horse")
    assert h.startswith("scrypt$") and "correct horse" not in h
    assert check_password("correct horse", h) and not check_password("wrong", h) and not check_password("x", "garbage")


def test_good_examples_are_positive_and_ordered():
    from app.portal import _good_examples
    good = [{"check_id": "tech.redirect_loops"}, {"check_id": "tech.https"}, {"check_id": "unknown.check"}]
    assert _good_examples(good) == ["Secure padlock (HTTPS) on every page", "No addresses that go round in circles"]
