"""The single audit pipeline: crawl once -> Site Model -> check modules -> score -> report."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import insert, select, update

from app.config import RuntimeSettings, env
from app.crawler.crawl import CrawlCancelled, CrawlError, crawl_site
from app.db.models import Audit, Finding, Metric, ModuleRun
from app.db.session import session_scope
from app.modules.base import AuditContext, AuditInput, CheckModule, CheckResult
from app.modules.common import MAX_ITEMS
from app.modules.registry import all_modules, run_module
from app.reports.build import build_report_data, missing_summary, render_csv, render_html, render_json, top_fixes
from app.modules.locate import add_locations
from app.modules.merge import merge_overlaps, reduce_noise
from app.modules.prioritise import prioritise
from app.modules.rootcause import find_root_causes
from app.scoring.scorer import check_score, compute, priority
from app.sitemodel.persist import apply_page_text_retention, clear_audit_data, save_site_model
from app.storage.blobs import blob_store

log = logging.getLogger(__name__)
MAX_URLS_PER_FINDING = 2000


class ProgressWriter:
    """Holds the audit's progress JSON and writes it to Postgres (throttled)."""

    def __init__(self, audit_id: int, modules: list[CheckModule]):
        self.audit_id = audit_id
        self.state: dict[str, Any] = {
            "stage": "queued", "message": "", "crawl": {},
            "modules": {m.key: {"number": m.number, "name": m.name, "status": "pending",
                                "planned_phase": m.planned_phase} for m in modules},
        }
        self._last = 0.0

    async def write(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last < 1.0:
            return
        self._last = now
        self.state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        state = dict(self.state)

        def _w() -> None:
            with session_scope() as db:
                db.execute(update(Audit).where(Audit.id == self.audit_id).values(progress=state))
        await asyncio.to_thread(_w)

    async def crawl(self, info: dict) -> None:
        self.state["stage"] = info.get("stage", "crawl")
        self.state["message"] = info.get("message", "")
        self.state["crawl"] = {k: v for k, v in info.items() if k not in ("stage", "message")}
        await self.write()

    async def stage(self, stage: str, message: str = "") -> None:
        self.state["stage"], self.state["message"] = stage, message
        await self.write(force=True)

    async def module(self, key: str, status: str) -> None:
        self.state["modules"][key]["status"] = status
        self.state["stage"] = "modules"
        self.state["message"] = f"{self.state['modules'][key]['name']}: {status}"
        await self.write(force=True)


def _finding_rows(audit_id: int, module: CheckModule, results: list[CheckResult]) -> list[dict]:
    rows = []
    for r in results:
        items = [i.as_dict() for i in r.items]
        urls = sorted({u for i in r.items for u in [i.url, *i.also_on] if u})[:MAX_URLS_PER_FINDING]
        label = None
        if r.spec.missing_label and r.status.value in ("FAIL", "WARNING"):
            label = r.spec.missing_label
        rows.append({
            "audit_id": audit_id, "module": module.key, "module_number": module.number,
            "check_id": r.spec.id, "category": module.category.value, "status": r.status.value,
            "title": r.spec.title, "summary": r.summary or None, "why": r.spec.why, "fix": r.spec.fix,
            "reason": r.reason, "impact": (r.impact or r.spec.impact).value, "effort": r.spec.effort.value,
            "priority": priority(r), "weight": r.spec.score_weight, "score": check_score(r),
            "affected": r.affected, "total": r.total, "items": items[:MAX_ITEMS],
            "items_truncated": max(0, len(items) - MAX_ITEMS), "urls": urls,
            "generated_fix": r.generated_fix, "sources": r.sources, "missing_label": label,
            "sample": r.sample, "root_cause": r.root_cause,
        })
    return rows


def _cost_summary(audit_id: int) -> dict:
    """Per-audit API usage from the ledger (cached results cost nothing and are not counted)."""
    from app.usage import audit_cost
    by = audit_cost(audit_id)
    return {"llm_usd": round(sum(v["usd"] for k, v in by.items() if k in ("anthropic", "vertex_gemini")), 4),
            "search_queries": int(by.get("brave", {}).get("calls", 0)),
            "pagespeed_calls": int(by.get("pagespeed", {}).get("calls", 0)),
            "total_usd": round(sum(v["usd"] for v in by.values()), 4), "by_provider": by}


def _load(audit_id: int) -> tuple[Audit, RuntimeSettings | None]:
    with session_scope() as db:
        a = db.get(Audit, audit_id)
        if a is None:
            raise KeyError(f"audit {audit_id} not found")
        if a.status == "cancelled":
            db.expunge(a)
            return a, None
        settings = RuntimeSettings.model_validate(a.settings_snapshot or {})
        clear_audit_data(db, audit_id)
        a.status = "running"
        a.started_at = datetime.now(timezone.utc)
        a.error = None
        db.flush()
        db.expunge(a)
        return a, settings


def _set_status(audit_id: int, status: str, error: str | None = None, **values) -> None:
    with session_scope() as db:
        db.execute(update(Audit).where(Audit.id == audit_id).values(
            status=status, error=error, finished_at=datetime.now(timezone.utc), **values))


async def run_audit(audit_id: int, *, verify_tls: bool = True) -> str:
    """Run a whole audit. Never raises for site problems; returns the final status."""
    audit, settings = await asyncio.to_thread(_load, audit_id)
    if settings is None:
        return "cancelled"
    modules = all_modules()
    progress = ProgressWriter(audit_id, modules)
    inputs = AuditInput(**{k: v for k, v in audit.input.items() if k in AuditInput.__dataclass_fields__})

    async def cancelled() -> bool:
        def _q() -> bool:
            with session_scope() as db:
                return db.execute(select(Audit.status).where(Audit.id == audit_id)).scalar() == "cancel_requested"
        return await asyncio.to_thread(_q)

    await progress.stage("crawl", "Starting crawl")
    try:
        site = await crawl_site(inputs.url, settings.crawl, env().user_agent, progress=progress.crawl,
                                cancelled=cancelled, verify_tls=verify_tls)
    except CrawlCancelled:
        await asyncio.to_thread(_set_status, audit_id, "cancelled", None, progress={**progress.state, "stage": "cancelled"})
        return "cancelled"
    except CrawlError as e:
        await asyncio.to_thread(_set_status, audit_id, "failed", str(e), progress={**progress.state, "stage": "failed"})
        return "failed"

    await progress.stage("saving", "Saving the Site Model")

    def _save() -> None:
        with session_scope() as db:
            save_site_model(db, audit_id, site)
    await asyncio.to_thread(_save)

    from app.llm.client import make_llm
    from app.providers.search import make_search
    from app.datalayer.local_data import make_local_provider
    from app.datalayer.competitor_data import make_competitor_data
    ctx = AuditContext(audit_id=audit_id, site=site, settings=settings, inputs=inputs,
                       integrations=env().integration_status(), llm=make_llm(settings, audit_id),
                       search=make_search(settings, audit_id), local=make_local_provider(),
                       competitor_data=make_competitor_data())
    for m in modules:
        if await cancelled():
            await asyncio.to_thread(_set_status, audit_id, "cancelled", None)
            return "cancelled"
        await progress.module(m.key, "running")
        results, status, error, ms = await run_module(m, ctx)
        add_locations(results, site)
        find_root_causes(results, site)
        prioritise(results, site)
        rows = _finding_rows(audit_id, m, results)
        measured = [r for r in results if r.status.value in ("PASS", "WARNING", "FAIL")]
        applicable = [r for r in results if r.status.value != "N/A"]
        app_w = sum(r.spec.score_weight for r in applicable)
        cov = round(100 * sum(r.spec.score_weight for r in measured) / app_w, 1) if app_w else None

        def _persist(rows=rows, status=status, error=error, ms=ms, cov=cov, key=m.key) -> None:
            with session_scope() as db:
                if rows:
                    db.execute(insert(Finding), rows)
                db.add(ModuleRun(audit_id=audit_id, module=key, status=status, coverage=cov,
                                 duration_ms=ms, error=error))
        await asyncio.to_thread(_persist)
        await progress.module(m.key, status)

    # each problem once: overlapping checks hand their shared items to the primary check, then re-save them
    changed = merge_overlaps(ctx.results)
    changed += [r for r in reduce_noise(ctx.results) if r not in changed]
    if changed:
        owner = {r.spec.id: m for m in modules for r in ctx.results.get(m.key, [])}

        def _resave(changed=changed) -> None:
            with session_scope() as db:
                for r in changed:
                    row = _finding_rows(audit_id, owner[r.spec.id], [r])[0]
                    db.execute(update(Finding).where(Finding.audit_id == audit_id, Finding.check_id == r.spec.id)
                               .values(**{k: v for k, v in row.items() if k not in ("audit_id", "module",
                                                                                   "module_number", "check_id")}))
        await asyncio.to_thread(_resave)

    await progress.stage("scoring", "Scoring")
    card = compute(modules, ctx.results, settings.scoring.category_weights)
    metrics = ctx.shared.get("metrics", [])

    def _finish() -> None:
        with session_scope() as db:
            if metrics:
                db.execute(insert(Metric), [{"audit_id": audit_id, "module": m, "key": k, "value": v, "source": s}
                                            for m, k, v, s in metrics])
            findings = db.execute(select(Finding).where(Finding.audit_id == audit_id)).scalars().all()
            counts: dict[str, int] = {}
            for f in findings:
                counts[f.status] = counts.get(f.status, 0) + 1
            summary = {
                "status_counts": counts,
                "missing": missing_summary(findings),
                "top_fixes": [f.id for f in top_fixes(findings)],
                "crawl": site.facts.crawl,
                "pages": len(site.pages), "html_pages": len(site.html_pages()),
                "indexable_pages": len(site.indexable_pages()),
            }
            db.execute(update(Audit).where(Audit.id == audit_id).values(
                scores={"overall": card.overall, "categories": card.categories, "modules": card.modules},
                coverage=card.coverage, summary=summary,
                cost=_cost_summary(audit_id)))
    await asyncio.to_thread(_finish)

    await progress.stage("report", "Rendering reports")

    def _report() -> dict:
        with session_scope() as db:
            data = build_report_data(db, audit_id)
        store = blob_store()
        keys = {}
        for fmt, content, ctype in (("html", render_html(data), "text/html; charset=utf-8"),
                                    ("json", render_json(data), "application/json"),
                                    ("csv", render_csv(data), "text/csv; charset=utf-8")):
            key = f"reports/{audit_id}/report.{fmt}"
            store.put(key, content.encode("utf-8"), ctype)
            keys[fmt] = key
        return keys
    try:
        keys = await asyncio.to_thread(_report)
    except Exception as e:  # report rendering must not lose the audit
        log.exception("Report rendering failed for audit %s", audit_id)
        keys = {"error": f"{type(e).__name__}: {e}"}

    final_progress = {**progress.state, "stage": "done", "message": "Audit complete"}

    def _complete() -> None:
        with session_scope() as db:
            db.execute(update(Audit).where(Audit.id == audit_id).values(
                status="completed", finished_at=datetime.now(timezone.utc), report_keys=keys,
                progress=final_progress))
            apply_page_text_retention(db, audit.site_id, settings.retention.page_text_audits_per_site)
    await asyncio.to_thread(_complete)
    await asyncio.to_thread(_post_checkup_update, audit_id, audit.site_id, card.overall)
    return "completed"


def _post_checkup_update(audit_id: int, site_id: int, score: float | None) -> None:
    """Tell the owner a new check-up is in: score and the change since the previous one."""
    from app.api.portal import add_update
    with session_scope() as db:
        prev = db.execute(select(Audit).where(Audit.site_id == site_id, Audit.status == "completed",
                                              Audit.id != audit_id)
                          .order_by(Audit.finished_at.desc().nulls_last(), Audit.id.desc()).limit(1)).scalar_one_or_none()
        before = (prev.scores or {}).get("overall") if prev else None
        counts = (db.get(Audit, audit_id).summary or {}).get("status_counts", {})
    if score is None:
        title = "New website check-up finished"
    elif before is None:
        title = f"First website check-up finished: site health score {round(score)}/100"
    else:
        diff = round(score - before)
        trend = f"up {diff}" if diff > 0 else f"down {-diff}" if diff < 0 else "unchanged"
        title = f"New website check-up finished: site health score {round(score)}/100 ({trend} since last time)"
    body = f"{counts.get('FAIL', 0)} things need fixing and {counts.get('WARNING', 0)} could be better."
    add_update(site_id, "audit", title, body, audit_id, "SEO agents")
