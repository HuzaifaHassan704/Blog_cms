"""Login and logout."""

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.deps import get_current_user
from app.models import User
from app.ratelimit import limiter
from app.security import burn_password_time, password_fingerprint, verify_csrf, verify_password
from app.utils import client_ip, safe_next
from app.web import flash, render

router = APIRouter(prefix="/admin")

GENERIC_ERROR = "Incorrect username or password."


@router.get("/login")
def login_form(request: Request, next: str = "/admin", user: User | None = Depends(get_current_user)):
    target = safe_next(next)
    if user:
        return RedirectResponse(target, status_code=303)
    return render(request, "admin/login.html", {"next": target, "error": None, "username": ""})


@router.post("/login", dependencies=[Depends(verify_csrf)])
def login(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next: str = Form("/admin"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    target = safe_next(next)
    ident = username.strip().lower()[:254]
    window = settings.login_lockout_minutes * 60
    # Failures are counted per IP *and* account name, so a stranger cannot lock the real owner out.
    key = f"login:{client_ip(request)}:{ident}"

    def failure(message: str, status: int):
        return render(request, "admin/login.html", {"next": target, "error": message, "username": username}, status)

    if settings.rate_limit_enabled and limiter.blocked(key, settings.login_max_attempts, window):
        return failure(f"Too many failed attempts. Try again in {settings.login_lockout_minutes} minutes.", 429)

    user = db.scalar(select(User).where(or_(func.lower(User.username) == ident, func.lower(User.email) == ident)))
    if user is not None and user.is_active and verify_password(password, user.password_hash):
        limiter.reset(key)
        request.session.clear()  # new session, new CSRF token
        request.session["uid"] = user.id
        request.session["pv"] = password_fingerprint(user.password_hash)
        return RedirectResponse(target, status_code=303)

    if user is None or not user.is_active:
        burn_password_time(password)
    if settings.rate_limit_enabled:
        limiter.hit(key, window)
    return failure(GENERIC_ERROR, 401)


@router.post("/logout", dependencies=[Depends(verify_csrf)])
def logout(request: Request):
    request.session.clear()
    flash(request, "You have been signed out.")
    return RedirectResponse("/", status_code=303)
