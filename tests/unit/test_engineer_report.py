"""The engineer report endpoint: technical HTML for the SEO team next to the client report."""
from tests.unit.test_db_queue_api import client  # noqa: F401  (fixture)
from tests.unit.test_portal_api import _seed_site


def test_engineer_report_endpoint(client):  # noqa: F811
    from app.db.models import Audit
    from app.db.session import session_scope
    site_id = _seed_site("engineer-report.example")
    with session_scope() as db:
        aid = db.query(Audit.id).filter(Audit.site_id == site_id).scalar()
    client.post("/api/auth/login", json={"password": "s3cret"})
    r = client.get(f"/api/audits/{aid}/report.html?audience=engineer&download=1")
    assert r.status_code == 200 and "Engineer report: engineer-report.example" in r.text
    assert r.headers["content-disposition"].endswith(f'seo-audit-{aid}-engineer.html"')
    # fix queue: the FAIL before the WARNING, each with its check id and a detail block
    assert r.text.index("tech.broken_internal_links") < r.text.index("tech.lang")
    assert "Fix queue (2)" in r.text and "Passed (1)" in r.text
    client_report = client.get(f"/api/audits/{aid}/report.html").text
    assert "Website check-up" in client_report and "Fix queue" not in client_report
    assert client.get(f"/api/audits/{aid}/report.html?audience=boss").status_code == 404
