"""The owner dashboard: a read-only view of one site, built from its latest completed check-up.

Everything an owner sees comes from here, already in plain words: health score, the three result tiers, top
fixes with the status the engineer set, speed, searches the site doesn't answer, the agent team, what we need
from the owner, score history and the updates feed. Technical evidence (URLs, code, raw metrics) stays in the
engineer dashboard.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Audit, Finding, FixStatus, Site, SiteUpdate
from app.reports.build import build_report_data

FIX_STATUSES = {"todo": "To do", "in_progress": "In progress", "waiting": "Waiting for you", "done": "Done"}
EFFORT_WORDS = {"Low": "Quick fix", "Med": "A few hours to a day", "High": "A few days"}
OWNER_NEEDS = ("Search Console", "Business Profile", "your", "you ")
# Passing checks, said as the good news an owner reads ("Looks good, e.g. ..."). Check titles name the problem
# being looked for, so they can't be shown as-is. Ordered by what an owner cares about most.
GOOD_WORDS = {
    "tech.https": "Secure padlock (HTTPS) on every page",
    "crawl.robots_blocks_important": "Google is allowed into your important pages",
    "tech.noindex_important": "Your key pages are allowed in Google",
    "tech.viewport": "Pages set up for phones",
    "tech.status_5xx": "No server errors",
    "img.broken": "No broken images",
    "crawl.sitemap_present": "A sitemap that tells Google your pages",
    "meta.title_missing": "Every page has a title",
    "tech.slow_response": "Your server answers quickly",
    "ai.crawler_access": "AI assistants can read your site",
    "tech.redirect_loops": "No addresses that go round in circles",
    "tech.soft_404": "Missing pages are reported properly",
    "img.alt_missing": "Images are described for Google and screen readers",
    "content.duplicates": "No copied pages",
    "geo.eeat_site": "Trust signals: about, contact and policy pages",
    "schema.syntax": "Business details for Google are written correctly",
    "tech.canonical_broken": "Main-address tags point to working pages",
    "tech.mixed_content": "No insecure files on secure pages",
    "links.deep_pages": "Every page is a few clicks from the homepage",
    "tech.fetch_errors": "Every page loaded during the check",
}


def _good_examples(good: list[dict[str, Any]], n: int = 4) -> list[str]:
    passed = {f["check_id"] for f in good}
    return [w for cid, w in GOOD_WORDS.items() if cid in passed][:n]


def latest_audit(db: Session, site_id: int) -> Audit | None:
    return db.execute(select(Audit).where(Audit.site_id == site_id, Audit.status == "completed")
                      .order_by(Audit.finished_at.desc().nulls_last(), Audit.id.desc()).limit(1)).scalar_one_or_none()


def site_list(db: Session, site_ids: set[int] | None) -> list[dict[str, Any]]:
    q = select(Site).order_by(Site.domain)
    if site_ids is not None:
        q = q.where(Site.id.in_(site_ids or {-1}))
    out = []
    for s in db.execute(q).scalars():
        a = latest_audit(db, s.id)
        out.append({"id": s.id, "domain": s.domain,
                    "score": (a.scores or {}).get("overall") if a else None,
                    "checked_at": a.finished_at.isoformat() if a and a.finished_at else None})
    return out


def _item(f: dict) -> dict[str, Any]:
    return {"check_id": f["check_id"], "title": f.get("plain_title") or f["title"], "found": f.get("plain_found"),
            "why": f.get("plain_why"), "do": f.get("plain_do"), "agent": f.get("agent"), "icon": f.get("agent_icon"),
            "affected": f.get("affected"), "low_priority": f.get("impact") == "Low",
            "confidence": (f.get("confidence") or {}).get("level")}


def _speed(data: dict) -> dict[str, Any]:
    perf = data.get("performance") or {}
    home = next((r["url"] for r in perf.get("lab", []) if r.get("reason") == "homepage"), None)
    out: dict[str, Any] = {"tested_pages": len(perf.get("tested_urls", []))}
    for r in perf.get("lab", []):
        if r.get("url") == home and not r.get("error"):
            out[r["device"]] = {"score": r.get("score"), "load_s": (r.get("lcp_ms") or {}).get("value"),
                                "rating": (r.get("lcp_ms") or {}).get("rating")}
    real = [r for r in perf.get("field", []) if r.get("device") == "mobile"]
    if real:
        out["real_visitors"] = {"load_s": (real[0].get("lcp_ms") or {}).get("value"),
                                "rating": (real[0].get("lcp_ms") or {}).get("rating"), "scope": real[0].get("scope")}
    return out


def _searches(data: dict) -> list[dict[str, Any]]:
    out, seen = [], set()
    for f in (x for lst in data["findings_by_category"].values() for x in lst):
        if f["check_id"] != "kw.opportunities":
            continue
        for i in f["items"][:12]:
            ev = i.get("evidence") or {}
            q = ev.get("keyword_idea")
            if q and q not in seen:
                seen.add(q)
                out.append({"search": q, "monthly_searches": ev.get("monthly_searches"),
                            "measured": ev.get("monthly_searches") is not None})
    return out[:10]


def dashboard(db: Session, site_id: int) -> dict[str, Any] | None:
    site = db.get(Site, site_id)
    if site is None:
        return None
    audit = latest_audit(db, site_id)
    updates = [{"id": u.id, "kind": u.kind, "title": u.title, "body": u.body, "author": u.author,
                "at": u.created_at.isoformat()} for u in db.execute(
                    select(SiteUpdate).where(SiteUpdate.site_id == site_id).order_by(SiteUpdate.created_at.desc())
                    .limit(30)).scalars()]
    history = [{"audit_id": a.id, "at": a.finished_at.isoformat() if a.finished_at else None,
                "score": (a.scores or {}).get("overall")} for a in db.execute(
                    select(Audit).where(Audit.site_id == site_id, Audit.status == "completed")
                    .order_by(Audit.finished_at.asc().nulls_last(), Audit.id.asc())).scalars()]
    base = {"site": {"id": site.id, "domain": site.domain}, "updates": updates, "history": history}
    if audit is None:
        return {**base, "ready": False}
    data = build_report_data(db, audit.id)
    findings = [f for lst in data["findings_by_category"].values() for f in lst]
    good = [f for f in findings if f["status"] == "PASS"]
    fix = [f for f in findings if f["status"] == "FAIL"]
    better = sorted((f for f in findings if f["status"] == "WARNING"), key=lambda f: (f.get("impact") == "Low", -f["priority"]))
    statuses = {s.check_id: s for s in db.execute(select(FixStatus).where(FixStatus.site_id == site_id)).scalars()}
    top = []
    for f in data["top_fixes"][:6]:
        st = statuses.get(f["check_id"])
        code = st.status if st else "todo"
        top.append({**_item(f), "status": code, "status_label": FIX_STATUSES.get(code, code),
                    "note": st.note if st else None, "effort": EFFORT_WORDS.get(f.get("effort"), "")})
    crawl = (data.get("site") or {}).get("crawl") or {}
    scores = data.get("scores") or {}
    needs = [{"what": g["need"], "for": g["checks"][:4]} for g in data["plain"].get("access", [])
             if any(k in g["need"] for k in OWNER_NEEDS)]
    needs += [{"what": f"{t['title']}: {t['note']}" if t["note"] else t["title"], "for": []}
              for t in top if t["status"] == "waiting"]
    needs += [{"what": u["title"] + (f" — {u['body']}" if u["body"] else ""), "for": []}
              for u in updates if u["kind"] == "request"][:5]
    checks = data["plain"]["checks"]
    return {
        **base, "ready": True,
        "beta": data["beta"], "score_name": data["score_name"], "score_note": data["score_note"],
        "checks": {"completed": checks["completed"], "pending": checks["pending"],
                   "completed_pct": checks["completed_pct"], "pending_by_kind": checks["pending_by_kind"],
                   "groups": [{"kind": g["kind"], "kind_label": g["kind_label"], "need": g["need"],
                               "for": g["checks"][:6], "more": max(0, len(g["checks"]) - 6)} for g in checks["groups"]]},
        "checked_at": audit.finished_at.isoformat() if audit.finished_at else None,
        "health": {"score": scores.get("overall"), "grade": data["plain"]["grade"],
                   "pages_checked": crawl.get("analysed") or crawl.get("pages_fetched"),
                   "checks_run": sum(1 for f in findings if f["status"] in ("PASS", "FAIL", "WARNING")),
                   "items_found": len(fix) + len(better)},
        "coverage": data["plain"].get("coverage_sentence"),
        "areas": [{"key": k, "label": data["category_labels"].get(k, k), "score": c.get("score")}
                  for k, c in (scores.get("categories") or {}).items() if c.get("score") is not None],
        "results": {"good": {"count": len(good), "examples": _good_examples(good)},
                    "fix": [_item(f) for f in fix], "better": [_item(f) for f in better]},
        "top_fixes": top,
        "speed": _speed(data),
        "searches": _searches(data),
        "team": [{"name": a["name"], "icon": a["icon"], "job": a["job"], "verdict": a["verdict"], "tone": a["tone"],
                  "planned": a["planned"], "done": a["done"], "pending": a["pending"], "state": a["state"],
                  "pending_label": a["pending_label"]} for a in data["agents"]],
        "needs": needs,
    }
