"""Owner portal (read-only, limited to the owner's sites) and the engineer tools that feed it."""
from __future__ import annotations

import asyncio
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.auth import AuthDep, Principal, hash_password, require_auth, require_login, require_site, site_ids_for
from app.db.models import FixStatus, Site, SiteUpdate, User, UserSite
from app.db.session import session_scope
from app.portal import FIX_STATUSES, dashboard, site_list

router = APIRouter(prefix="/api", tags=["portal"])


# ---------------------------------------------------------------------------- owners (and engineers previewing)
@router.get("/portal/sites")
async def my_sites(p: Principal = Depends(require_login)) -> list[dict]:
    allowed = await asyncio.to_thread(site_ids_for, p)

    def run():
        with session_scope() as db:
            return site_list(db, allowed)
    return await asyncio.to_thread(run)


@router.get("/portal/sites/{site_id}")
async def site_dashboard(site_id: int, p: Principal = Depends(require_login)) -> dict:
    await asyncio.to_thread(require_site, p, site_id)

    def run():
        with session_scope() as db:
            return dashboard(db, site_id)
    d = await asyncio.to_thread(run)
    if d is None:
        raise HTTPException(404, "Not found")
    return d


# ---------------------------------------------------------------------------- accounts (engineers)
class AccountIn(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    name: str | None = None
    role: Literal["engineer", "owner"] = "owner"
    password: str | None = Field(None, min_length=8)
    site_ids: list[int] = []


class AccountPatch(BaseModel):
    name: str | None = None
    role: Literal["engineer", "owner"] | None = None
    active: bool | None = None
    password: str | None = Field(None, min_length=8)
    site_ids: list[int] | None = None


def _account(db, u: User) -> dict:
    sites = db.execute(select(Site.id, Site.domain).join(UserSite, UserSite.site_id == Site.id)
                       .where(UserSite.user_id == u.id).order_by(Site.domain)).all()
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "active": u.active,
            "sites": [{"id": i, "domain": d} for i, d in sites],
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None,
            "created_at": u.created_at.isoformat() if u.created_at else None}


def _set_sites(db, user_id: int, site_ids: list[int]) -> None:
    known = set(db.execute(select(Site.id).where(Site.id.in_(site_ids or [-1]))).scalars())
    db.execute(delete(UserSite).where(UserSite.user_id == user_id))
    for sid in sorted(known):
        db.add(UserSite(user_id=user_id, site_id=sid))


@router.get("/accounts", dependencies=[AuthDep])
async def list_accounts() -> list[dict]:
    def run():
        with session_scope() as db:
            return [_account(db, u) for u in db.execute(select(User).order_by(User.role, User.email)).scalars()]
    return await asyncio.to_thread(run)


@router.post("/accounts", status_code=201, dependencies=[AuthDep])
async def create_account(body: AccountIn) -> dict:
    password = body.password or secrets.token_urlsafe(9)

    def run():
        with session_scope() as db:
            u = User(email=body.email.strip().lower(), name=body.name, role=body.role,
                     password_hash=hash_password(password))
            db.add(u)
            db.flush()
            _set_sites(db, u.id, body.site_ids)
            db.flush()
            return _account(db, u)
    try:
        acc = await asyncio.to_thread(run)
    except IntegrityError:
        raise HTTPException(409, "An account with this e-mail already exists")
    # the password is shown once so the engineer can pass it on; it is stored only as a hash
    return {**acc, "password": password if not body.password else None}


@router.patch("/accounts/{user_id}", dependencies=[AuthDep])
async def update_account(user_id: int, body: AccountPatch) -> dict:
    def run():
        with session_scope() as db:
            u = db.get(User, user_id)
            if u is None:
                return None
            for k in ("name", "role", "active"):
                v = getattr(body, k)
                if v is not None:
                    setattr(u, k, v)
            if body.password:
                u.password_hash = hash_password(body.password)
            if body.site_ids is not None:
                _set_sites(db, u.id, body.site_ids)
            db.flush()
            return _account(db, u)
    acc = await asyncio.to_thread(run)
    if acc is None:
        raise HTTPException(404, "Not found")
    return acc


@router.delete("/accounts/{user_id}", dependencies=[AuthDep])
async def delete_account(user_id: int) -> dict:
    def run():
        with session_scope() as db:
            u = db.get(User, user_id)
            if u is not None:
                db.delete(u)
            return u is not None
    if not await asyncio.to_thread(run):
        raise HTTPException(404, "Not found")
    return {"deleted": True}


# ---------------------------------------------------------------------------- updates and fix status (engineers)
class UpdateIn(BaseModel):
    kind: Literal["note", "request"] = "note"
    title: str = Field(min_length=2, max_length=300)
    body: str | None = Field(None, max_length=4000)


class FixStatusIn(BaseModel):
    status: Literal["todo", "in_progress", "waiting", "done"]
    note: str | None = Field(None, max_length=1000)


def add_update(site_id: int, kind: str, title: str, body: str | None = None, audit_id: int | None = None,
               author: str | None = "SEO team") -> None:
    """Add an entry to a site's updates feed (also used for automatic updates)."""
    with session_scope() as db:
        db.add(SiteUpdate(site_id=site_id, kind=kind, title=title, body=body, audit_id=audit_id, author=author))


@router.post("/sites/{site_id}/updates", status_code=201)
async def post_update(site_id: int, body: UpdateIn, p: Principal = Depends(require_auth)) -> dict:
    def run():
        with session_scope() as db:
            if db.get(Site, site_id) is None:
                return False
            db.add(SiteUpdate(site_id=site_id, kind=body.kind, title=body.title, body=body.body, author=p.name))
            return True
    if not await asyncio.to_thread(run):
        raise HTTPException(404, "Not found")
    return {"ok": True}


@router.delete("/sites/{site_id}/updates/{update_id}", dependencies=[AuthDep])
async def delete_update(site_id: int, update_id: int) -> dict:
    def run():
        with session_scope() as db:
            u = db.get(SiteUpdate, update_id)
            if u is None or u.site_id != site_id:
                return False
            db.delete(u)
            return True
    if not await asyncio.to_thread(run):
        raise HTTPException(404, "Not found")
    return {"deleted": True}


@router.put("/sites/{site_id}/fixes/{check_id}")
async def set_fix_status(site_id: int, check_id: str, body: FixStatusIn, p: Principal = Depends(require_auth)) -> dict:
    def run():
        with session_scope() as db:
            if db.get(Site, site_id) is None:
                return None
            row = db.get(FixStatus, (site_id, check_id))
            before = row.status if row else "todo"
            if row is None:
                row = FixStatus(site_id=site_id, check_id=check_id, status=body.status)
                db.add(row)
            row.status, row.note, row.updated_by = body.status, body.note, p.name
            return before
    before = await asyncio.to_thread(run)
    if before is None:
        raise HTTPException(404, "Not found")
    if before != body.status and body.status in ("done", "waiting"):
        from app.reports.plain import P
        title = P.get(check_id, {}).get("t") or check_id
        await asyncio.to_thread(add_update, site_id, "fix",
                                f"{'Fixed' if body.status == 'done' else 'We need your input'}: {title}",
                                body.note, None, p.name)
    return {"status": body.status, "label": FIX_STATUSES[body.status]}
