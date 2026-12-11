"""Sign-in and roles.

Two roles:
  engineer  runs audits, Fix with AI and settings (the whole dashboard). The ADMIN_PASSWORD login is an engineer.
  owner     a client: sees a read-only dashboard for the sites linked to their account, nothing else.

Accounts sign in with e-mail + password (scrypt hashes); the admin signs in with ADMIN_PASSWORD alone.
The session cookie (signed) holds the role and user id.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select

from app.config import env

router = APIRouter(prefix="/api/auth", tags=["auth"])
_failures: dict[str, deque] = defaultdict(deque)
WINDOW_S, MAX_FAILURES = 300, 5
ROLES = ("engineer", "owner")


# ---------------------------------------------------------------------------- passwords
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()


def check_password(password: str, stored: str) -> bool:
    try:
        algo, salt_b64, dk_b64 = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    dk = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt_b64), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(dk, base64.b64decode(dk_b64))


# ---------------------------------------------------------------------------- who is signed in
@dataclass
class Principal:
    role: str  # engineer | owner
    user_id: int | None  # None for the ADMIN_PASSWORD engineer
    email: str | None
    name: str

    @property
    def is_engineer(self) -> bool:
        return self.role == "engineer"


def current_user(request: Request) -> Principal | None:
    s = request.session
    if s.get("user") == "admin":
        return Principal("engineer", None, None, "Admin")
    if s.get("uid") and s.get("role") in ROLES:
        return Principal(s["role"], int(s["uid"]), s.get("email"), s.get("name") or s.get("email") or "")
    return None


def require_login(request: Request) -> Principal:
    p = current_user(request)
    if p is None:
        raise HTTPException(status_code=401, detail="Login required")
    return p


def require_auth(request: Request) -> Principal:
    """Engineers only (every existing dashboard route uses this)."""
    p = require_login(request)
    if not p.is_engineer:
        raise HTTPException(status_code=403, detail="Engineers only")
    return p


def site_ids_for(p: Principal) -> set[int] | None:
    """Sites this person may see; None means all (engineers)."""
    if p.is_engineer:
        return None
    from app.db.models import UserSite
    from app.db.session import session_scope
    with session_scope() as db:
        return set(db.execute(select(UserSite.site_id).where(UserSite.user_id == p.user_id)).scalars())


def require_site(p: Principal, site_id: int) -> None:
    allowed = site_ids_for(p)
    if allowed is not None and site_id not in allowed:
        raise HTTPException(status_code=404, detail="Not found")


# ---------------------------------------------------------------------------- endpoints
class LoginBody(BaseModel):
    password: str
    email: str | None = None


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _throttle(ip: str) -> deque:
    q = _failures[ip]
    now = time.monotonic()
    while q and now - q[0] > WINDOW_S:
        q.popleft()
    if len(q) >= MAX_FAILURES:
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
    return q


def _find_user(email: str):
    from app.db.models import User
    from app.db.session import session_scope
    with session_scope() as db:
        u = db.execute(select(User).where(User.email == email.strip().lower())).scalar_one_or_none()
        if u is None or not u.active:
            return None
        return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "hash": u.password_hash}


def _touch(user_id: int) -> None:
    from app.db.models import User
    from app.db.session import session_scope
    with session_scope() as db:
        u = db.get(User, user_id)
        if u is not None:
            u.last_login_at = datetime.now(timezone.utc)


@router.post("/login")
async def login(body: LoginBody, request: Request) -> dict:
    ip = _client(request)
    q = _throttle(ip)
    if body.email:
        user = await asyncio.to_thread(_find_user, body.email)
        ok = user is not None and check_password(body.password, user["hash"])
        if not ok:
            q.append(time.monotonic())
            await asyncio.sleep(1.0)
            raise HTTPException(401, "Wrong e-mail or password")
        q.clear()
        request.session.clear()
        request.session.update({"uid": user["id"], "role": user["role"], "email": user["email"],
                                "name": user["name"] or user["email"]})
        await asyncio.to_thread(_touch, user["id"])
        return {"authenticated": True, "role": user["role"]}
    configured = env().admin_password
    if not configured:
        raise HTTPException(503, "ADMIN_PASSWORD is not set. Add it in Replit Secrets and restart.")
    if not hmac.compare_digest(body.password.encode(), configured.encode()):
        q.append(time.monotonic())
        await asyncio.sleep(1.0)
        raise HTTPException(401, "Wrong password")
    q.clear()
    request.session.clear()
    request.session["user"] = "admin"
    return {"authenticated": True, "role": "engineer"}


@router.post("/logout")
async def logout(request: Request) -> dict:
    request.session.clear()
    return {"authenticated": False}


@router.get("/me")
async def me(request: Request) -> dict:
    p = current_user(request)
    return {"authenticated": p is not None, "configured": bool(env().admin_password),
            "role": p.role if p else None, "name": p.name if p else None, "email": p.email if p else None,
            "brand": env().portal_brand}


AuthDep = Depends(require_auth)
LoginDep = Depends(require_login)
